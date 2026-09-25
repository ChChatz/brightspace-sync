"""Files behind OneDrive/SharePoint share links on Brightspace pages.

Some instructors host nothing in Brightspace itself: module topics are small HTML
pages whose only content is a link to a folder on the professor's OneDrive, and
syllabus/schedule module descriptions link single files there. This module follows
those links and mirrors the files next to the page that links them.

Works when your school's Microsoft 365 tenant is the same identity provider you use
for Brightspace, so the SSO session carries over.

Resolution chain (verified live):
  1. Navigate the browser to the share link. This "redeems" it for the session: before
     that, the shares API answers 401 (no SharePoint cookie yet) or 403 "The sharing
     link no longer exists" (cookie present, this link not yet opened). Entra SSO from
     the Brightspace sign-in carries over silently.
  2. GET /_api/v2.0/shares/u!<base64url(link)>/driveItem -> the item (file or folder).
  3. Folder -> GET /_api/v2.0/drives/{driveId}/items/{id}/children (paged).
  4. Each file carries size, lastModifiedDateTime and a pre-authenticated
     @content.downloadUrl.

Placement:
  - link inside an HTML topic  -> <topic dir>/<topic name without .html>/...
  - link in a module description -> <module path>/...  (a folder share adds its name)

Read-only against SharePoint: GETs and page navigations only.
"""
import base64
import re
from pathlib import Path

import sync_engine as se

_SHARE = re.compile(r"^https://[a-z0-9-]+\.sharepoint\.com/:[a-z]:/", re.I)
_HTML_TOPIC = (".html", ".htm")
_JSON = {"Accept": "application/json"}


def is_share_link(href):
    return bool(_SHARE.match(href or ""))


def _encode_share(url):
    return "u!" + base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")


def _origin(url):
    m = re.match(r"^(https://[^/]+)", url)
    return m.group(1)


def _get_json(page, url):
    try:
        r = page.request.get(url, headers=_JSON)
    except Exception as e:
        return None, str(e)
    if r.status != 200:
        return r.status, r.text()[:200]
    try:
        return 200, r.json()
    except Exception:
        return r.status, "non-JSON response"


def resolve_share(page, link):
    """Return (item, None) or (None, reason) for one share link."""
    try:
        page.goto(link, wait_until="domcontentloaded", timeout=45_000)
    except Exception:
        # Office web viewers can keep loading; the redemption cookie is set early.
        pass
    host = _origin(link)
    status, item = _get_json(page, f"{host}/_api/v2.0/shares/{_encode_share(link)}/driveItem")
    if status != 200:
        where = (page.url or "").split("?")[0]
        hint = " (sign-in required?)" if "login.microsoftonline.com" in where else ""
        return None, f"share lookup status={status}{hint}"
    return item, None


def list_files(page, host, item, rel_dir=()):
    """Yield (relative_dir_parts, file_item) under a folder item, recursing into subfolders."""
    drive = (item.get("parentReference") or {}).get("driveId")
    url = f"{host}/_api/v2.0/drives/{drive}/items/{item['id']}/children"
    while url:
        status, data = _get_json(page, url)
        if status != 200:
            raise RuntimeError(f"folder listing status={status} for {item.get('name')!r}")
        for child in data.get("value", []):
            if "folder" in child:
                yield from list_files(page, host, child, rel_dir + (se.sanitize(child["name"]),))
            elif "file" in child:
                yield rel_dir, child
        url = data.get("@odata.nextLink")


def _html_of_topic(page, host, ou, topic, target, manifest, root):
    """Topic HTML: the synced copy when the tool owns it, else a fresh fetch."""
    rel = target.relative_to(root).as_posix()
    rec = manifest.files.get(rel)
    if rec and target.exists() and rec.get("size") == target.stat().st_size:
        try:
            return target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    blob, _ = se.download_topic(page, host, ou, topic)
    return blob.decode("utf-8", errors="replace") if blob else ""


def collect_links(page, host, ou, folder, sub, mirror, topics, modules, manifest, root):
    """Return [(link, base_dir, is_topic)] in discovery order, de-duplicated."""
    out, seen = [], set()

    for module_path, topic in topics:
        url = topic.get("Url") or ""
        if not url.lower().endswith(_HTML_TOPIC):
            continue
        target = se.local_path_for(folder, sub, module_path, topic, mirror)
        html = _html_of_topic(page, host, ou, topic, target, manifest, root)
        base = target.parent / se.sanitize(Path(target.name).stem)
        for l in se.extract_links(html):
            if is_share_link(l["href"]) and (l["href"], base) not in seen:
                seen.add((l["href"], base))
                out.append((l["href"], base, True))

    for module_path, _title, html in modules:
        base = Path(folder) / sub
        if mirror and module_path:
            base = base.joinpath(*module_path)
        for l in se.extract_links(html):
            if is_share_link(l["href"]) and (l["href"], base) not in seen:
                seen.add((l["href"], base))
                out.append((l["href"], base, False))
    return out


