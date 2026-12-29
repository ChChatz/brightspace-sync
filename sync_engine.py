"""Content walking, downloading and manifest bookkeeping for bsync.

Safety contract: this module only ever writes or overwrites files recorded in the
manifest. Anything found on disk that the tool did not download is left untouched,
so hand-dropped files in the destination folder are never clobbered.
"""
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from html import unescape
from urllib.parse import parse_qs, quote, unquote, urlparse

# File-body downloads only. Playwright's default request timeout is 30s, and a
# Brightspace server can be slow enough that a mid-sized file blows through it: a
# 7.7 MB lab manual took 21s on a good attempt and timed out twice at the default.
DOWNLOAD_TIMEOUT_MS = 300_000

# Windows-illegal characters, plus control chars.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize(name, fallback="untitled"):
    """Make a Brightspace title safe as a single Windows path component."""
    name = unquote(name or "").replace(" ", " ")
    name = _ILLEGAL.sub("-", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if name.upper().split(".")[0] in _RESERVED:
        name = f"_{name}"
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:110] + dot + ext) if dot and len(ext) <= 8 else name[:120]
    return name or fallback


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


class Manifest:
    """Records every file this tool owns, keyed by path relative to the sync root."""

    def __init__(self, path):
        self.path = Path(path)
        self.data = {"version": 1, "files": {}}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and "files" in loaded:
                    self.data = loaded
            except (json.JSONDecodeError, OSError):
                pass

    @property
    def files(self):
        return self.data["files"]

    def owns(self, rel):
        return rel in self.files

    def record(self, rel, **fields):
        """Mark a path as owned, and save at once.

        A run that is stopped part-way must not forget the files it already wrote:
        they would look like yours and never be updated again. Only called with
        --apply, so a dry run still writes nothing.
        """
        self.files[rel] = {**fields, "syncedAt": datetime.now(timezone.utc).isoformat()}
        try:
            self.save()
        except OSError:
            # Briefly locked by a cloud-sync client or antivirus. The entry stays in
            # memory; the next record, or the save at the end of the run, writes it.
            pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def walk_content(api, page, ver, ou, log=print):
    """Walk a course's content tree once.

    Returns {"topics": [(module_path, topic)], "modules": [(module_path, title, html)]}.

    Modules are collected as well as topics because instructors put real files behind
    links in a module's description -- "Day N" style pages often hold the lecture
    slides that way, and a topic-only walk misses them entirely.

    The content/root/ endpoint is shallow, so each module is fetched separately and
    topics lacking a Url are resolved through their detail endpoint.
    """
    status, root = api(page, f"/d2l/api/le/{ver}/{ou}/content/root/")
    if status != 200 or not isinstance(root, list):
        log(f"    ! content root unavailable (status={status})")
        return {"topics": [], "modules": [], "link_topics": []}

    found = []
    modules = []
    # TopicType 3 = link topics. Video lectures are LTI links that launch Kaltura;
    # kaltura_transcripts turns them into Markdown transcripts.
    link_topics = []
    seen_modules = set()

    def resolve_topic(entry):
        if entry.get("Url"):
            return entry
        st, det = api(page, f"/d2l/api/le/{ver}/{ou}/content/topics/{entry['Id']}")
        if st != 200 or not isinstance(det, dict):
            log(f"    ~ skipped topic {entry['Id']} {entry.get('Title')!r} (detail status={st})")
            return None
        return det

    def descend(entries, trail):
        for e in entries or []:
            if e.get("Type") == 1:
                t = resolve_topic(e)
                if not t or not t.get("Url"):
                    continue
                if t.get("TopicType") == 1:
                    found.append((list(trail), t))
                elif t.get("TopicType") == 3:
                    link_topics.append((list(trail), t))
            elif e.get("Type") == 0:
                mid = e.get("Id")
                if mid in seen_modules:
                    continue
                seen_modules.add(mid)
                sub_trail = trail + [sanitize(e.get("Title", "Module"))]
                desc = (e.get("Description") or {}).get("Html") or ""
                if desc:
                    modules.append((list(sub_trail), e.get("Title", "Module"), desc))
                st, struct = api(page, f"/d2l/api/le/{ver}/{ou}/content/modules/{mid}/structure/")
                if st == 200 and isinstance(struct, list):
                    descend(struct, sub_trail)
                else:
                    log(f"    ~ module {mid} {e.get('Title')!r} structure status={st}")

    descend(root, [])
    return {"topics": found, "modules": modules, "link_topics": link_topics}


