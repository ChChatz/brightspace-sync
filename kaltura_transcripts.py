#!/usr/bin/env python3
"""Kaltura lecture-transcript sync for bsync.

Video lectures in Brightspace are LTI link topics (TopicType 3) that launch Kaltura.
walk_content drops them, so none of a course's video material reaches disk today. This
module resolves each link topic to a Kaltura entry id, pulls the published caption
track and writes a readable Markdown transcript into the same module folder the rest of
that module mirrors into.

Two resolution paths, because institutions commonly run both LTI versions:

  LTI 1.1  the quicklink redirects to /d2l/le/lti/{ou}/toolLaunch/{linkId}/{token},
           and {linkId} is present in /d2l/api/le/{ver}/lti/link/{ou}/, whose Url field
           already contains /entryid/{entryId}/. Pure HTTP, no page loads.

  LTI 1.3  the quicklink redirects to /d2l/lti/orgUnit/{ou}/link/{linkId}/componentLaunch
           and {linkId} is absent from that API. The only student-reachable route is to
           render the topic and read the frame tree. Results are cached so this costs
           one page load per video ever, not per run.

Kaltura is reached anonymously with a widget session. No institution credentials are
involved on that side, and nothing there can expire the way the D2L session does.

See docs/HOW-IT-WORKS.md for the verified protocol.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import sync_engine as se

KALTURA_API = "https://cdnapisec.kaltura.com/api_v3"
HTTP_TIMEOUT = 60
FALLBACK_SETTLE_MS = 5000
# Cached in place of an entry id for LTI links known not to be Kaltura, so they are
# not re-probed on every run.
NOT_KALTURA = "-"

_ENTRY_RE = re.compile(r"/entryid/(1_[a-z0-9]+)", re.I)
_TOOLLAUNCH_RE = re.compile(r"/toolLaunch/(\d+)/(\d+)")
_COMPONENTLAUNCH_RE = re.compile(r"/lti/orgUnit/\d+/link/(\d+)/componentLaunch", re.I)
_TARGET_LINK_URI_RE = re.compile(
    r"name=['\"]target_link_uri['\"]\s+value=['\"]([^'\"]+)['\"]", re.I)
_PARTNER_HOST_RE = re.compile(r"//(\d+)-\d+\.kaf\.kaltura\.com", re.I)

_SRT_TIME = re.compile(r"(\d{2}:\d{2}:\d{2})[,.]\d{3}\s*-->\s*(\d{2}:\d{2}:\d{2})[,.]\d{3}")
_SENTENCE = re.compile(r"[^.!?]+[.!?]+[\"')\]]*\s*|[^.!?]+$")


# --------------------------------------------------------------------------- cache

class EntryCache:
    """topicId -> entryId, so the LTI 1.3 browser fallback runs once per video."""

    def __init__(self, path):
        self.path = Path(path)
        self.data = {}
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (json.JSONDecodeError, OSError):
                pass

    def get(self, topic_id):
        return self.data.get(str(topic_id))

    def put(self, topic_id, entry_id):
        self.data[str(topic_id)] = entry_id

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)


# ----------------------------------------------------------------- brightspace side

def lti_link_index(api, page, ver, ou, log=print):
    """Return ({ltiLinkId: entryId}, partner_id_or_None, {every ltiLinkId}) for a course.

    The third value matters: a link id that IS in the table but has no entryid is a
    known non-Kaltura tool, so it must not be sent to the browser fallback. Only ids
    absent from the table altogether (LTI 1.3) are candidates for rendering.

    Non-200 means the course has no readable LTI link table. Callers treat that as
    "no Kaltura here" rather than as a failure.
    """
    status, links = api(page, f"/d2l/api/le/{ver}/lti/link/{ou}/")
    if status != 200 or not isinstance(links, list):
        log(f"    ~ LTI link table unavailable (status={status}); transcripts skipped")
        return {}, None, set()

    index, partner, all_ids = {}, None, set()
    for link in links:
        all_ids.add(str(link.get("LtiLinkId")))
        url = str(link.get("Url") or "")
        m = _ENTRY_RE.search(url)
        if not m:
            continue
        index[str(link.get("LtiLinkId"))] = m.group(1)
        if partner is None:
            pm = _PARTNER_HOST_RE.search(url)
            if pm:
                partner = pm.group(1)
    return index, partner, all_ids


_QUICKLINK_TYPE_RE = re.compile(r"[?&](?:amp;)?type=([a-z]+)", re.I)


def quicklink_type(topic):
    """The type= in a topic's quicklink: 'lti', 'quiz', 'discuss', 'dropbox', ..."""
    m = _QUICKLINK_TYPE_RE.search(topic.get("Url") or "")
    return m.group(1).lower() if m else None


