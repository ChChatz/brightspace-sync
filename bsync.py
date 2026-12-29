#!/usr/bin/env python3
"""Brightspace (D2L) -> local course-folder sync.

Auth model: sign in once with `login` and complete SSO + MFA by hand in the window
that opens. D2L issues non-persistent session cookies, which a browser profile alone
does not keep, so the session is captured with storage_state() and re-injected on
later runs. Those runs are fully headless until the session expires server-side.

The session file and browser profile live outside any cloud-synced folder on
purpose: they hold live session tokens and must not sync to OneDrive/Dropbox/etc.

Everything institution-specific (host, courses, sync root) is in config.json.
Copy config.example.json to config.json to start.

Usage:
    bsync.py login                  sign in and save the session
    bsync.py discover               list enrolments and their orgUnitIds
    bsync.py probe --ou 123456      dump raw API shapes for one course
    bsync.py sync                   report what would change (dry run)
    bsync.py sync --apply           download and write files
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, Error as PWError

import sync_engine as se

# UTF-8 with replacement, not the Windows default cp1252. When output is piped or
# redirected to a log (as the scheduled task does), cp1252 raises on characters like
# '→' in a course title or filename, and the print() aborted that course's sync.
sys.stdout.reconfigure(line_buffering=True, encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.environ.get("BSYNC_CONFIG") or SCRIPT_DIR / "config.json")
STATE_DIR = SCRIPT_DIR / "state"
MANIFEST_FILE = STATE_DIR / "manifest.json"

# Set from config.json by apply_config() before any command runs.
#   HOST  your Brightspace base URL, e.g. https://brightspace.example.edu
#   ROOT  the folder that holds one subfolder per course (config "root"; relative
#         paths resolve against this script's folder; default is its parent)
HOST = "https://brightspace.example.edu"
ROOT = SCRIPT_DIR.parent

# Everything runtime-related lives here: the venv, the browser profile and the
# session file. Deliberately OUTSIDE any cloud-synced folder -- it holds live session
# tokens and a ~150 MB environment, neither of which belongs in OneDrive/Dropbox.
BSYNC_HOME = Path(os.environ.get("BSYNC_HOME") or Path.home() / "bsync-env")

PROFILE_DIR = Path(os.environ.get("BSYNC_PROFILE") or BSYNC_HOME / "profile")
SESSION_FILE = Path(os.environ.get("BSYNC_SESSION") or BSYNC_HOME / "session.json")


# --------------------------------------------------------------------------- auth

def open_context(pw, headed):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    return pw.chromium.launch_persistent_context(
        user_data_dir=str(PROFILE_DIR),
        headless=not headed,
        viewport={"width": 1280, "height": 900},
        accept_downloads=True,
    )


def save_session(ctx, quiet=False):
    """Persist cookies while the context is still alive.

    Saves EVERY cookie, not just Brightspace ones. The identity provider's cookie
    (e.g. Microsoft Entra ID on login.microsoftonline.com) is the durable one --
    D2L's own cookies die quickly, but the IdP cookie is what lets
    refresh_session() re-authenticate silently.

    Returns the number of Brightspace-host cookies, or -1 if the file could not be
    written.
    """
    try:
        state = ctx.storage_state()
    except PWError:
        return -1
    cookies = state.get("cookies", [])
    try:
        SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SESSION_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, SESSION_FILE)
        try:
            os.chmod(SESSION_FILE, 0o600)
        except OSError:
            pass
    except OSError as e:
        if not quiet:
            print(f"   (could not save session file: {e})")
        return -1
    return sum(1 for c in cookies if _host_cookie(c))


def _host_cookie(cookie):
    """True if a cookie belongs to the Brightspace host (or a parent domain of it)."""
    host = urlparse(HOST).hostname or ""
    domain = (cookie.get("domain") or "").lstrip(".")
    return bool(domain) and (host == domain or host.endswith("." + domain))


def load_session(ctx):
    """Re-inject a previously saved session. Returns cookie count, 0 if none."""
    if not SESSION_FILE.exists():
        return 0
    try:
        state = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return 0
    cookies = state.get("cookies", [])
    if cookies:
        try:
            ctx.add_cookies(cookies)
        except PWError:
            return 0
    return len(cookies)


def api(page, path):
    """GET a D2L API path using the browser session.

    Returns (status, parsed_or_text). status is None if the request could not be
    made at all, which callers must handle.
    """
    try:
        r = page.request.get(f"{HOST}{path}", headers={"Accept": "application/json"})
    except PWError as e:
        return None, str(e)
    body = r.text()
    try:
        return r.status, json.loads(body)
    except json.JSONDecodeError:
        return r.status, body[:400]


def latest_versions(page):
    """Resolve current LE/LP API versions at runtime rather than hardcoding."""
    out = {"le": "1.97", "lp": "1.63"}
    status, versions = api(page, "/d2l/api/versions/")
    if status == 200 and isinstance(versions, list):
        for v in versions:
            code = v.get("ProductCode")
            if code in out and v.get("LatestVersion"):
                out[code] = v["LatestVersion"]
    return out


def signed_in(page):
    """Return the whoami payload if the D2L session is live, else None."""
    status, who = api(page, "/d2l/api/lp/1.0/users/whoami")
    return who if status == 200 and isinstance(who, dict) else None


def wait_for_signin(page, timeout_s=300, label="Waiting for sign-in"):
    """Poll until the browser has a live D2L session. Returns the payload or None.

    Used by both `login` and the interactive fallback in `sync`, so the two cannot
    drift apart.
    """
    span = f"{timeout_s // 60} minutes" if timeout_s >= 60 else f"{timeout_s} seconds"
    print(f"{label} (up to {span})...")
    deadline = time.time() + timeout_s
    last_note = 0
    while time.time() < deadline:
        if page.is_closed():
            print("\nThe browser window was closed before sign-in finished.",
                  file=sys.stderr)
            return None
        who = signed_in(page)
        if who:
            return who
        waited = int(time.time() - (deadline - timeout_s))
        if waited - last_note >= 30:
            last_note = waited
            print(f"   ...still waiting ({waited}s)")
        time.sleep(3)
    print("Timed out waiting for sign-in.", file=sys.stderr)
    return None


# URL fragments meaning the identity provider wants a human: password, MFA
# approval, "Stay signed in?". Defaults cover Microsoft Entra ID / ADFS; add your
# own IdP (Okta, Shibboleth, CAS, ...) with config "auth": {"idp_markers": [...]}.
_INTERACTIVE_MARKERS = ("login.microsoftonline.com", "/adfs/", "microsoftonline.com/common")


def refresh_session(page, timeout_s=75):
    """Re-obtain a D2L session by riding the SSO redirect chain, with no typing.

    D2L's own session cookies expire quickly, but the identity provider's cookie
    persists when 'Stay signed in' was chosen at login. Loading the home page then
    walks the whole chain -- D2L -> campus SSO -> IdP -> SAML POST back -- and
    D2L mints a fresh session. The SAML step is an auto-submitting form, so the page
    must be allowed to run scripts and settle rather than just fetched.

    Returns True when a live session results.
    """
    deadline = time.time() + timeout_s
    try:
        page.goto(f"{HOST}/d2l/home", wait_until="networkidle",
                  timeout=min(timeout_s, 45) * 1000)
    except PWError:
        # networkidle legitimately times out on chatty pages; the session may still
        # have been established, so fall through and check rather than giving up.
        pass

    while time.time() < deadline:
        if signed_in(page):
            return True
        url = (page.url or "").lower()
        if any(m in url for m in _INTERACTIVE_MARKERS):
            # Possibly an auto-submit form still in flight; give it one settle.
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except PWError:
                pass
            if signed_in(page):
                return True
            # Still parked on an identity provider page: a human is required.
            return False
        time.sleep(2)
    return False


def start_session(pw, headed=False, allow_interactive=False):
    """Open a context with the saved session, refreshing it if needed.

    Tries in order: the saved session, a silent SSO redirect, and -- only when
    allow_interactive is set -- a visible browser window for you to sign in. That
    last step is what makes `sync.cmd` a one-command "log in, then run" flow, while
    unattended callers stay non-blocking.

    Returns (ctx, page, versions) or (None, None, None).
    """
    ctx = open_context(pw, headed=headed)
    load_session(ctx)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        page.goto(f"{HOST}/d2l/home", wait_until="domcontentloaded")
    except PWError as e:
        print(f"Could not reach Brightspace: {e}", file=sys.stderr)
        close_quietly(ctx)
        return None, None, None

    who = signed_in(page)
    if not who:
        print("D2L session stale; trying silent SSO...")
        if refresh_session(page):
            who = signed_in(page)
            save_session(ctx, quiet=True)

    if not who and allow_interactive:
        # Many institutions' Conditional Access policies force periodic interactive
        # re-auth, so a persistent cookie alone is not enough. Reopen visibly.
        print("\nSilent sign-in was refused (your institution requires a fresh sign-in).")
        print("Opening a browser window -- sign in there and the sync will")
        print("continue automatically in this same run.\n")
        close_quietly(ctx)
        ctx = open_context(pw, headed=True)
        load_session(ctx)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(f"{HOST}/d2l/home", wait_until="domcontentloaded")
        except PWError:
            pass
        who = wait_for_signin(page, label="Waiting for you to sign in")
        if who:
            n = save_session(ctx)
            if n >= 0:
                print(f"Signed in; session saved ({n} Brightspace cookies).\n")

    if not who:
        print("Not signed in.", file=sys.stderr)
        if not allow_interactive:
            print("Run:  login.cmd    (or sync.cmd, which prompts automatically)",
                  file=sys.stderr)
        close_quietly(ctx)
        return None, None, None

    print(f"Signed in as {who.get('FirstName')} {who.get('LastName')}")
    return ctx, page, latest_versions(page)


def report_idp_persistence(ctx):
    """Say whether a durable Entra ID cookie was captured.

    This is the difference between a routine that runs unattended for weeks and one
    that asks for a sign-in every day, so it is worth reporting plainly rather than
    leaving the user to discover it at 7am.
    """
    try:
        cookies = ctx.storage_state().get("cookies", [])
    except PWError:
        return

    # Only these actually carry authentication. An earlier version reported the
    # longest-lived cookie on any Microsoft domain, which picked up telemetry
    # cookies like 'wlidperf' (388 days) and badly overstated how long sign-in
    # would last. Judge by cookie NAME, not by lifetime.
    auth_names = {"estsauth", "estsauthpersistent", "estsauthlight", "estsscc",
                  "signinstatecookie", "esctx"}
    now = datetime.now(timezone.utc)

    def days_left(c):
        return (datetime.fromtimestamp(c["expires"], timezone.utc) - now).days

    durable = [c for c in cookies if (c.get("expires") or -1) > 0]
    auth = [c for c in durable
            if c.get("name", "").lower() in auth_names
            or c.get("name", "").lower().startswith("_shibsession")]

    print(f"\n  Cookies captured: {len(cookies)} total, {len(durable)} persistent, "
          f"{len(auth)} of them authentication cookies.")

    if not auth:
        print("  WARNING: no persistent AUTHENTICATION cookie was captured.")
        print("  You will be asked to sign in again next time.")
        return

    for c in sorted(auth, key=days_left, reverse=True):
        print(f"     {c.get('name'):<22} {c.get('domain','?'):<34} ~{days_left(c)} day(s)")

    print("\n  NOTE: a live cookie does not guarantee a silent sign-in. Many")
    print("  institutions use a Conditional Access policy that forces interactive MFA")
    print("  periodically, so expect sync to open a browser window now and then.")


def close_quietly(ctx):
    try:
        ctx.close()
    except PWError:
        pass


# ------------------------------------------------------------------------ config

def load_config():
    if not CONFIG_FILE.exists():
        sys.exit(f"No config found at {CONFIG_FILE}\n"
                 "Copy config.example.json to config.json and set your host first.")
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def apply_config(cfg):
    """Point the module globals at this user's Brightspace and folders."""
    global HOST, ROOT, _INTERACTIVE_MARKERS
    HOST = str(cfg.get("host") or "").rstrip("/")
    if not HOST.startswith("https://") or "example.edu" in HOST:
        sys.exit(f"Set \"host\" in {CONFIG_FILE.name} to your Brightspace URL, "
                 "e.g. https://brightspace.yourschool.edu")
    root = cfg.get("root")
    if root:
        root = Path(os.path.expandvars(os.path.expanduser(root)))
        ROOT = (root if root.is_absolute() else SCRIPT_DIR / root).resolve()
    extra = (cfg.get("auth") or {}).get("idp_markers") or []
    _INTERACTIVE_MARKERS = tuple(_INTERACTIVE_MARKERS) + tuple(m.lower() for m in extra)