# Links inside a module description. Brightspace wraps most of them in quickLink.d2l
# with a type= telling you what they point at; only type=coursefile is a real file.
_A_TAG = re.compile(r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*?>(.*?)</a>', re.I | re.S)
_NOISE = ("/shared/HTML-Template-Library/", "s.brightspace.com/lib",
          "templates.lcs.brightspace.com")


def classify_link(href):
    """Return (kind, file_id). kind is coursefile / quiz / lti / external / other."""
    h = unescape(href)
    if "type=coursefile" in h or "isCourseFile=true" in h:
        q = parse_qs(urlparse(h).query)
        fid = unquote((q.get("fileId") or [""])[0]).replace("+", " ")
        if not fid and "isCourseFile=true" in h:
            fid = unquote(urlparse(h).path).replace("+", " ").lstrip("/")
        return "coursefile", fid
    for kind in ("quiz", "lti", "dropbox", "discussion", "content"):
        if f"type={kind}" in h:
            return kind, ""
    if h.startswith("http"):
        return "external", ""
    return "other", ""


def extract_links(html):
    """Pull classified links out of a module description.

    Returns a list of {href, text, kind, file_id}, with template CSS/font noise
    dropped so the result is only links a person actually put there.
    """
    out = []
    for href, inner in _A_TAG.findall(html or ""):
        if any(n in href for n in _NOISE):
            continue
        if href.startswith(("#", "mailto:", "javascript:")):
            continue
        text = re.sub(r"<[^>]+>", "", inner)
        text = re.sub(r"\s+", " ", unescape(text)).strip()
        kind, fid = classify_link(href)
        out.append({"href": unescape(href), "text": text, "kind": kind, "file_id": fid})
    return out


def enforced_prefix(topics):
    """Work out a course's /content/enforced/<prefix>/ segment from its topics.

    Course-file links give a path relative to that area, so we need the prefix to
    turn a fileId into a real URL. Derived rather than hardcoded per course.
    """
    for _, t in topics:
        parts = (t.get("Url") or "").split("/")
        # /content/enforced/<prefix>/...  ->  ['', 'content', 'enforced', prefix, ...]
        if len(parts) > 3 and parts[1] == "content" and parts[2] == "enforced":
            return parts[3]
    return None


def download_coursefile(page, host, prefix, file_id, quicklink=None):
    """Fetch a file referenced by a course-file link. Returns (bytes, note) or (None, why)."""
    if prefix and file_id:
        path = f"/content/enforced/{prefix}/{file_id}"
        encoded = "/".join(quote(seg) for seg in path.split("/"))
        try:
            r = page.request.get(f"{host}{encoded}", timeout=DOWNLOAD_TIMEOUT_MS)
            if r.status == 200:
                return r.body(), "enforced"
        except Exception as e:
            return None, f"enforced error: {e}"
    if quicklink:
        # Fallback: let Brightspace resolve the quickLink itself.
        try:
            url = quicklink if quicklink.startswith("http") else f"{host}{quicklink}"
            r = page.request.get(url, timeout=DOWNLOAD_TIMEOUT_MS)
            if r.status == 200:
                return r.body(), "quicklink"
            return None, f"status {r.status}"
        except Exception as e:
            return None, f"quicklink error: {e}"
    return None, "unresolvable"


def head_coursefile(page, host, prefix, file_id):
    """Cheap change-check for a course file: size + Last-Modified, no body transfer.

    Course-file links carry no LastModifiedDate from the API, so without this every
    run would re-download multi-megabyte slide decks just to hash them.
    """
    if not (prefix and file_id):
        return None
    path = f"/content/enforced/{prefix}/{file_id}"
    encoded = "/".join(quote(seg) for seg in path.split("/"))
    try:
        r = page.request.head(f"{host}{encoded}")
    except Exception:
        return None
    if r.status != 200:
        return None
    headers = r.headers
    try:
        size = int(headers.get("content-length") or 0) or None
    except ValueError:
        size = None
    return {"size": size, "lastModified": headers.get("last-modified")}


def render_links(by_module, host):
    """Non-file links (quizzes, Kahoot, Padlet, LTI tools) as a per-course Markdown list."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    lines = ["# Links from module pages", "",
             f"_Synced {stamp} from Brightspace._", "",
             "Activities and external tools linked inside each module's page.", ""]
    if not by_module:
        lines.append("_No links found._")
        return "\n".join(lines) + "\n"
    for module, links in by_module:
        if not links:
            continue
        lines.append(f"## {module}")
        for l in links:
            label = l["text"] or "(untitled)"
            href = l["href"]
            if href.startswith("/"):
                href = host + href
            lines.append(f"- **{l['kind']}** — [{label}]({href})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def local_path_for(course_dir, subfolder, module_path, topic, mirror):
    """Return the on-disk location for a topic file."""
    url = topic.get("Url") or ""
    filename = sanitize(os.path.basename(url.rstrip("/")) or topic.get("Title", "file"))
    base = Path(course_dir) / subfolder
    if mirror and module_path:
        base = base.joinpath(*module_path)
    return base / filename


def download_topic(page, host, ou, topic):
    """Fetch a topic's bytes. Returns (bytes, note) on success or (None, reason)."""
    url = topic.get("Url") or ""
    if url.startswith("/"):
        encoded = "/".join(quote(seg) for seg in url.split("/"))
        try:
            r = page.request.get(f"{host}{encoded}", timeout=DOWNLOAD_TIMEOUT_MS)
            if r.status == 200:
                return r.body(), "enforced"
        except Exception as e:
            return None, f"enforced path error: {e}"
    # Fallback: the zip-wrapped download endpoint.
    try:
        path = f"/d2l/le/content/{ou}/topics/files/download/{topic['Id']}/DirectFileTopicDownload"
        r = page.request.get(f"{host}{path}", timeout=DOWNLOAD_TIMEOUT_MS)
        if r.status == 200:
            return r.body(), "zip-fallback"
        return None, f"status {r.status}"
    except Exception as e:
        return None, f"download error: {e}"


def write_file(target, blob):
    """Atomic write so an interrupted run never leaves a truncated file."""
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".part")
    tmp.write_bytes(blob)
    os.replace(tmp, target)


