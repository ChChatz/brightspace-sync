# brightspace-sync

Mirror your **D2L Brightspace** courses into ordinary local folders: every content
file, the slides hidden behind links in module pages, assignment attachments,
announcements, assignment instructions, and (optionally) video-lecture transcripts and
files your professors share from OneDrive.

It is one click (or a daily schedule), it signs you in through your school's normal
SSO + MFA, and it **never overwrites or deletes a file you put there yourself**.

```
HIST 101/
└── _materials/
    ├── Week 01 - Introduction/
    │   ├── Syllabus.pdf
    │   ├── Lecture 1 slides.pptx              ← linked inside the module page
    │   └── Transcript - Welcome video.md      ← Kaltura captions (optional)
    ├── Assignment Dropbox/
    │   └── Essay 1/Essay 1 prompt.docx
    ├── announcements.md
    ├── assignments.md                          ← due dates + full instructions
    └── links.md                                ← quizzes, Kahoot, Padlet, LTI tools
```

Plain Python + [Playwright](https://playwright.dev/python/). No AI at runtime, no
Brightspace API key, no admin rights: it uses **your own signed-in browser session**
and only reads what you can already see as a student.

---

## Contents

- [What gets synced](#what-gets-synced)
- [Quick start (Windows)](#quick-start-windows)
- [Quick start (macOS / Linux)](#quick-start-macos--linux)
- [Everyday use](#everyday-use)
- [Commands](#commands)
- [Configuration at a glance](#configuration-at-a-glance)
- [How your files are protected](#how-your-files-are-protected)
- [Sign-in and MFA](#sign-in-and-mfa)
- [Tweaking it to your needs](#tweaking-it-to-your-needs) → full guide in
  [`docs/CUSTOMIZING.md`](docs/CUSTOMIZING.md)
- [Project layout](#project-layout)
- [Privacy and terms of use](#privacy-and-terms-of-use)

More docs: [How it works](docs/HOW-IT-WORKS.md) ·
[Troubleshooting](docs/TROUBLESHOOTING.md) · [Customizing](docs/CUSTOMIZING.md)

---

## What gets synced

| # | What | Where it lands | Config flag |
|---|---|---|---|
| 1 | **Content files** published as topics, mirroring the module tree | `_materials/<Module>/<Sub-module>/file` | always on |
| 2 | **Files linked inside module descriptions** (`quickLink … type=coursefile`), which is where many instructors put lecture slides | the module's folder, marked `[linked]` | always on |
| 3 | **Non-file links** from module pages (quizzes, LTI tools, Kahoot, Padlet…) as an index | `links.md` | always on |
| 4 | **Announcements**, newest first | `announcements.md` | `announcements` |
| 5 | **Assignments**: due/close dates, allowed file types, rubric names, full instructions | `assignments.md` | `assignments` |
| 6 | **Assignment attachments** (files attached to a dropbox) | `Assignment Dropbox/<assignment>/` | `dropbox_attachments` |
| 7 | **OneDrive/SharePoint share links** found in HTML topics or module pages (folder links pull every file, recursively) | next to the page that links them, marked `[OneDrive]` | `sharepoint_links` |
| 8 | **Kaltura video transcripts** from published caption tracks | `Transcript - <title>.md` in the module folder | `transcripts.enabled` |

Things it **deliberately never opens**: quizzes, discussions and dropbox submission
pages. Loading those can mark content viewed or touch proctored-quiz launch flows.

Publisher tools (Cengage, Pearson…) aren't opened either, with **one exception**: if you
turn transcripts on, then in a course that also has Kaltura videos, a publisher link may
be opened once in a hidden browser to check whether it's a video. To rule that out, set
`"browser_fallback": false`
([details](docs/CUSTOMIZING.md#video-transcripts-kaltura)).

## Quick start (Windows)

You need **Python 3.10+** on your PATH (python.org installer → tick *Add python.exe to
PATH*).

1. **Get the code.** Clone or download this repo and put it somewhere permanent. A
   good layout is the repo *inside* the folder that holds your course folders:

   ```
   Fall 2026/
   ├── brightspace-sync/      ← this repo
   ├── HIST 101/
   └── CS 210/
   ```

   (Anywhere works; see `root` in [configuration](#configuration-at-a-glance).)

2. **Install.** Double-click `scripts\windows\setup.cmd`. It builds a private Python
   environment and a Chromium browser in `%USERPROFILE%\bsync-env` (~150 MB), outside
   OneDrive on purpose.

3. **Configure.** Copy `config.example.json` to `config.json` and set `host` to your
   school's Brightspace URL (the address bar when you're on the Brightspace home page,
   e.g. `https://brightspace.yourschool.edu`, `https://yourschool.brightspace.com`,
   `https://d2l.yourschool.edu`).

4. **Sign in.** Double-click `scripts\windows\login.cmd`. A browser window opens. Sign
   in normally (SSO + MFA). Leave it open until the console says it succeeded.

5. **Find your courses.** Open PowerShell in the repo folder (in File Explorer, open
   `brightspace-sync`, type `powershell` in the address bar and press Enter), then run:

   ```powershell
   & "$env:USERPROFILE\bsync-env\venv\Scripts\python.exe" bsync.py discover
   ```

   It lists every enrolment and prints a ready-to-paste `"courses"` block. Paste the
   courses you want into `config.json`, set each `folder` to the name of the local
   course folder, and **create those folders** if they don't exist yet.

6. **Dry run, then sync.** In the same PowerShell window:

   ```powershell
   & "$env:USERPROFILE\bsync-env\venv\Scripts\python.exe" bsync.py sync
   ```

   A dry run lists everything it *would* download and writes nothing. When it looks
   right, double-click `scripts\windows\sync.cmd`.

7. *(Optional)* `scripts\windows\create-shortcut.cmd` puts a **Brightspace Sync**
   shortcut on your Desktop. `scripts\windows\create-task.cmd` schedules a daily run at
   09:45. Pass a different time with `create-task.cmd 07:30`.

## Quick start (macOS / Linux)

The Python code is cross-platform; only the one-click `.cmd` helpers are Windows-only.

```bash
python3 -m venv ~/bsync-env/venv
~/bsync-env/venv/bin/pip install -r requirements.txt
~/bsync-env/venv/bin/python -m playwright install chromium

cp config.example.json config.json        # then set "host"
~/bsync-env/venv/bin/python bsync.py login
~/bsync-env/venv/bin/python bsync.py discover
~/bsync-env/venv/bin/python bsync.py sync            # dry run
~/bsync-env/venv/bin/python bsync.py sync --apply --login-if-needed
```

Schedule it with `cron` or `launchd` if you like. Keep `--login-if-needed` only when
you'll be at the machine, because it may open a browser window for MFA.

## Everyday use

Double-click **Brightspace Sync** (or `scripts\windows\sync.cmd`). That's it.

- If your saved session still works, it syncs silently.
- If it has lapsed, it first tries a silent SSO refresh.
- If your school demands MFA again, **a browser window opens**. Sign in and the sync
  carries on by itself in the same run.

The summary at the end:

```
  new:              3
  updated:          1
  unchanged:        212
  yours, untouched: 4
  failed:           0
```

## Commands

Run these from the repo folder with the environment's Python, as in the quick start.

| Command | What it does |
|---|---|
| `bsync.py login` | Opens a browser to sign in (SSO + MFA) and saves the session |
| `bsync.py discover` | Lists all enrolments + their `orgUnitId`s and prints a config snippet |
| `bsync.py probe --ou 123456` | Dumps raw API shapes for one course into `state/` (debugging) |
| `bsync.py sync` | **Dry run**: reports what would change, writes nothing |
| `bsync.py sync --apply` | Downloads and writes files |
| `bsync.py sync --apply --course "HIST 101"` | Only that course |
| `bsync.py sync --apply --login-if-needed` | Opens a browser for sign-in if needed, then continues |

Without `--login-if-needed`, a dead session makes the command fail fast instead of
blocking. That's the right choice for anything unattended.

## Configuration at a glance

`config.json` (copied from [`config.example.json`](config.example.json); git ignores
it):

| Key | Meaning |
|---|---|
| `host` | Your Brightspace base URL. **Required.** |
| `root` | Folder that contains your course folders. Relative to the repo; default `..` (the repo's parent). Absolute paths and `~` work. |
| `courses[]` | `code` (label and `--course` filter), `folder` (subfolder of `root`, must exist), `orgUnitId` (from `discover`) |
| `sync.destination_subfolder` | Where inside each course folder files go. Default `_materials`. Use `"."` to write straight into the course folder. |
| `sync.mirror_module_structure` | `true` = one folder per module, `false` = everything flat |
| `sync.announcements` / `assignments` / `dropbox_attachments` / `sharepoint_links` | Feature toggles |
| `sync.transcripts.*` | Kaltura transcripts; see [customizing](docs/CUSTOMIZING.md#video-transcripts-kaltura) |
| `auth.idp_markers` | Extra URL fragments that mean *your identity provider wants a human* (for Okta, Shibboleth, CAS…) |

Environment overrides: `BSYNC_HOME` (venv/profile/session location), `BSYNC_PROFILE`,
`BSYNC_SESSION`, `BSYNC_CONFIG` (use a config file elsewhere).

## How your files are protected

- Every file the tool writes is recorded in `state/manifest.json`. **It only ever
  overwrites paths listed there.** Anything else already on disk is reported as
  `kept yours, not overwritten` and left alone. Drop your own notes into
  `_materials/` freely.
- **Don't write notes directly on a synced file.** If you annotate a downloaded slide
  deck and the instructor later updates it, the new version replaces yours. Save your
  annotated copy under a different name and it will never be touched. The same goes for
  `announcements.md`, `assignments.md`, `links.md` and transcripts.
- **There is no delete code path.** If an instructor unpublishes a file, your local
  copy stays.
- Downloads are **atomic** (`file.part` → rename), so an interrupted run never leaves
  a half-written file. The manifest is saved after every file, so the next run picks up
  where it stopped.
- Unchanged files cost nothing. Change detection uses Brightspace's
  `LastModifiedDate`, HTTP `HEAD` size and `Last-Modified`, declared attachment sizes,
  or SharePoint's size and modified time, and only then a SHA-256.
- Markdown summaries ignore their own "synced at" timestamp when checking for
  changes, so an unchanged course doesn't churn your cloud sync every run.

## Sign-in and MFA

Brightspace issues *session* cookies that a browser profile doesn't keep, so the tool
captures the whole cookie jar with Playwright's `storage_state()` right after you sign
in and re-injects it next time. The session file and browser profile live in
`%USERPROFILE%\bsync-env\` (or `~/bsync-env`), **never** in the repo or a synced
folder, because they contain live tokens.

Many universities (anything using Microsoft Entra Conditional Access, for example)
force an interactive MFA prompt every day or so no matter what cookies you have.
That's policy, not a bug. This is why the recommended command is
`sync --apply --login-if-needed`: it handles the occasional MFA prompt in the same
run.

`login` tells you how many *authentication* cookies it captured
(`ESTSAUTHPERSISTENT`, `_shibsession_*`…). It deliberately ignores long-lived
telemetry cookies, which would otherwise make it look like you're signed in for a
year.

**The tool never types or submits your credentials.** You always sign in yourself.

## Tweaking it to your needs

The full, step-by-step guide is **[`docs/CUSTOMIZING.md`](docs/CUSTOMIZING.md)**. The
most common tweaks:

| I want to… | Do this |
|---|---|
| Use a different school | Set `host`, run `discover`, replace `courses` |
| Put files directly in the course folder | `"destination_subfolder": "."` |
| Flat folders instead of the module tree | `"mirror_module_structure": false` |
| Skip announcements / assignments | set the flag to `false` |
| Get lecture transcripts | `"transcripts": {"enabled": true, …}` (Kaltura only) |
| Pull professors' OneDrive folders | `"sharepoint_links": true` (Microsoft 365 schools) |
| Keep course folders somewhere else | `"root": "D:/School/Fall 2026"` |
| Different sync time | `scripts\windows\create-task.cmd 07:30` |
| Non-Microsoft SSO (Okta, Shibboleth, CAS) | add its login-page URL fragment to `auth.idp_markers` |
| Rename transcript files | `"filename_template": "{title} (transcript).md"` |
| Add a new kind of content | see [Adding a new sync pass](docs/CUSTOMIZING.md#adding-a-new-sync-pass) |

## Project layout

```
bsync.py                CLI (login / discover / probe / sync), auth, per-course orchestration
sync_engine.py          content walk, downloads, manifest, Markdown renderers
sharepoint_links.py     OneDrive/SharePoint share links → files
kaltura_transcripts.py  Kaltura video → caption track → Markdown transcript
config.example.json     template for your config.json
scripts/windows/        setup, login, one-click sync, scheduled task, Desktop shortcut
tests/test_auth.py      offline tests (Playwright is stubbed; no browser or network)
docs/                   customizing guide, internals, troubleshooting
state/                  created at runtime: manifest, caches, logs (git-ignored)
```

Run the tests:

```bash
python tests/test_auth.py
```

## Privacy and terms of use

- Everything stays on your machine. Outbound traffic goes only to your Brightspace
  host, plus, when those features are enabled, your school's SharePoint
  (`*.sharepoint.com`, same sign-in, read-only) and `cdnapisec.kaltura.com`
  (anonymous caption download; no school credentials are sent there).
- It reads only what your student account can already see, at human-like volume.
  Still, **check your institution's acceptable-use policy** before automating access,
  and don't redistribute course materials you don't have rights to.
- Not affiliated with or endorsed by D2L, Microsoft, or Kaltura.

MIT licensed. See [`LICENSE`](LICENSE).