# ---------------------------------------------------------------------- commands

def cmd_login(args):
    with sync_playwright() as pw:
        ctx = open_context(pw, headed=True)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto(f"{HOST}/d2l/home", wait_until="domcontentloaded")
        except PWError as e:
            print(f"Could not open Brightspace: {e}", file=sys.stderr)
            return 1

        print("A browser window is open. Sign in to Brightspace (including MFA).")
        print("Leave the window OPEN until this reports success.")
        print("Waiting for a valid session (up to 5 minutes)...")

        deadline = time.time() + 300
        last_note = 0
        while time.time() < deadline:
            if page.is_closed():
                print("\nThe browser window was closed before sign-in finished.",
                      file=sys.stderr)
                return 1
            status, payload = api(page, "/d2l/api/lp/1.0/users/whoami")
            if status is None and "closed" in str(payload).lower():
                print("\nThe browser was closed before sign-in finished.", file=sys.stderr)
                return 1
            if status == 200 and isinstance(payload, dict):
                print(f"\nSigned in as: {payload.get('FirstName')} {payload.get('LastName')} "
                      f"({payload.get('UniqueName')})  UserId={payload.get('Identifier')}")
                n = save_session(ctx)
                print(f"Saved session ({n} Brightspace cookies) to: {SESSION_FILE}")
                report_idp_persistence(ctx)
                close_quietly(ctx)
                return 0
            waited = int(time.time() - (deadline - 300))
            if waited - last_note >= 30:
                last_note = waited
                print(f"   ...still waiting ({waited}s, last status={status})")
            time.sleep(3)

        print("Timed out waiting for sign-in.", file=sys.stderr)
        close_quietly(ctx)
        return 1