_STAMP = re.compile(r"^_Synced .*_$", re.M)


def content_digest(text):
    """Hash a rendered Markdown body while ignoring its synced-at stamp.

    Without this, the timestamp alone changes the hash on every run and the file
    is rewritten each time, churning OneDrive for no reason.
    """
    return sha256_bytes(_STAMP.sub("", text).encode("utf-8"))


def _strip_html(html):
    text = re.sub(r"<br\s*/?>", "\n", html or "")
    text = re.sub(r"</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def render_announcements(items):
    """Announcements as a readable, greppable Markdown log, newest first."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    lines = ["# Announcements", "", f"_Synced {stamp} from Brightspace._", ""]
    ordered = sorted(
        items,
        key=lambda i: i.get("StartDate") or i.get("CreatedDate") or "",
        reverse=True,
    )
    for it in ordered:
        when = (it.get("StartDate") or it.get("CreatedDate") or "")[:10]
        lines.append(f"## {it.get('Title') or '(untitled)'}")
        if when:
            lines.append(f"*{when}*")
        body = it.get("Body") or {}
        text = (body.get("Text") or "").strip() or _strip_html(body.get("Html"))
        lines.append("")
        lines.append(text or "_(no body)_")
        for att in it.get("Attachments") or []:
            lines.append(f"- attachment: {att.get('FileName')}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


_ALLOWABLE = {
    0: "no restriction", 1: "files that can display in Brightspace",
    2: "files that can display or edit", 3: "PDF-convertible files",
    4: "images and video", 5: "custom list",
}

# Dropbox attachments land here, one subfolder per assignment. Deliberately not named
# "Assignments": many courses already have a content module by that name mirrored
# into the same destination folder, and the two must not mix.
DROPBOX_DIR = "Assignment Dropbox"


def render_assignments(folders):
    """Assignment folders with due dates, availability, instructions and attachments."""
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z")
    lines = ["# Assignments", "", f"_Synced {stamp} from Brightspace._", ""]
    visible = [f for f in folders or [] if not f.get("IsHidden")]
    if not visible:
        lines.append("_No assignment folders published._")
        return "\n".join(lines) + "\n"

    for f in sorted(visible, key=lambda x: x.get("DueDate") or "9999"):
        lines.append(f"## {f.get('Name') or '(untitled)'}")

        d = f.get("DueDate")
        lines.append(f"- **Due:** {d[:16].replace('T', ' ') + ' UTC' if d else 'no due date'}")

        av = f.get("Availability") or {}
        end = av.get("EndDate")
        if end:
            closes = end[:16].replace("T", " ")
            if av.get("EndDateAvailabilityType") == 0:
                lines.append(f"- **Closes:** {closes} UTC (access restricted after this)")
            else:
                lines.append(f"- Available until: {closes} UTC")

        exts = f.get("CustomAllowableFileTypes") or []
        if exts:
            lines.append(f"- Allowed file types: {', '.join(exts)}")
        elif f.get("AllowableFileType") is not None:
            lines.append("- Allowed file types: "
                         f"{_ALLOWABLE.get(f['AllowableFileType'], 'unknown')}")

        if f.get("DropboxType") == 1:
            lines.append("- Group submission")

        rubrics = (f.get("Assessment") or {}).get("Rubrics") or []
        if rubrics:
            lines.append("- Rubric: " + ", ".join(r.get("Name", "(unnamed)") for r in rubrics))

        for a in f.get("Attachments") or []:
            lines.append(f"- attachment: {a.get('FileName')} ({a.get('Size', 0):,} bytes)")
        for l in f.get("LinkAttachments") or []:
            lines.append(f"- link: {l.get('Name') or l.get('Href')} -> {l.get('Href')}")

        # NOT "Instructions" -- that key does not exist on the object D2L returns, and
        # reading it silently drops every assignment's instructions.
        # TotalFiles is omitted on purpose: it is always -1 for a student.
        instr = f.get("CustomInstructions") or {}
        text = (instr.get("Text") or "").strip() or _strip_html(instr.get("Html"))
        if text:
            lines.append("")
            lines.append(text)
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def dropbox_attachment_path(course_dir, subfolder, assignment_name, filename):
    """Where a dropbox attachment belongs: keyed on the assignment, never the filename
    alone, because nothing stops two assignments attaching files with the same name."""
    return (Path(course_dir) / subfolder / DROPBOX_DIR
            / sanitize(assignment_name or "Untitled assignment") / filename)


def download_dropbox_attachment(page, host, ver, ou, folder_id, file_id):
    """Fetch one assignment attachment. Returns (bytes, note) or (None, reason).

    The route takes NO trailing slash; adding one returns 404 with an empty body.
    The response is raw file bytes, so this cannot go through api().
    """
    path = f"/d2l/api/le/{ver}/{ou}/dropbox/folders/{folder_id}/attachments/{file_id}"
    try:
        r = page.request.get(f"{host}{path}", timeout=DOWNLOAD_TIMEOUT_MS)
    except Exception as e:
        return None, f"attachment error: {e}"
    if r.status != 200:
        return None, f"status {r.status}"
    return r.body(), "dropbox"
