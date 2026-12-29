# How it works

Internals for anyone changing the code. Every fact below was verified against a live
Brightspace instance with a student account. Student-visible behavior often differs
from D2L's (instructor-oriented) documentation.

## Run flow

```
bsync.py sync
 ├─ load + apply config.json          host, root, IdP markers
 ├─ start_session()
 │   ├─ open persistent Chromium profile, inject saved cookies (session.json)
 │   ├─ GET /d2l/api/lp/1.0/users/whoami            200 → signed in
 │   ├─ else refresh_session(): load /d2l/home and let the SSO redirect chain run
 │   └─ else (only with --login-if-needed) reopen headed and wait for you
 ├─ for each course:
 │   ├─ walk_content()                content tree → file topics, link topics, module HTML
 │   ├─ pass 1  file topics           → files
 │   ├─ pass 2  module-description coursefile links → files     [linked]
 │   ├─ pass 3  Kaltura link topics   → transcripts             [transcript]
 │   ├─ pass 4  SharePoint share links → files                  [OneDrive]
 │   ├─ pass 5  other module links    → links.md
 │   ├─ pass 6  dropbox list          → attachments + assignments.md
 │   └─ pass 7  news                  → announcements.md
 ├─ save refreshed cookies
 └─ final manifest save (only with --apply; also saved after every file)
```

## Authentication

- D2L's `d2lSessionVal` / `d2lSecureSessionVal` are **session cookies** (no expiry).
  A persistent Chromium profile drops them when the browser closes, so a profile
  alone does *not* keep you signed in. The fix is to capture `ctx.storage_state()`
  while the browser is open and re-inject it with `ctx.add_cookies()`.
- All cookies are saved, not just Brightspace's. The identity provider's cookie
  (Entra `ESTSAUTHPERSISTENT`, Shibboleth `_shibsession_*`) is what makes a *silent*
  refresh possible: loading `/d2l/home` walks D2L → SSO → IdP → auto-submitted SAML
  POST → fresh D2L session, with no typing.
- A silent refresh is judged failed as soon as the browser is parked on an IdP URL
  (`_INTERACTIVE_MARKERS` + `auth.idp_markers`) after the page settles.
- Conditional Access policies commonly force interactive MFA daily *regardless* of
  cookie lifetime. Hence `--login-if-needed`.
- Cookie persistence is judged by **auth cookie names**, never by lifetime. Microsoft
  telemetry cookies (`wlidperf`, `brcap`) live 388 days and say nothing about
  sign-in.

## Content tree

- `GET /d2l/api/le/{v}/{ou}/content/root/` is **shallow**: topics come back without
  `Url`/`TopicType` and nested modules are empty. Walk each module with
  `/content/modules/{id}/structure/` and resolve bare topics with
  `/content/topics/{id}`.
- `Type` 0 = module, 1 = topic. `TopicType` 1 = file, 3 = link.
- File topics download from their own `Url` (`/content/enforced/<prefix>/…`). The
  fallback `/d2l/le/content/{ou}/topics/files/download/{id}/DirectFileTopicDownload`
  returns a **zip wrapper**, so it's used only when the direct URL fails.
- A module's `Description.Html` often contains the real material:
  `quickLink.d2l?…type=coursefile&fileId=<path>`. The `fileId` resolves against
  `/content/enforced/<prefix>/`, where `<prefix>` is derived from any file topic's
  URL in the same course.
- Course-file links have no `LastModifiedDate`, so change detection is an HTTP `HEAD`
  (size + `Last-Modified`) before any download.

## Link classification

`quickLink` URLs carry `type=`: `coursefile`, `quiz`, `lti`, `dropbox`, `discuss`,
`content`. Only `coursefile` is downloaded and only `lti` is ever *followed* (for
video resolution). Quizzes, discussions and dropboxes are never requested: loading them
can mark content viewed or touch proctored-quiz (e.g. LockDown Browser) launch flows.

## Assignments (dropbox)

- Only the list route `GET /d2l/api/le/{v}/{ou}/dropbox/folders/` is student-readable.
  The per-folder detail route 404s. The list already has everything.