def cmd_discover(args):
    with sync_playwright() as pw:
        ctx, page, _ = start_session(pw, headed=args.headed)
        if not ctx:
            return 1
        courses, bookmark, guard = [], None, 0
        while guard < 20:
            path = "/d2l/api/lp/1.0/enrollments/myenrollments/"
            if bookmark:
                path += f"?bookmark={bookmark}"
            status, data = api(page, path)
            if status != 200 or not isinstance(data, dict):
                print(f"[enrollments] status={status}")
                break
            courses.extend(data.get("Items", []))
            paging = data.get("PagingInfo") or {}
            if not paging.get("HasMoreItems"):
                break
            bookmark = paging.get("Bookmark")
            guard += 1

        print(f"\n[enrollments] {len(courses)} total")
        for c in courses:
            ou = c.get("OrgUnit", {})
            kind = str(ou.get("Type", {}).get("Name"))
            print(f"   {str(ou.get('Id')):>8}  {kind:<16} {ou.get('Name')}")
        close_quietly(ctx)

    # A starting point for config.json: every Course Offering, with the folder named
    # after the course. Trim it to the courses you want and rename folders freely.
    offerings = [c.get("OrgUnit", {}) for c in courses
                 if c.get("OrgUnit", {}).get("Type", {}).get("Code") == "Course Offering"]
    if offerings:
        snippet = [{"code": ou.get("Code") or ou.get("Name"),
                    "folder": se.sanitize(ou.get("Name") or str(ou.get("Id"))),
                    "orgUnitId": ou.get("Id")} for ou in offerings]
        print('\nPaste into "courses" in config.json (edit code/folder to taste):')
        print(json.dumps(snippet, indent=2))

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    dump = STATE_DIR / "discovery.json"
    dump.write_text(json.dumps({"enrollments": courses}, indent=2), encoding="utf-8")
    print(f"\nRaw response written to {dump}")
    return 0