def link_id_for_topic(page, host, topic):
    """Follow a topic's quicklink and pull the LTI link id out of the final URL.

    The rCode in the quicklink is opaque and cannot be mapped offline, so the request
    has to be made. Works for both LTI versions; only the URL shape differs.

    Returns (link_id, "1.1" | "1.3") or (None, None).
    """
    url = topic.get("Url") or ""
    if not url.startswith("/"):
        return None, None
    try:
        r = page.request.get(f"{host}{url}")
    except Exception:
        return None, None
    final = getattr(r, "url", "") or ""
    m = _TOOLLAUNCH_RE.search(final)
    if m:
        return m.group(1), "1.1"
    m = _COMPONENTLAUNCH_RE.search(final)
    if m:
        return m.group(1), "1.3"
    return None, None


def entry_id_via_browser(page, host, ou, topic_id, log=print):
    """LTI 1.3 fallback: render the topic and read the frame tree.

    The Kaltura player sits several frames deep and inside shadow roots, so DOM queries
    from the top document never reach it. page.frames flattens the whole tree.

    Returns (entry_id, outcome) where outcome is "found", "not_kaltura" (the page
    loaded but holds no Kaltura player -- safe to cache) or "error" (retry next run).
    """
    tab = None
    try:
        tab = page.context.new_page()
        tab.goto(f"{host}/d2l/le/content/{ou}/viewContent/{topic_id}/View",
                 wait_until="load", timeout=60000)
        tab.wait_for_timeout(FALLBACK_SETTLE_MS)

        # Best case: a frame has already landed on the Kaltura page.
        for f in tab.frames:
            m = _ENTRY_RE.search(f.url or "")
            if m:
                return m.group(1), "found"

        # Otherwise recover the intermediate launch URL and parse the LTI form.
        for f in tab.frames:
            m = _TOOLLAUNCH_RE.search(f.url or "")
            if not m:
                continue
            try:
                r = page.request.get(
                    f"{host}/d2l/le/lti/{ou}/toolLaunch/{m.group(1)}/{m.group(2)}")
                html = r.text()
            except Exception:
                continue
            # LTI 1.3 hides it in target_link_uri; LTI 1.1 puts it in the form action.
            tm = _TARGET_LINK_URI_RE.search(html)
            candidate = urllib.parse.unquote(tm.group(1)) if tm else html
            em = _ENTRY_RE.search(candidate)
            if em:
                return em.group(1), "found"
        return None, "not_kaltura"
    except Exception as e:
        log(f"    ~ browser fallback failed for topic {topic_id}: {e}")
        return None, "error"
    finally:
        if tab is not None:
            try:
                tab.close()
            except Exception:
                pass


# --------------------------------------------------------------------- kaltura side