def sync_share_links(page, host, ou, folder, sub, mirror, topics, modules, manifest,
                     root, apply_changes, log=print):
    """Mirror every file behind a share link. Returns a stats dict like sync_course's."""
    stats = {"new": 0, "updated": 0, "unchanged": 0, "skipped_foreign": 0, "failed": 0}
    # A separate tab, so navigating to SharePoint never disturbs the Brightspace page.
    sp_page = page.context.new_page()
    try:
        links = collect_links(sp_page, host, ou, folder, sub, mirror, topics, modules,
                              manifest, root)
        if links:
            log(f"    {len(links)} OneDrive/SharePoint link(s)")

        claimed = set()
        for link, base, from_topic in links:
            item, why = resolve_share(sp_page, link)
            if item is None:
                log(f"    ! share link failed ({why}): {link}")
                stats["failed"] += 1
                continue

            sp_host = _origin(link)
            if "folder" in item:
                # From a topic the topic name already is the folder; from a module
                # description, keep the shared folder's own name.
                dest = base if from_topic else base / se.sanitize(item["name"])
                try:
                    entries = [(dest.joinpath(*parts), f)
                               for parts, f in list_files(sp_page, sp_host, item)]
                except RuntimeError as e:
                    log(f"    ! {e}: {link}")
                    stats["failed"] += 1
                    continue
            else:
                entries = [(base, item)]

            for dest_dir, f in entries:
                target = dest_dir / se.sanitize(f["name"])
                rel = target.relative_to(root).as_posix()
                if rel in claimed:
                    continue
                claimed.add(rel)
                _sync_one(sp_page, ou, link, target, rel, f, manifest, apply_changes,
                          stats, log)
    finally:
        try:
            sp_page.close()
        except Exception:
            pass
    return stats


def _sync_one(page, ou, link, target, rel, f, manifest, apply_changes, stats, log):
    record = manifest.files.get(rel)
    size = f.get("size")
    modified = f.get("lastModifiedDateTime")

    # Never touch a file this tool did not create.
    if target.exists() and record is None:
        log(f"    = kept yours, not overwritten: {rel}")
        stats["skipped_foreign"] += 1
        return

    # The listing carries exact size and modified time, so unchanged files cost nothing.
    if (record and target.exists() and record.get("lastModified") == modified
            and record.get("size") == size and target.stat().st_size == size):
        stats["unchanged"] += 1
        return

    verb = "update" if record else "new"
    if not apply_changes:
        log(f"    + would {verb} {rel} ({size:,} bytes)   [OneDrive]")
        stats[verb if verb == "new" else "updated"] += 1
        return

    dl = f.get("@content.downloadUrl")
    if not dl:
        log(f"    ! failed {rel}: no download URL")
        stats["failed"] += 1
        return
    try:
        r = page.request.get(dl, timeout=se.DOWNLOAD_TIMEOUT_MS)
        blob = r.body() if r.status == 200 else None
        why = f"status {r.status}"
    except Exception as e:
        blob, why = None, f"download error: {e}"
    if blob is None:
        log(f"    ! failed {rel}: {why}")
        stats["failed"] += 1
        return
    if size is not None and len(blob) != size:
        # A truncated or error body must not be recorded as the file.
        log(f"    ! failed {rel}: size mismatch (declared {size:,}, got {len(blob):,})")
        stats["failed"] += 1
        return

    digest = se.sha256_bytes(blob)
    fields = dict(orgUnitId=ou, topicId=None, url=link, sharepointId=f.get("id"),
                  lastModified=modified, size=len(blob), sha256=digest)
    if record and record.get("sha256") == digest and target.exists():
        manifest.record(rel, **fields)
        stats["unchanged"] += 1
        return
    se.write_file(target, blob)
    manifest.record(rel, **fields)
    log(f"    + {verb:6} {rel}  ({len(blob):,} bytes, onedrive)")
    stats["new" if verb == "new" else "updated"] += 1