def cmd_probe(args):
    ou = args.ou
    with sync_playwright() as pw:
        ctx, page, ver = start_session(pw)
        if not ctx:
            return 1
        print(f"Using le={ver['le']}  orgUnit={ou}")
        out = {"orgUnitId": ou, "versions": ver}
        endpoints = {
            "content_root": f"/d2l/api/le/{ver['le']}/{ou}/content/root/",
            "news": f"/d2l/api/le/{ver['le']}/{ou}/news/",
            "dropbox": f"/d2l/api/le/{ver['le']}/{ou}/dropbox/folders/",
        }
        for name, path in endpoints.items():
            status, data = api(page, path)
            out[name] = {"status": status, "path": path, "data": data}
            n = len(data) if isinstance(data, list) else "n/a"
            print(f"[{name:<12}] status={status} items={n}")
        close_quietly(ctx)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    f = STATE_DIR / f"probe_{ou}.json"
    f.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Raw shapes written to {f}")
    return 0


def sync_course(page, ver, course, cfg, manifest, apply_changes):
    """Sync one course. Returns a per-course stats dict."""
    ou = course["orgUnitId"]
    folder = ROOT / course["folder"]
    sub = cfg["sync"]["destination_subfolder"]
    mirror = cfg["sync"]["mirror_module_structure"]
    stats = {"new": 0, "updated": 0, "unchanged": 0, "skipped_foreign": 0, "failed": 0}

    if not folder.is_dir():
        print(f"    ! local folder missing: {folder}")
        stats["failed"] += 1
        return stats

    tree = se.walk_content(api, page, ver["le"], ou, log=print)
    topics = tree["topics"]
    print(f"    {len(topics)} file topic(s) published")

    for module_path, topic in topics:
        target = se.local_path_for(folder, sub, module_path, topic, mirror)
        rel = target.relative_to(ROOT).as_posix()
        record = manifest.files.get(rel)

        # Never touch a file this tool did not create.
        if target.exists() and record is None:
            print(f"    = kept yours, not overwritten: {rel}")
            stats["skipped_foreign"] += 1
            continue

        # Unchanged since last sync.
        if (record and target.exists()
                and record.get("lastModified") == topic.get("LastModifiedDate")
                and record.get("size") == target.stat().st_size):
            stats["unchanged"] += 1
            continue

        # A dry run reports intent without pulling the bytes down.
        if not apply_changes:
            verb = "update" if record else "new"
            print(f"    + would {verb} {rel}")
            stats["new" if verb == "new" else "updated"] += 1
            continue

        blob, note = se.download_topic(page, HOST, ou, topic)
        if blob is None:
            print(f"    ! failed {rel}: {note}")
            stats["failed"] += 1
            continue

        digest = se.sha256_bytes(blob)
        if record and record.get("sha256") == digest and target.exists():
            manifest.record(rel, orgUnitId=ou, topicId=topic["Id"], url=topic.get("Url"),
                            lastModified=topic.get("LastModifiedDate"),
                            size=len(blob), sha256=digest)
            stats["unchanged"] += 1
            continue

        verb = "update" if record else "new"
        se.write_file(target, blob)
        manifest.record(rel, orgUnitId=ou, topicId=topic["Id"], url=topic.get("Url"),
                        lastModified=topic.get("LastModifiedDate"),
                        size=len(blob), sha256=digest)
        print(f"    + {verb:6} {rel}  ({len(blob):,} bytes, {note})")
        stats["new" if verb == "new" else "updated"] += 1

    # Files linked inside module descriptions ("Day N" pages). These are not topics,
    # so the walk above never sees them, yet they are often the actual lecture slides.
    prefix = se.enforced_prefix(topics)
    seen_ids = set()
    link_index = []

    for module_path, title, html in tree["modules"]:
        links = se.extract_links(html)
        others = [l for l in links if l["kind"] != "coursefile"]
        if others:
            link_index.append((title, others))

        for l in links:
            fid = l.get("file_id")
            if l["kind"] != "coursefile" or not fid or fid in seen_ids:
                continue
            seen_ids.add(fid)

            filename = se.sanitize(os.path.basename(fid))
            target = folder / sub
            if mirror and module_path:
                target = target.joinpath(*module_path)
            target = target / filename
            rel = target.relative_to(ROOT).as_posix()
            record = manifest.files.get(rel)

            if target.exists() and record is None:
                print(f"    = kept yours, not overwritten: {rel}")
                stats["skipped_foreign"] += 1
                continue

            # HEAD first so unchanged slide decks are not re-downloaded.
            meta = se.head_coursefile(page, HOST, prefix, fid)
            if (record and target.exists() and meta
                    and record.get("lastModified") == meta.get("lastModified")
                    and record.get("size") == meta.get("size")):
                stats["unchanged"] += 1
                continue

            if not apply_changes:
                verb = "update" if record else "new"
                size = f" ({meta['size']:,} bytes)" if meta and meta.get("size") else ""
                print(f"    + would {verb} {rel}{size}   [linked in module]")
                stats["new" if verb == "new" else "updated"] += 1
                continue

            blob, note = se.download_coursefile(page, HOST, prefix, fid, l.get("href"))
            if blob is None:
                print(f"    ! failed {rel}: {note}")
                stats["failed"] += 1
                continue

            digest = se.sha256_bytes(blob)
            if record and record.get("sha256") == digest and target.exists():
                stats["unchanged"] += 1
                continue

            verb = "update" if record else "new"
            se.write_file(target, blob)
            manifest.record(rel, orgUnitId=ou, topicId=None, url=fid,
                            lastModified=(meta or {}).get("lastModified"),
                            size=len(blob), sha256=digest)
            print(f"    + {verb:6} {rel}  ({len(blob):,} bytes, {note}) [linked]")
            stats["new" if verb == "new" else "updated"] += 1

    # Video lectures: LTI link topics that launch Kaltura. Pulled as Markdown
    # transcripts. See docs/HOW-IT-WORKS.md for the resolution chain.
    tcfg = cfg["sync"].get("transcripts") or {}
    if tcfg.get("enabled"):
        import kaltura_transcripts as kt
        try:
            t_stats = kt.sync_transcripts(
                api=api, page=page, host=HOST, ver=ver["le"], ou=ou,
                course_label=course["code"], folder=folder, sub=sub, mirror=mirror,
                link_topics=tree.get("link_topics", []), manifest=manifest, root=ROOT,
                state_dir=STATE_DIR, apply_changes=apply_changes, opts=tcfg, log=print,
            )
        except Exception as e:
            # A transcript problem must never sink the file sync for this course.
            print(f"    ! transcripts error: {e}")
            t_stats = {"failed": 1}
        for k in stats:
            stats[k] += t_stats.get(k, 0)

    # Files hosted on OneDrive/SharePoint and only linked from Brightspace (some
    # instructors' module pages are nothing but a link to their OneDrive folder).
    if cfg["sync"].get("sharepoint_links"):
        import sharepoint_links as spl
        try:
            s_stats = spl.sync_share_links(
                page=page, host=HOST, ou=ou, folder=folder, sub=sub, mirror=mirror,
                topics=topics, modules=tree["modules"], manifest=manifest, root=ROOT,
                apply_changes=apply_changes, log=print,
            )
        except Exception as e:
            # A SharePoint problem must never sink the rest of this course's sync.
            print(f"    ! OneDrive links error: {e}")
            s_stats = {"failed": 1}
        for k in stats:
            stats[k] += s_stats.get(k, 0)

    # Non-file links (quizzes, Kahoot, Padlet, LTI tools) as a Markdown index.
    if link_index:
        target = folder / sub / "links.md"
        rel = target.relative_to(ROOT).as_posix()
        if target.exists() and not manifest.owns(rel):
            print(f"    = kept yours, not overwritten: {rel}")
            stats["skipped_foreign"] += 1
        else:
            text = se.render_links(link_index, HOST)
            digest = se.content_digest(text)
            record = manifest.files.get(rel)
            if record and record.get("sha256") == digest and target.exists():
                stats["unchanged"] += 1
            else:
                verb = "update" if record else "new"
                if apply_changes:
                    se.write_file(target, text.encode("utf-8"))
                    manifest.record(rel, orgUnitId=ou, topicId=None, url="module-links",
                                    lastModified=None, size=len(text.encode("utf-8")),
                                    sha256=digest)
                n = sum(len(v) for _, v in link_index)
                print(f"    + {verb:6} {rel}  ({n} link(s))")
                stats["new" if verb == "new" else "updated"] += 1

    # Assignment dropboxes. One call feeds both the attachment pass and assignments.md.
    # The list endpoint is the only dropbox route a student can read -- the per-folder
    # detail route 404s -- and it already carries Attachments and CustomInstructions.
    dropbox_endpoint = f"/d2l/api/le/{ver['le']}/{ou}/dropbox/folders/"
    dropbox_folders = None
    if cfg["sync"].get("assignments") or cfg["sync"].get("dropbox_attachments"):
        status, data = api(page, dropbox_endpoint)
        if status == 200 and isinstance(data, list):
            dropbox_folders = data
        else:
            print(f"    ! dropbox folders unavailable (status={status})")
            stats["failed"] += 1

    # Files attached to assignments. Not content topics and not module links, so
    # neither pass above sees them; before this they had to be downloaded by hand.
    if cfg["sync"].get("dropbox_attachments") and dropbox_folders:
        visible = [f for f in dropbox_folders if not f.get("IsHidden")]
        n_att = sum(len(f.get("Attachments") or []) for f in visible)
        if n_att:
            print(f"    {n_att} dropbox attachment(s) across {len(visible)} assignment(s)")

        for f in visible:
            folder_id = f.get("Id")
            for att in f.get("Attachments") or []:
                file_id = att.get("FileId")
                filename = se.sanitize(att.get("FileName") or f"attachment-{file_id}")
                declared = att.get("Size")

                target = se.dropbox_attachment_path(folder, sub, f.get("Name"), filename)
                rel = target.relative_to(ROOT).as_posix()
                record = manifest.files.get(rel)

                # Never touch a file this tool did not create.
                if target.exists() and record is None:
                    print(f"    = kept yours, not overwritten: {rel}")
                    stats["skipped_foreign"] += 1
                    continue

                # Size is exact in the list payload, so an unchanged attachment costs
                # no request at all: no HEAD, no body.
                if (record and target.exists() and declared
                        and record.get("size") == declared
                        and target.stat().st_size == declared):
                    stats["unchanged"] += 1
                    continue

                if not apply_changes:
                    verb = "update" if record else "new"
                    size = f" ({declared:,} bytes)" if declared else ""
                    print(f"    + would {verb} {rel}{size}   [dropbox attachment]")
                    stats["new" if verb == "new" else "updated"] += 1
                    continue

                blob, note = se.download_dropbox_attachment(
                    page, HOST, ver["le"], ou, folder_id, file_id)
                if blob is None:
                    print(f"    ! failed {rel}: {note}")
                    stats["failed"] += 1
                    continue

                if declared and len(blob) != declared:
                    # Backstop for an error page saved as a body.
                    print(f"    ~ {rel}: size mismatch "
                          f"(declared {declared:,}, got {len(blob):,})")

                digest = se.sha256_bytes(blob)
                if record and record.get("sha256") == digest and target.exists():
                    stats["unchanged"] += 1
                    continue

                verb = "update" if record else "new"
                se.write_file(target, blob)
                manifest.record(rel, orgUnitId=ou, topicId=None,
                                url=f"dropbox/{folder_id}/attachments/{file_id}",
                                lastModified=None, size=len(blob), sha256=digest)
                print(f"    + {verb:6} {rel}  ({len(blob):,} bytes, {note}) [dropbox]")
                stats["new" if verb == "new" else "updated"] += 1

    # Announcements and assignments as Markdown summaries. assignments.md renders from
    # the dropbox list fetched above (endpoint None) rather than fetching it again.
    for enabled, endpoint, renderer, name in (
        (cfg["sync"].get("announcements"), f"/d2l/api/le/{ver['le']}/{ou}/news/",
         se.render_announcements, "announcements.md"),
        (cfg["sync"].get("assignments"), None, se.render_assignments, "assignments.md"),
    ):
        if not enabled:
            continue
        if endpoint is None:
            data = dropbox_folders
            endpoint = dropbox_endpoint
            if data is None:
                continue  # the failure was already counted when the list was fetched
        else:
            status, data = api(page, endpoint)
            if status != 200 or not isinstance(data, list):
                print(f"    ! {name} unavailable (status={status})")
                stats["failed"] += 1
                continue
        target = folder / sub / name
        rel = target.relative_to(ROOT).as_posix()
        if target.exists() and not manifest.owns(rel):
            print(f"    = kept yours, not overwritten: {rel}")
            stats["skipped_foreign"] += 1
            continue
        text = renderer(data)
        blob = text.encode("utf-8")
        # Ignore the synced-at stamp so an unchanged course leaves the file alone.
        digest = se.content_digest(text)
        record = manifest.files.get(rel)
        if record and record.get("sha256") == digest and target.exists():
            stats["unchanged"] += 1
            continue
        verb = "update" if record else "new"
        if apply_changes:
            se.write_file(target, blob)
            manifest.record(rel, orgUnitId=ou, topicId=None, url=endpoint,
                            lastModified=None, size=len(blob), sha256=digest)
        print(f"    + {verb:6} {rel}  ({len(data)} item(s))")
        stats["new" if verb == "new" else "updated"] += 1

    return stats


