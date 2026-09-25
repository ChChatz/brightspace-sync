# Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `No config found at …config.json` | First run | Copy `config.example.json` → `config.json` |
| `Set "host" in config.json …` | `host` is still the placeholder, or not `https://` | Set your Brightspace URL (see [Customizing §1](CUSTOMIZING.md#1-point-it-at-your-school)) |
| `Python environment missing` from a `.cmd` | `setup.cmd` not run, or `BSYNC_HOME` set only in one shell | Run `scripts\windows\setup.cmd`; set `BSYNC_HOME` as a *user* environment variable |
| `Not signed in.` | Session expired, and no `--login-if-needed` | Run `login.cmd` or `sync.cmd` (which prompts automatically) |
| A browser window pops up almost every day | Your school's Conditional Access forces MFA periodically | Expected. Sign in; the sync continues. Cookies can't get around this. |
| `login` says *no persistent AUTHENTICATION cookie* | You didn't get or choose "Stay signed in?", or your IdP uses cookie names the report doesn't know | Harmless; sync still works. See [Customizing §7](CUSTOMIZING.md#7-sign-in-with-a-non-microsoft-identity-provider) |
| Silent refresh takes ~75 s before opening a window | Your IdP's login URL isn't recognized | Add a fragment of it to `auth.idp_markers` |
| `! local folder missing: …` | The course `folder` doesn't exist under `root` | Create it, or fix `folder` / `root` |
| `= kept yours, not overwritten: …` | A file already exists at that path and the tool didn't create it | Working as designed. To let the tool own it, delete your copy |
| Everything re-downloads after moving folders | Manifest paths are relative to `root`; you changed `root`/`folder`/`destination_subfolder` | Expected, once. Old copies stay; delete them yourself if unwanted |
| `! content root unavailable (status=403)` | Wrong `orgUnitId`, or you're no longer enrolled | Re-run `discover` |
| `! dropbox folders unavailable` | Course has assignments turned off, or a permissions quirk | Set `assignments` and `dropbox_attachments` to `false` for a quiet run |
| `~ no captions published for …` | The video has no caption track | Nothing to fetch; ask the instructor to enable captions |
| `! Kaltura partner id could not be derived` | No LTI 1.1 Kaltura links to read it from | Set `sync.transcripts.partner_id` |
| `! share link failed (share lookup status=401/403)` | Your Microsoft 365 sign-in differs from Brightspace's, or the share isn't visible to you | Open the link in a normal browser to check access; otherwise turn `sharepoint_links` off |
| `'charmap' codec can't encode character` | Old copy of `bsync.py`, or piping through another tool that forces cp1252 | Current `bsync.py` forces UTF-8; make sure you're running it |
| Large downloads time out | Slow server | Raise `DOWNLOAD_TIMEOUT_MS` in `sync_engine.py` |
| Scheduled task ran but nothing happened | Check the log | `state\last-run.log`; `schtasks /query /tn "Brightspace Sync" /v` |

## Things that look like good ideas but don't work

These were tried and failed, so don't spend time on them again:

- **Relying on a persistent browser profile to stay signed in.** D2L's cookies are
  session cookies; the profile discards them. Save and re-inject `storage_state()`
  instead (the current design).
- **Reusing cookies from your everyday Chrome.** Chrome 127+ encrypts cookies to the
  Chrome binary (App-Bound Encryption), and reading them is exactly what infostealer
  malware does. Security tools will rightly flag it. The tool's own profile gets
  the same IdP cookie legitimately.
- **Expecting a long-lived IdP cookie to mean weeks of silent sync.** Conditional
  Access can demand MFA daily even with an 88-day cookie.
- **Walking only `content/root/`.** It's shallow; you'll get topics without URLs.
- **`DirectFileTopicDownload` as the main download route.** It returns a zip wrapper
  (2.5 MB wrapping a 12 KB file).
- **The dropbox *detail* endpoint as a student.** 404. The list endpoint has
  everything.
- **Rendering every unmapped LTI link to find videos.** It would launch quizzes and
  publisher eTextbooks on every run. Only `type=lti`, only in Kaltura courses, and
  the results are cached.
- **Calling the SharePoint shares API without opening the link first.** 401/403 until
  the browser has visited the share URL.

## Getting a useful bug report

```bash
python bsync.py sync --course "HIST 101" > dry-run.txt 2>&1
python bsync.py probe --ou 123456
```

`state/probe_<ou>.json` holds raw API shapes. **Review it before sharing**: it contains
course content, names and IDs. Never share `session.json` or anything from the browser
profile.
