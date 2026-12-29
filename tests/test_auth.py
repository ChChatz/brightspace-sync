"""Stubbed tests for the auth logic. No browser or network required."""
import sys, types, io, contextlib, tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta

# Stub playwright so bsync can be imported without it installed.
fake = types.ModuleType("playwright")
sync_api = types.ModuleType("playwright.sync_api")


class FakeError(Exception):
    pass


sync_api.sync_playwright = lambda: None
sync_api.Error = FakeError
fake.sync_api = sync_api
sys.modules["playwright"] = fake
sys.modules["playwright.sync_api"] = sync_api

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bsync

bsync.time.sleep = lambda s: None

results = []


def check(name, got, want=True):
    ok = got == want
    results.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


class FakePage:
    def __init__(self, signin_after=0, url="https://brightspace.example.edu/d2l/home",
                 goto_raises=False):
        self.polls = 0
        self.signin_after = signin_after
        self.url = url
        self.goto_raises = goto_raises

    def goto(self, u, **kw):
        if self.goto_raises:
            raise FakeError("networkidle timeout")

    def wait_for_load_state(self, *a, **kw):
        pass

    def is_closed(self):
        return False


def fake_api(page):
    def _api(pg, path):
        if path.endswith("whoami"):
            page.polls += 1
            if page.signin_after and page.polls >= page.signin_after:
                return 200, {"FirstName": "Ada", "LastName": "Lovelace"}
            return 403, "Forbidden"
        return 200, []
    return _api


print("refresh_session:")

p = FakePage(signin_after=1)
bsync.api = fake_api(p)
check("signs in right after goto", bsync.refresh_session(p, timeout_s=10))

p = FakePage(signin_after=3)
bsync.api = fake_api(p)
check("signs in after a few polls", bsync.refresh_session(p, timeout_s=20))

p = FakePage(signin_after=0, url="https://login.microsoftonline.com/common/oauth2/authorize")
bsync.api = fake_api(p)
t0 = bsync.time.time()
got = bsync.refresh_session(p, timeout_s=60)
check("parked on IdP page returns False", got, False)
check("and fails fast, no full timeout", bsync.time.time() - t0 < 5)

p = FakePage(signin_after=1, goto_raises=True)
bsync.api = fake_api(p)
check("survives goto timeout", bsync.refresh_session(p, timeout_s=10))


print("\nwait_for_signin:")

p = FakePage(signin_after=2)
bsync.api = fake_api(p)
check("returns payload once signed in", bool(bsync.wait_for_signin(p, timeout_s=20)))


class ClosedPage(FakePage):
    def is_closed(self):
        return True


p = ClosedPage(signin_after=0)
bsync.api = fake_api(p)
check("returns None if window closed", bsync.wait_for_signin(p, timeout_s=20), None)


print("\nreport_idp_persistence:")


class FakeCtx:
    def __init__(self, cookies):
        self._c = cookies

    def storage_state(self):
        return {"cookies": self._c}


def render(cookies):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        bsync.report_idp_persistence(FakeCtx(cookies))
    return buf.getvalue()


now = datetime.now(timezone.utc)
d88 = (now + timedelta(days=88)).timestamp()
d388 = (now + timedelta(days=388)).timestamp()

# REGRESSION: telemetry cookies with huge lifetimes must NOT be read as sign-in.
# The first version reported 'wlidperf' (388d) and claimed a year of silent auth,
# while the real auth cookie was 88 days and silent SSO failed the next morning.
out = render([
    {"domain": ".microsoftonline.com", "name": "wlidperf", "expires": d388},
    {"domain": ".login.microsoftonline.com", "name": "brcap", "expires": d388},
    {"domain": "brightspace.example.edu", "name": "d2lSessionVal", "expires": -1},
])
check("telemetry-only cookies do NOT count as auth", "WARNING" in out)
check("and 388-day telemetry is not advertised", "388" not in out)

# Real auth cookie present.
out = render([
    {"domain": ".login.microsoftonline.com", "name": "ESTSAUTHPERSISTENT", "expires": d88},
    {"domain": ".microsoftonline.com", "name": "wlidperf", "expires": d388},
])
check("real auth cookie is reported", "ESTSAUTHPERSISTENT" in out)
check("with its own lifetime, not the telemetry one",
      "88 day(s)" in out or "87 day(s)" in out)
check("telemetry still not advertised", "388 day(s)" not in out)
check("warns that a cookie != silent sign-in", "Conditional Access" in out)

# Shibboleth-style IdP.
out = render([
    {"domain": "sso.example.edu", "name": "_shibsession_abc123", "expires": d88},
])
check("shibboleth session cookie counts as auth", "_shibsession" in out)


print("\nconfig / host handling:")

bsync.HOST = "https://brightspace.example.edu"
check("host cookie matches exact host",
      bsync._host_cookie({"domain": "brightspace.example.edu"}))
check("host cookie matches parent domain",
      bsync._host_cookie({"domain": ".example.edu"}))
check("foreign cookie does not match",
      bsync._host_cookie({"domain": ".microsoftonline.com"}), False)
check("look-alike domain does not match",
      bsync._host_cookie({"domain": "notexample.edu"}), False)

markers_before = bsync._INTERACTIVE_MARKERS
bsync.apply_config({"host": "https://d2l.school.test/", "root": "..",
                    "auth": {"idp_markers": ["Okta.com"]}})
check("apply_config strips trailing slash", bsync.HOST, "https://d2l.school.test")
check("relative root resolves against the repo",
      bsync.ROOT, (Path(bsync.SCRIPT_DIR) / "..").resolve())
check("extra IdP markers are added, lower-cased", "okta.com" in bsync._INTERACTIVE_MARKERS)
check("default markers are kept", set(markers_before) <= set(bsync._INTERACTIVE_MARKERS))

try:
    bsync.apply_config({"host": "https://brightspace.example.edu"})
    check("placeholder host is rejected", False)
except SystemExit:
    check("placeholder host is rejected", True)

import sync_engine as se
out = se.render_links([("Week 1", [{"kind": "quiz", "text": "Quiz 1",
                                    "href": "/d2l/common/dialogs/quickLink/x"}])],
                      "https://d2l.school.test")
check("links.md makes relative links absolute on the configured host",
      "(https://d2l.school.test/d2l/common/dialogs/quickLink/x)" in out)

print("\nfile ownership / summaries:")

with tempfile.TemporaryDirectory() as d:
    # REGRESSION: the manifest used to be saved only after the last course, so
    # stopping a long sync turned every file it had downloaded into "yours".
    path = Path(d) / "state" / "manifest.json"
    se.Manifest(path).record("HIST 101/a.pdf", size=1)
    check("a recorded file is still owned if the run stops there",
          se.Manifest(path).owns("HIST 101/a.pdf"))

    # A cloud-sync client or antivirus can briefly lock the file on Windows.
    m = se.Manifest(path)
    real_replace = se.os.replace

    def locked(*a):
        raise PermissionError("locked")

    se.os.replace = locked
    try:
        m.record("HIST 101/b.pdf", size=1)
        survived = True
    except OSError:
        survived = False
    finally:
        se.os.replace = real_replace
    check("a locked manifest does not abort the sync", survived)
    m.save()
    check("and the entry is kept for the next save",
          se.Manifest(path).owns("HIST 101/b.pdf"))

long_text = "Read the brief. " * 200 + "FINAL REQUIREMENT"
out = se.render_assignments([{"Name": "Essay 1", "CustomInstructions": {"Text": long_text}}])
check("long assignment instructions are not cut off", "FINAL REQUIREMENT" in out)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