def _kaltura_post(service, action, params):
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        f"{KALTURA_API}/service/{service}/action/{action}",
        data=data, headers={"User-Agent": "bsync-transcripts/1"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        return r.read()


def _kaltura_json(service, action, params):
    params = dict(params, format="1")
    body = _kaltura_post(service, action, params)
    payload = json.loads(body.decode("utf-8", "replace"))
    if isinstance(payload, dict) and payload.get("objectType") == "KalturaAPIException":
        raise RuntimeError(f"{payload.get('code')}: {payload.get('message')}")
    return payload


def widget_session(partner_id):
    """Anonymous KS. No credentials, valid well beyond one sync run."""
    return _kaltura_json("session", "startWidgetSession",
                         {"widgetId": f"_{partner_id}"})["ks"]


def caption_index(ks, entry_ids, chunk=100):
    """{entryId: [caption asset, ...]} for many entries in as few calls as possible."""
    out = {}
    ids = list(entry_ids)
    for i in range(0, len(ids), chunk):
        batch = ids[i:i + chunk]
        payload = _kaltura_json("caption_captionasset", "list", {
            "ks": ks,
            "filter:objectType": "KalturaAssetFilter",
            "filter:entryIdIn": ",".join(batch),
            "pager:pageSize": "500",
        })
        for obj in payload.get("objects") or []:
            out.setdefault(obj.get("entryId"), []).append(obj)
    return out


def pick_caption(assets, language_prefix="en"):
    """Ready track, right language, human-corrected over auto, default over the rest."""
    ready = [a for a in assets or [] if a.get("status") == 2]
    if not ready:
        return None
    preferred = [a for a in ready
                 if str(a.get("languageCode") or "").lower().startswith(language_prefix)]
    pool = preferred or ready

    def rank(a):
        return (
            0 if str(a.get("format")) == "1" else (1 if str(a.get("format")) == "3" else 2),
            1 if "auto generated" in str(a.get("label") or "").lower() else 0,
            0 if a.get("isDefault") else 1,
        )

    return sorted(pool, key=rank)[0]


def serve_caption(ks, caption_asset_id):
    """Raw caption bytes. Do not pass format here or Kaltura wraps it in JSON."""
    url = (f"{KALTURA_API}/service/caption_captionasset/action/serve"
           f"/captionAssetId/{urllib.parse.quote(caption_asset_id)}"
           f"?ks={urllib.parse.quote(ks, safe='')}")
    req = urllib.request.Request(url, headers={"User-Agent": "bsync-transcripts/1"})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
        body = r.read()
    if body[:1] == b"{" and b"KalturaAPIException" in body:
        raise RuntimeError(body[:300].decode("utf-8", "replace"))
    return body


# ------------------------------------------------------------------------ rendering

def parse_captions(raw):
    """SRT or WebVTT -> ([text, ...], last_end_timecode). BOM-safe."""
    text = raw.decode("utf-8-sig", "replace").replace("\r", "")
    cues, last_end = [], None
    for block in re.split(r"\n\s*\n", text):
        lines = [l for l in block.split("\n") if l.strip()]
        if not lines:
            continue
        if lines[0].strip().upper().startswith(("WEBVTT", "NOTE")):
            continue
        i = 0
        if re.fullmatch(r"\d+", lines[0].strip()):
            i = 1
        if i < len(lines) and "-->" in lines[i]:
            m = _SRT_TIME.search(lines[i])
            if m:
                last_end = m.group(2)
            i += 1
        body = " ".join(lines[i:]).strip()
        if body:
            cues.append(body)
    return cues, last_end


def render_markdown(title, course_label, module_label, topic_id, entry_id,
                    caption_label, raw, sentences_per_paragraph=5):
    cues, runtime = parse_captions(raw)
    flat = re.sub(r"\s+", " ", " ".join(cues)).strip()
    sentences = _SENTENCE.findall(flat) or ([flat] if flat else [])
    paragraphs = []
    for i in range(0, len(sentences), sentences_per_paragraph):
        para = "".join(sentences[i:i + sentences_per_paragraph]).strip()
        if para:
            paragraphs.append(para)
    body = "\n\n".join(paragraphs)
    words = len(body.split())
    return (
        f"# {title}\n\n"
        f"**Course:** {course_label}  \n"
        f"**Module:** {module_label}  \n"
        f"**Source:** Brightspace content topic {topic_id} (Kaltura entry `{entry_id}`)  \n"
        f"**Captions:** {caption_label}  \n"
        f"**Runtime:** {runtime or 'unknown'}  \n"
        f"**Word count:** {words:,}\n\n"
        "> Auto generated captions, lightly reflowed into paragraphs. Timestamps "
        "removed; wording is verbatim and may contain transcription errors.\n\n"
        "---\n\n"
        f"{body}\n"
    )


# ----------------------------------------------------------------------- entry point

def sync_transcripts(api, page, host, ver, ou, course_label, folder, sub, mirror,
                     link_topics, manifest, root, state_dir, apply_changes,
                     opts, log=print):
    """Sync one course's video transcripts. Returns the standard bsync stats dict."""
    stats = {"new": 0, "updated": 0, "unchanged": 0, "skipped_foreign": 0, "failed": 0}
    if not link_topics:
        return stats

    lang = opts.get("language_prefix", "en")
    spp = int(opts.get("sentences_per_paragraph", 5) or 5)
    template = opts.get("filename_template", "Transcript - {title}.md")
    allow_browser = bool(opts.get("browser_fallback", True))

    index, derived_partner, table_ids = lti_link_index(api, page, ver, ou, log=log)
    partner = opts.get("partner_id") or derived_partner
    cache = EntryCache(Path(state_dir) / "kaltura_entries.json")

    # --- resolve every link topic to an entry id -----------------------------------
    resolved, cache_dirty = [], False
    for module_path, topic in link_topics:
        topic_id = topic.get("Id")
        title = topic.get("Title")

        # Quizzes, discussions and dropboxes are link topics too. Never follow or
        # render them: loading those pages can mark content viewed or touch quiz
        # launch flows (e.g. Respondus LockDown). The quicklink type says which is
        # which without making any request.
        if quicklink_type(topic) != "lti":
            continue

        entry_id = cache.get(topic_id)
        if entry_id == NOT_KALTURA:
            continue
        if not entry_id:
            link_id, lti_version = link_id_for_topic(page, host, topic)
            if link_id and link_id in index:
                entry_id = index[link_id]
            elif link_id and link_id in table_ids:
                # In the link table but no Kaltura entry: a different LTI tool.
                cache.put(topic_id, NOT_KALTURA)
                cache_dirty = True
                continue
            elif lti_version == "1.3" and allow_browser and index:
                # LTI 1.3 is absent from the link table; rendering is the only way.
                # Gated on `index`: only courses that demonstrably use Kaltura get
                # this. Topic metadata cannot tell a Kaltura launch from a Cengage or
                # other publisher launch (same ToolId and ActivityType), so without
                # the gate a course using e.g. Cengage would launch its eTextbook and
                # lab tools in a browser on every run.
                if not apply_changes:
                    log(f"    + would resolve {title!r} via browser (LTI 1.3)")
                    continue
                entry_id, outcome = entry_id_via_browser(page, host, ou, topic_id, log=log)
                if outcome == "not_kaltura":
                    log(f"    ~ {title!r} is not a Kaltura video; will not check again")
                    cache.put(topic_id, NOT_KALTURA)
                    cache_dirty = True
                    continue
                if not entry_id:
                    # Not cached: could be transient, so it is retried next run.
                    log(f"    ! could not resolve LTI 1.3 video {title!r} (topic {topic_id})")
                    stats["failed"] += 1
                    continue
            else:
                continue
            cache.put(topic_id, entry_id)
            cache_dirty = True
        resolved.append((module_path, topic, entry_id))

    # A dry run writes nothing, including the resolution cache.
    if cache_dirty and apply_changes:
        cache.save()
    if not resolved:
        return stats
    if not partner:
        log("    ! Kaltura partner id could not be derived; set sync.transcripts.partner_id")
        stats["failed"] += len(resolved)
        return stats

    # --- one caption-list call for the whole course --------------------------------
    try:
        ks = widget_session(partner)
        captions = caption_index(ks, {e for _, _, e in resolved})
    except (RuntimeError, urllib.error.URLError, OSError, ValueError) as e:
        log(f"    ! Kaltura unavailable ({e}); transcripts skipped")
        stats["failed"] += len(resolved)
        return stats

    for module_path, topic, entry_id in resolved:
        title = topic.get("Title") or entry_id
        asset = pick_caption(captions.get(entry_id), lang)
        if not asset:
            log(f"    ~ no captions published for {title!r} ({entry_id})")
            continue

        filename = se.sanitize(template.format(title=title))
        target = Path(folder) / sub
        if mirror and module_path:
            target = target.joinpath(*module_path)
        target = target / filename
        rel = target.relative_to(root).as_posix()
        record = manifest.files.get(rel)

        if target.exists() and record is None:
            log(f"    = kept yours, not overwritten: {rel}")
            stats["skipped_foreign"] += 1
            continue

        if (record and target.exists()
                and record.get("captionAssetId") == asset["id"]
                and record.get("lastModified") == str(asset.get("updatedAt"))
                and record.get("size") == target.stat().st_size):
            stats["unchanged"] += 1
            continue

        verb = "update" if record else "new"
        if not apply_changes:
            log(f"    + would {verb} {rel}   [transcript]")
            stats["new" if verb == "new" else "updated"] += 1
            continue

        try:
            raw = serve_caption(ks, asset["id"])
        except (RuntimeError, urllib.error.URLError, OSError) as e:
            log(f"    ! failed {rel}: {e}")
            stats["failed"] += 1
            continue

        module_label = module_path[-1] if module_path else "(course root)"
        text = render_markdown(title, course_label, module_label, topic.get("Id"),
                               entry_id, asset.get("label") or "unknown", raw, spp)
        blob = text.encode("utf-8")
        digest = se.sha256_bytes(blob)

        if record and record.get("sha256") == digest and target.exists():
            manifest.record(rel, orgUnitId=ou, topicId=topic.get("Id"),
                            url=f"kaltura:{entry_id}",
                            lastModified=str(asset.get("updatedAt")),
                            size=len(blob), sha256=digest, entryId=entry_id,
                            captionAssetId=asset["id"],
                            captionVersion=asset.get("version"))
            stats["unchanged"] += 1
            continue

        se.write_file(target, blob)
        manifest.record(rel, orgUnitId=ou, topicId=topic.get("Id"),
                        url=f"kaltura:{entry_id}",
                        lastModified=str(asset.get("updatedAt")),
                        size=len(blob), sha256=digest, entryId=entry_id,
                        captionAssetId=asset["id"],
                        captionVersion=asset.get("version"))
        log(f"    + {verb:6} {rel}  ({len(blob):,} bytes, {asset.get('label')}) [transcript]")
        stats["new" if verb == "new" else "updated"] += 1

    return stats