def cmd_sync(args):
    cfg = load_config()
    manifest = se.Manifest(MANIFEST_FILE)
    apply_changes = args.apply

    print("DRY RUN - nothing will be written. Re-run with --apply to make changes.\n"
          if not apply_changes else "APPLYING CHANGES\n")

    totals = {"new": 0, "updated": 0, "unchanged": 0, "skipped_foreign": 0, "failed": 0}
    with sync_playwright() as pw:
        ctx, page, ver = start_session(pw, allow_interactive=args.login_if_needed)
        if not ctx:
            return 1
        print()
        for course in cfg["courses"]:
            if args.course and course["code"].replace(" ", "").upper() != \
                    args.course.replace(" ", "").upper():
                continue
            print(f"[{course['code']}]")
            if not course.get("orgUnitId"):
                print("    - no Brightspace course mapped; skipping")
                continue
            try:
                stats = sync_course(page, ver, course, cfg, manifest, apply_changes)
            except Exception as e:
                print(f"    ! error: {e}")
                stats = {"failed": 1}
            for k, v in stats.items():
                totals[k] = totals.get(k, 0) + v
        # Roll the (possibly refreshed) cookies forward so the next run starts warm.
        save_session(ctx, quiet=True)
        close_quietly(ctx)

    if apply_changes:
        manifest.save()

    print("\n" + "-" * 52)
    print(f"  new:              {totals['new']}")
    print(f"  updated:          {totals['updated']}")
    print(f"  unchanged:        {totals['unchanged']}")
    print(f"  yours, untouched: {totals['skipped_foreign']}")
    print(f"  failed:           {totals['failed']}")
    print("-" * 52)
    if not apply_changes and (totals["new"] or totals["updated"]):
        print("Dry run only. Re-run with --apply to write these files.")
    return 1 if totals["failed"] else 0


def main():
    p = argparse.ArgumentParser(prog="bsync")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="Open a browser to sign in and save the session")

    d = sub.add_parser("discover", help="List enrolments and orgUnitIds")
    d.add_argument("--headed", action="store_true", help="Show the browser window")

    pr = sub.add_parser("probe", help="Dump raw API shapes for one course")
    pr.add_argument("--ou", type=int, required=True, help="orgUnitId")

    sy = sub.add_parser("sync", help="Sync course content into local folders")
    sy.add_argument("--apply", action="store_true",
                    help="Actually write files (default is a dry run)")
    sy.add_argument("--course", help="Limit to one course code, e.g. 'HIST 101'")
    sy.add_argument("--login-if-needed", action="store_true",
                    help="If the session is dead, open a browser to sign in, "
                         "then continue the sync in the same run")

    args = p.parse_args()
    apply_config(load_config())
    return {"login": cmd_login, "discover": cmd_discover,
            "probe": cmd_probe, "sync": cmd_sync}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