- Instructions are in `CustomInstructions` (Text/Html). There is **no `Instructions`
  key**; reading it silently yields nothing.
- `TotalFiles` is always `-1` for students; ignore it.
- Attachments: `GET …/dropbox/folders/{folderId}/attachments/{fileId}` with **no
  trailing slash**. With one it 404s with an empty body.
- `Attachments[].Size` is exact, which makes it a free change check (no HEAD, no body).

## Kaltura transcripts

Video lectures are LTI link topics. Two resolution paths:

| LTI | How the Kaltura entry id is found |
|---|---|
| 1.1 | Following the topic's quicklink redirects to `/d2l/le/lti/{ou}/toolLaunch/{linkId}/…`. `linkId` appears in `GET /d2l/api/le/{v}/lti/link/{ou}/`, whose `Url` contains `/entryid/1_xxxxxxxx/`. Pure HTTP. |
| 1.3 | Redirects to `/d2l/lti/orgUnit/{ou}/link/{linkId}/componentLaunch`, and `linkId` is **absent** from that table. The only student route is rendering the topic and scanning `page.frames` (the player is several frames deep, inside shadow roots). The result is cached, so it costs one render per video, ever. |

Guards: the browser fallback runs only in courses whose LTI table has Kaltura entries,
because a publisher LTI 1.3 launch is indistinguishable by metadata (same `ToolId`,
same `ActivityType`). In a course with both, a publisher LTI 1.3 link is therefore
rendered once and then cached as "not Kaltura". Links found in the table *without* an entry id are cached as
"not Kaltura" (`-`).

Captions come from Kaltura's public API with an **anonymous widget session**
(`session.startWidgetSession`, `widgetId=_<partnerId>`). No school credentials are
involved. One `caption_captionasset.list` call covers the whole course, and
`caption_captionasset.serve` returns the raw SRT/VTT (don't pass `format`, or it comes
back wrapped in JSON). Track preference: ready → preferred language → SRT → human over
auto → default.

## SharePoint / OneDrive share links

1. **Navigate the browser to the share link first.** That *redeems* it for the session.
   Before that, the shares API answers 401 (no SharePoint cookie yet) or 403 *"The
   sharing link no longer exists"* (cookie present, link not redeemed). The 403 is
   misleading, because the link is fine.
2. `GET https://<tenant>.sharepoint.com/_api/v2.0/shares/u!<base64url(link)>/driveItem`
3. Folders: `…/_api/v2.0/drives/{driveId}/items/{id}/children`, paged via
   `@odata.nextLink`.
4. Each file has exact `size`, `lastModifiedDateTime` and a pre-authenticated
   `@content.downloadUrl`.

Navigation happens in a separate tab so the Brightspace page is undisturbed. Entra SSO
from the Brightspace sign-in carries over silently when the tenant is the same.

## The manifest

`state/manifest.json`:

```json
{ "version": 1,
  "files": {
    "HIST 101/_materials/Week 01/Syllabus.pdf": {
      "orgUnitId": 123456, "topicId": 789, "url": "/content/enforced/…/Syllabus.pdf",
      "lastModified": "2026-08-30T14:02:11.000Z", "size": 183422,
      "sha256": "…", "syncedAt": "2026-09-01T13:45:02+00:00" } } }
```

Keys are paths relative to `root`. Being in the manifest is what gives the tool
permission to overwrite a path. Deleting `state/manifest.json` makes every existing
file "yours", so nothing would be overwritten again. To force one file to
re-download, delete **both** the local file and its manifest entry.

## Windows specifics

- `bsync.py` forces UTF-8 stdout/stderr. Redirected output (the scheduled task's log)
  is otherwise cp1252 and crashes on characters like `→` in a title.
- File downloads use a 300 s timeout (`DOWNLOAD_TIMEOUT_MS`). Playwright's 30 s
  default times out on slow servers.
- `sanitize()` makes titles safe as Windows path components: illegal characters,
  reserved names (`CON`, `NUL`…), trailing dots and spaces, and a 120-character cap.
