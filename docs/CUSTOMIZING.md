# Customizing brightspace-sync

A complete guide to adapting the tool to your school, your folder habits and your
schedule, from config-only changes up to adding a new kind of content.

- [1. Point it at your school](#1-point-it-at-your-school)
- [2. Choose where files go](#2-choose-where-files-go)
- [3. Pick your courses](#3-pick-your-courses)
- [4. Turn features on and off](#4-turn-features-on-and-off)
- [5. Video transcripts (Kaltura)](#video-transcripts-kaltura)
- [6. OneDrive / SharePoint links](#6-onedrive--sharepoint-links)
- [7. Sign-in with a non-Microsoft identity provider](#7-sign-in-with-a-non-microsoft-identity-provider)
- [8. Scheduling](#8-scheduling)
- [9. Where the runtime lives](#9-where-the-runtime-lives)
- [10. Changing the Markdown output](#10-changing-the-markdown-output)
- [11. Adding a new sync pass](#adding-a-new-sync-pass)
- [12. Rules to keep when you change code](#12-rules-to-keep-when-you-change-code)
- [Full config reference](#full-config-reference)

---

## 1. Point it at your school

Set `host` in `config.json` to your Brightspace base URL, with no path and no trailing
slash:

```json
"host": "https://brightspace.yourschool.edu"
```

How to find it: sign in to Brightspace in any browser, open the home page, and copy
everything up to (not including) `/d2l/`. Common shapes are
`https://<school>.brightspace.com`, `https://brightspace.<school>.edu`, and
`https://d2l.<school>.edu`.

The tool refuses to run while `host` is still the `example.edu` placeholder.

API versions (`le`, `lp`) are discovered at runtime from `/d2l/api/versions/`, so you
never need to set them.

## 2. Choose where files go

Three settings decide every path:

```
<root> / <course.folder> / <sync.destination_subfolder> / <module path…> / <file>
```

| Setting | Default | Examples |
|---|---|---|
| `root` | `".."` (the folder containing this repo) | `"D:/School/Fall 2026"`, `"~/Documents/School"` |
| `courses[].folder` | — | `"HIST 101"`, `"History/HIST 101"` |
| `sync.destination_subfolder` | `"_materials"` | `"Brightspace"`, `"."` (straight into the course folder) |
| `sync.mirror_module_structure` | `true` | `false` puts every file directly in the destination folder |

Notes:

- The course folder must **already exist**. The tool reports
  `local folder missing` rather than creating a folder in the wrong place because of
  a typo.
- The manifest records paths **relative to `root`**. If you later change `root`,
  `folder` or `destination_subfolder`, files at the new location will download fresh.
  Old copies at the old location stay where they are (nothing is ever deleted).
- Put your own files anywhere, including inside the destination folder. The tool only
  overwrites files it created.
- With `mirror_module_structure: false`, two modules containing a same-named file
  (`Slides.pdf` in every week, say) map to one path and overwrite each other on every
  run. Keep it `true` unless your courses name their files uniquely.

## 3. Pick your courses

```bash
python bsync.py discover
```

prints every enrolment (organizations, groups, course offerings) and then a
`"courses"` block with just the course offerings, already formatted for
`config.json`:

```json
[
  { "code": "HIST101_FA26_01", "folder": "HIST 101 - World History", "orgUnitId": 123456 }
]
```

Edit freely:

- `code` is only a label and the `--course` filter. Make it short (`"HIST 101"`).
  The filter ignores case and spaces, so `--course hist101` works.
- `folder` is the local folder name under `root`.
- `orgUnitId` is what actually identifies the course. Don't change it.

To stop syncing a course, delete its entry, or set `"orgUnitId": null` to keep it
listed but skipped. The raw enrolment list is saved to `state/discovery.json`.

## 4. Turn features on and off

All under `"sync"`:

| Flag | Default | Produces |
|---|---|---|
| `announcements` | `true` | `announcements.md` |
| `assignments` | `true` | `assignments.md` (due and close dates, allowed types, rubric names, full instructions) |
| `dropbox_attachments` | `true` | `Assignment Dropbox/<assignment>/<file>` |
| `sharepoint_links` | `false` | files behind OneDrive/SharePoint share links (see §6) |
| `transcripts.enabled` | `false` | Kaltura caption transcripts (see §5) |

Content topics, module-linked files and `links.md` are always on; they're the core
of the tool.

## Video transcripts (Kaltura)

Turn on with:

```json
"transcripts": {
  "enabled": true,
  "partner_id": null,
  "language_prefix": "en",
  "sentences_per_paragraph": 5,
  "browser_fallback": true,
  "filename_template": "Transcript - {title}.md"
}
```

| Option | Meaning |
|---|---|
| `partner_id` | Your school's Kaltura partner id. `null` = derive it from the LTI link table (works for most schools). If you get *partner id could not be derived*, find it in any Kaltura player URL (`…/p/<partnerId>/…`, or `https://<partnerId>-<n>.kaf.kaltura.com`) and set it. |
| `language_prefix` | Preferred caption language (`"en"`, `"es"`, `"fr"`…). Falls back to any ready track. |
| `sentences_per_paragraph` | How captions are reflowed into paragraphs |
| `browser_fallback` | LTI 1.3 video links aren't visible in the API; with this on, each such video is rendered **once** in a hidden browser to find its Kaltura id, then cached in `state/kaltura_entries.json` |
| `filename_template` | `{title}` is the video's topic title |

It only works if instructors publish captions (auto-generated ones count). Videos with
no captions are reported as `no captions published` and skipped. Transcripts come
from video *link topics*; videos embedded inside a module's description page are not
captured.

The browser fallback only runs in courses whose LTI table already shows Kaltura
entries. That's deliberate: from metadata alone, a publisher tool launch (Cengage,
Pearson…) looks identical to a Kaltura launch. So in a course that uses **both**, an
LTI 1.3 publisher link may be opened once, then remembered as "not Kaltura" and skipped
from then on. If you don't want that, set `"browser_fallback": false`; you lose
transcripts for LTI 1.3 videos only.

**Other video platforms** (Panopto, YuJa, Echo360, YouTube) aren't supported. To add
one, copy the structure of `kaltura_transcripts.py`. See
[Adding a new sync pass](#adding-a-new-sync-pass).

## 6. OneDrive / SharePoint links

Some instructors keep files on their OneDrive and just link them from Brightspace. With
`"sharepoint_links": true`, every `https://<tenant>.sharepoint.com/:x:/…` share link
found in an HTML content topic or a module description is followed:

- a **folder** link pulls every file in it, recursively;
- a **file** link pulls that file;
- files land next to the page that linked them. A link inside `Chapter 05.html` goes
  to a `Chapter 05/` folder beside it, and a link in a module description goes to
  that module's folder.

Requirements: your school's Microsoft 365 must use the **same sign-in** as Brightspace
(true for most schools on Entra ID), and the share must be visible to you. The tool
only reads. Opening a share counts as a view, the same as clicking it.

## 7. Sign-in with a non-Microsoft identity provider

Sign-in works with any identity provider, because you sign in by hand in a real
browser. The only IdP-specific part is **detecting that silent refresh has stopped on
a login page**, so the tool can open a window for you (or fail fast when unattended)
instead of waiting out a 75-second timeout.

Microsoft Entra ID and ADFS are built in. For anything else, add a fragment of your
login page's URL:

```json
"auth": {
  "idp_markers": ["okta.com", "/idp/profile/", "/cas/login", "duosecurity.com"]
}
```

To find it, run `login`, and when the sign-in page appears, copy a distinctive part of
its URL.

The `login` report counts Microsoft (`ESTSAUTH*`) and Shibboleth (`_shibsession_*`)
cookies as authentication cookies. With another IdP it may print *no persistent
authentication cookie was captured*. That's only a report, and sync still works. To
teach it your IdP's cookie names, add them to `auth_names` in
`report_idp_persistence()` in `bsync.py`.

## 8. Scheduling

**Windows:** `scripts\windows\create-task.cmd [HH:MM]` registers a daily Task
Scheduler task (default `09:45`) that runs `sync-task.cmd`:

- runs only while you're logged in (so it can show an MFA window), and catches up
  if the PC was off;
- never pauses; logs the run to `state/last-run.log`;
- uses `--login-if-needed`. If you'd rather it never pop up a window, remove that
  flag from `sync-task.cmd`. It will then just log `Not signed in` when MFA is due.

Change the time by re-running `create-task.cmd 07:30`. Remove it with
`schtasks /delete /tn "Brightspace Sync" /f`.

**macOS/Linux:** a crontab line, for example:

```cron
45 9 * * 1-5  cd ~/School/brightspace-sync && ~/bsync-env/venv/bin/python bsync.py sync --apply >> state/last-run.log 2>&1
```

## 9. Where the runtime lives

| Thing | Default | Override |
|---|---|---|
| venv + Chromium | `%USERPROFILE%\bsync-env\venv` | `BSYNC_HOME` |
| browser profile | `<BSYNC_HOME>\profile` | `BSYNC_PROFILE` |
| saved session | `<BSYNC_HOME>\session.json` | `BSYNC_SESSION` |
| config | `<repo>\config.json` | `BSYNC_CONFIG` |
| manifest, caches, logs | `<repo>\state\` | — |

Keep `BSYNC_HOME` **out of OneDrive, Dropbox, iCloud and Google Drive**. The session
file holds live login tokens, and a 150 MB environment doesn't belong in cloud sync.

If you set `BSYNC_HOME`, set it as a user environment variable so the `.cmd` scripts
see it too.

## 10. Changing the Markdown output

The renderers are small, plain functions in `sync_engine.py`:

| File | Function |
|---|---|
| `announcements.md` | `render_announcements(items)` |
| `assignments.md` | `render_assignments(folders)` |
| `links.md` | `render_links(by_module, host)` |
| transcripts | `render_markdown(...)` in `kaltura_transcripts.py` |

Rules:

- Keep the `_Synced <timestamp>_` line exactly in that form, or remove it. The change
  check (`content_digest`) strips it so a re-render with no real changes doesn't
  rewrite the file.
- After changing a renderer, the next `--apply` rewrites those files once (their
  content changed). That's expected.
- Dates from Brightspace are UTC. `render_assignments` prints them as `… UTC`. Convert
  with `datetime.fromisoformat(d.replace("Z", "+00:00")).astimezone()` if you want
  local time.

## Adding a new sync pass

Each kind of content is a self-contained **pass** inside `sync_course()` in
`bsync.py`. To add one (say, a video platform or a new API endpoint):

1. **Probe first.** `python bsync.py probe --ou <id>` dumps real API responses to
   `state/`. Add your endpoint to the `endpoints` dict in `cmd_probe` to see its
   shape before writing code. Student-visible routes differ from the documented
   instructor ones; some 404 for students.
2. **Write the pass as a function** in its own module, returning the standard stats
   dict:
   `{"new": 0, "updated": 0, "unchanged": 0, "skipped_foreign": 0, "failed": 0}`.
3. **Follow the per-file pattern** every pass uses:

   ```python
   rel = target.relative_to(root).as_posix()
   record = manifest.files.get(rel)

   if target.exists() and record is None:            # not ours: never touch
       log(f"    = kept yours, not overwritten: {rel}"); stats["skipped_foreign"] += 1; continue
   if record and <cheap metadata says unchanged>:    # no download
       stats["unchanged"] += 1; continue
   if not apply_changes:                             # dry run: report only
       log(f"    + would {'update' if record else 'new'} {rel}"); ...; continue

   blob = <download>
   se.write_file(target, blob)                       # atomic
   manifest.record(rel, orgUnitId=ou, url=..., lastModified=..., size=len(blob),
                   sha256=se.sha256_bytes(blob))
   ```

4. **Wire it in** behind a config flag, inside a `try/except` that counts a failure
   rather than raising. One broken feature must never sink a course's sync:

   ```python
   if cfg["sync"].get("my_feature"):
       import my_feature
       try:
           s = my_feature.sync_it(page=page, host=HOST, ou=ou, ..., apply_changes=apply_changes, log=print)
       except Exception as e:
           print(f"    ! my_feature error: {e}"); s = {"failed": 1}
       for k in stats: stats[k] += s.get(k, 0)
   ```

5. **Verify** with the gate in §12.

HTTP calls: use `api(page, path)` for JSON endpoints on your Brightspace (it reuses
the signed-in browser session), and `page.request.get(url, timeout=se.DOWNLOAD_TIMEOUT_MS)`
for file bodies.

## 12. Rules to keep when you change code

These make the tool safe to run unattended. Keep them:

1. **Only overwrite manifest-recorded paths.** Everything else is `kept yours`.
2. **No delete path.** Never add one.
3. **Atomic writes** via `se.write_file`.
4. **Dry run writes nothing**: no files, no manifest, no caches. Check
   `state/manifest.json`'s modified time after a dry run.
5. **Never follow quiz / discussion / dropbox / publisher links.** Filter by the
   quicklink `type=` before making any request.
6. **Never type or submit credentials.**
7. **Unattended runs must not block.** Only `--login-if-needed` may open a window.

**Correctness gate for any change:**

```bash
python tests/test_auth.py                     # offline tests
python bsync.py sync --course "X"             # dry run: sensible, writes nothing
python bsync.py sync --apply --course "X"     # apply
python bsync.py sync --apply --course "X"     # must report 0 new / 0 updated / 0 failed
```

The second `--apply` is the important one. If it re-downloads anything, your change
check is broken.

---

## Full config reference

```jsonc
{
  "host": "https://brightspace.example.edu",   // required, no trailing slash
  "root": "..",                                 // course folders live here
  "courses": [
    { "code": "HIST 101",                       // label + --course filter
      "folder": "HIST 101",                     // under root; must exist
      "orgUnitId": 123456 }                     // from `discover`; null = skip
  ],
  "sync": {
    "destination_subfolder": "_materials",      // "." = the course folder itself
    "mirror_module_structure": true,
    "announcements": true,
    "assignments": true,
    "dropbox_attachments": true,
    "sharepoint_links": false,
    "transcripts": {
      "enabled": false,
      "partner_id": null,                       // null = derive from LTI links
      "language_prefix": "en",
      "sentences_per_paragraph": 5,
      "browser_fallback": true,
      "filename_template": "Transcript - {title}.md"
    }
  },
  "auth": {
    "idp_markers": []                           // extra IdP login-URL fragments
  }
}
```

Keys beginning with `_` are ignored, so use them as comments.
