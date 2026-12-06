"""Who may talk to the app: the Host, Origin and token checks, the response headers, debug mode, the port and the pins.

The app holds Jira credentials, so it is only for the browser tab it serves itself, on this machine (see app.protect).
No test here reaches Jira: any attempt to is counted, and refused requests must make none.
"""

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path
from unittest import mock

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from fake_site import complete_site  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from test_app_epics import THREE, EpicsApp  # noqa: E402

STALE = "This page is from an earlier session of the app. Reload it."
# The only routes that are not under /api: pages and static files. Each is a GET that changes nothing.
EXPLICIT_GETS = {"/", "/epics", "/fields", "/selfcheck", "/setup", "/help/setup", "/help/team-managed", "/static/<path:filename>"}
PAGES = ("/", "/epics", "/fields", "/selfcheck", "/setup", "/help/setup", "/help/team-managed")
PAGES_THAT_CALL_THE_API = ("/", "/epics", "/fields", "/selfcheck", "/setup")
EVIL_HOSTS = ("evil.example", "evil.example:5000", "127.0.0.1.evil.example", "localhost.evil.example:5000", "localhost:9999", "127.0.0.1:81", "10.0.0.5:5000")
GOOD_HOSTS = ("127.0.0.1", "localhost", "127.0.0.1:5000", "localhost:5000")


def api_rules():
    return sorted((r for r in app_module.app.url_map.iter_rules() if r.rule.startswith("/api/")), key=lambda r: r.rule)


class Guarded(unittest.TestCase):
    """An empty folder for settings, and no way to reach Jira: every attempt is counted."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.attempts = []

        def refuse(session, method, url, **kw):
            self.attempts.append((method, url))
            raise requests.ConnectionError("no network in this test")

        patcher = mock.patch.object(requests.Session, "request", refuse)
        patcher.start()
        self.addCleanup(patcher.stop)
        put = mock.patch.object(requests, "put", lambda *a, **k: self.attempts.append(("PUT", a)) or (_ for _ in ()).throw(requests.ConnectionError("no network")))
        put.start()
        self.addCleanup(put.stop)
        self.token = app_module.app.config["API_TOKEN"]
        self.client = api_client(app_module.app, token=False)  # no token unless a test adds it

    def get(self, path, **kw):
        response = self.client.get(path, **kw)
        response.get_data()
        response.close()  # a static file is served from an open file
        return response

    def call(self, rule, token=None, body=None, **kw):
        headers = dict(kw.pop("headers", {}))
        if token is not None:
            headers["X-JWI-Token"] = token
        return self.client.post(rule, json=body if body is not None else {}, headers=headers, **kw)

    def nothing_happened(self):
        self.assertEqual(self.attempts, [], "a refused request reached Jira")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [], "a refused request wrote something to disk")


class EveryRouteIsAccountedFor(Guarded):
    def test_every_route_is_under_api_or_an_explicitly_listed_get(self):
        for rule in app_module.app.url_map.iter_rules():
            methods = rule.methods - {"HEAD", "OPTIONS"}
            if rule.rule.startswith("/api/"):
                self.assertIn("POST", methods, rule.rule)
            else:
                self.assertIn(rule.rule, EXPLICIT_GETS, f"{rule.rule} is a new route outside /api: guard it or list it here as a GET that changes nothing")
                self.assertEqual(methods, {"GET"}, f"{rule.rule} accepts more than GET")

    def test_there_are_26_api_routes_and_every_page_is_listed(self):
        self.assertEqual(len(api_rules()), 26)
        self.assertEqual({r.rule for r in app_module.app.url_map.iter_rules() if not r.rule.startswith("/api/")}, EXPLICIT_GETS)

    def test_the_plan_prints_the_route_table(self):
        plan = (ROOT / "docs" / "implementation-plan.md").read_text(encoding="utf-8")
        for rule in app_module.app.url_map.iter_rules():
            self.assertIn(f"`{rule.rule}`", plan, f"{rule.rule} is missing from the route table in the plan")


class TheToken(Guarded):
    def test_every_api_route_refuses_a_missing_wrong_or_empty_token(self):
        for rule in api_rules():
            for label, token in (("missing", None), ("wrong", "not-the-token"), ("empty", ""), ("almost", self.token + "x"), ("truncated", self.token[:-1])):
                r = self.call(rule.rule, token)
                self.assertEqual(r.status_code, 403, f"{rule.rule} ({label})")
                self.assertEqual(r.get_json(), {"ok": False, "error": STALE}, f"{rule.rule} ({label})")
        self.nothing_happened()

    def test_every_api_route_refuses_other_methods_without_the_token_too(self):
        for rule in api_rules():
            self.assertEqual(self.client.get(rule.rule).status_code, 403, rule.rule)
            self.assertEqual(self.client.open(rule.rule, method="OPTIONS").status_code, 403, rule.rule)  # a cross-site preflight gets nothing
            self.assertEqual(self.client.put(rule.rule, json={}).status_code, 403, rule.rule)
        self.nothing_happened()

    def test_the_right_token_gets_past_the_guard_on_every_api_route(self):
        for rule in api_rules():
            r = self.call(rule.rule, self.token)
            self.assertNotEqual(r.status_code, 403, rule.rule)
            self.assertNotEqual(r.status_code, 500, rule.rule)

    def test_the_token_is_long_random_and_url_safe(self):
        self.assertGreaterEqual(len(self.token), 32)
        self.assertRegex(self.token, r"^[A-Za-z0-9_\-]+$")

    def test_a_refused_write_makes_no_jira_call_and_writes_nothing(self):
        bodies = {
            "/api/send": {"issue_key": "TRASH-1", "payload": {"fields": {"summary": "x"}}},
            "/api/forget": {"canonical": "epic:1", "confirm": True},
            "/api/epics/export": {"yaml_text": THREE, "project": "TRASH", "write": True},
            "/api/setup/apply": {"ids": ["field:Phase"]},
            "/api/epics/create": {"yaml_text": THREE, "project": "TRASH", "epic": "epic:1"},
            "/api/stories/create-all": {"files": [{"name": "a.md", "text": "x"}], "project": "TRASH"},
            "/api/stories/links": {"files": [{"name": "a.md", "text": "x"}], "project": "TRASH", "retry_failed": True},
        }
        for path, body in bodies.items():
            self.assertEqual(self.call(path, None, body).status_code, 403, path)
            self.assertEqual(self.call(path, "stale", body).status_code, 403, path)
        self.nothing_happened()


class StalePages(Guarded):
    def test_the_refusal_says_to_reload(self):
        r = self.call("/api/epics/list", "last-weeks-token")
        self.assertEqual((r.status_code, r.get_json()["error"]), (403, "This page is from an earlier session of the app. Reload it."))

    def test_the_script_shows_that_message_on_the_page(self):
        script = (ROOT / "static" / "api.js").read_text(encoding="utf-8")
        self.assertIn(STALE, script)
        self.assertIn("403", script)
        self.assertIn("sessionBanner", script)
        self.assertIn("X-JWI-Token", script)
        self.assertIn("Reload", script)
        self.assertIn("#sessionBanner", (ROOT / "static" / "app.css").read_text(encoding="utf-8"))
        self.assertEqual(app_module.STALE_PAGE, STALE)

    def test_the_script_only_adds_the_token_to_this_apps_own_api_calls(self):
        script = (ROOT / "static" / "api.js").read_text(encoding="utf-8")
        self.assertIn("target.origin !== location.origin", script)
        self.assertIn('startsWith("/api/")', script)


class TheHost(Guarded):
    def test_every_page_and_every_api_route_refuses_a_foreign_host(self):
        for host in EVIL_HOSTS:
            for page in PAGES + ("/static/app.css",):
                self.assertEqual(self.get(page, base_url=f"http://{host}").status_code, 403, f"{page} on {host}")
            for rule in api_rules():
                self.assertEqual(self.call(rule.rule, self.token, base_url=f"http://{host}").status_code, 403, f"{rule.rule} on {host}")
        self.nothing_happened()

    def test_a_foreign_host_never_sees_a_page_with_the_token(self):
        r = self.client.get("/epics", base_url="http://evil.example:5000")
        self.assertNotIn(self.token, r.get_data(as_text=True))

    def test_the_local_names_are_accepted_with_and_without_the_port(self):
        for host in GOOD_HOSTS:
            for page in PAGES:
                self.assertEqual(self.client.get(page, base_url=f"http://{host}").status_code, 200, f"{page} on {host}")
            self.assertNotEqual(self.call("/api/epics/list", self.token, base_url=f"http://{host}").status_code, 403, host)

    def test_the_host_check_uses_the_real_port(self):
        (self.dir / ".env.writer").write_text("PORT=5077\n", encoding="utf-8")
        for good in ("localhost:5077", "127.0.0.1:5077", "localhost"):
            self.assertEqual(self.client.get("/fields", base_url=f"http://{good}").status_code, 200, good)
        self.assertEqual(self.client.get("/fields", base_url="http://localhost:5000").status_code, 403)

    def test_host_names_are_not_case_sensitive(self):
        self.assertEqual(self.client.get("/fields", base_url="http://LocalHost:5000").status_code, 200)


class TheOrigin(Guarded):
    def test_a_foreign_or_null_origin_is_refused_on_every_api_route(self):
        for origin in ("http://evil.example", "null", "http://localhost:6000", "https://localhost:5000", "http://127.0.0.1.evil.example:5000", ""):
            for rule in api_rules():
                r = self.call(rule.rule, self.token, headers={"Origin": origin})
                self.assertEqual(r.status_code, 403, f"{rule.rule} with Origin {origin!r}")
        self.nothing_happened()

    def test_this_apps_own_origin_or_none_is_accepted(self):
        for origin in (None, "http://localhost:5000", "http://127.0.0.1:5000", "HTTP://LOCALHOST:5000"):
            headers = {} if origin is None else {"Origin": origin}
            self.assertNotEqual(self.call("/api/epics/list", self.token, headers=headers).status_code, 403, origin)

    def test_sec_fetch_site_must_be_same_origin_or_none(self):
        for value in ("cross-site", "same-site", "weird"):
            self.assertEqual(self.call("/api/epics/list", self.token, headers={"Sec-Fetch-Site": value}).status_code, 403, value)
        for value in ("same-origin", "none"):
            self.assertNotEqual(self.call("/api/epics/list", self.token, headers={"Sec-Fetch-Site": value}).status_code, 403, value)

    def test_origin_is_not_checked_on_a_plain_get_of_a_page(self):
        self.assertEqual(self.client.get("/epics", headers={"Origin": "http://evil.example"}).status_code, 200)


class ResponsesAreSafe(Guarded):
    def check(self, response, what):
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff", what)
        self.assertEqual(response.headers.get("X-Frame-Options"), "DENY", what)
        self.assertIn("frame-ancestors 'none'", response.headers.get("Content-Security-Policy", ""), what)

    def test_every_kind_of_response_has_the_headers(self):
        for page in PAGES + ("/static/app.css", "/static/api.js"):
            self.check(self.get(page), page)
        self.check(self.call("/api/epics/list", self.token), "an API answer")
        self.check(self.call("/api/epics/list", "wrong"), "a refused API answer")
        self.check(self.client.get("/fields", base_url="http://evil.example"), "a refused page")
        self.check(self.client.get("/no-such-page"), "a 404")

    def test_every_html_page_is_served_with_no_cache_so_a_cached_page_never_carries_a_stale_token(self):
        pages = list(PAGES)
        saved = app_module.TEAM_GUIDE_PATH
        app_module.TEAM_GUIDE_PATH = ROOT / "docs" / "support" / "nope.md"  # the page that is a 404 is HTML too
        self.addCleanup(setattr, app_module, "TEAM_GUIDE_PATH", saved)
        for page in pages:
            r = self.client.get(page)
            self.assertEqual(r.mimetype, "text/html", page)
            cache = r.headers.get("Cache-Control", "")
            self.assertTrue("no-cache" in cache or "no-store" in cache, f"{page}: Cache-Control is {cache!r}")
        self.assertEqual(self.client.get("/help/team-managed").status_code, 404)

    def test_static_files_are_not_cached_either(self):
        for path in ("/static/app.css", "/static/api.js", "/static/epics.js"):
            self.assertIn("no-cache", self.get(path).headers.get("Cache-Control", ""), path)

    def test_a_stricter_policy_is_not_required(self):
        # frame-ancestors is the whole policy for now; see the plan for what a stricter one would need.
        self.assertEqual(self.client.get("/fields").headers["Content-Security-Policy"], "frame-ancestors 'none'")


class DeliveryOfTheToken(Guarded):
    def test_every_page_that_calls_the_api_has_the_token_in_its_html_and_loads_the_wrapper_first(self):
        for page in PAGES_THAT_CALL_THE_API:
            html = self.client.get(page).get_data(as_text=True)
            self.assertIn(f'<meta name="api-token" content="{self.token}">', html, page)
            scripts = re.findall(r'<script src="([^"]+)"', html)
            self.assertEqual(scripts[0], "/static/api.js", page)
            self.assertGreaterEqual(len(scripts), 2, page)

    def test_the_token_is_never_in_a_static_file_or_in_the_repo_sources(self):
        for path in (ROOT / "static").iterdir():
            self.assertNotIn(self.token, path.read_text(encoding="utf-8"), path.name)
        for response in (self.get("/static/api.js"), self.get("/static/epics.js")):
            self.assertNotIn(self.token, response.get_data(as_text=True))
        sources = [ROOT / "app.py"] + sorted((ROOT / "jwi").rglob("*.py"))
        self.assertEqual(len([s for s in sources if s.name != "__init__.py"]), 17, "app.py plus the 16 modules: the scan has shrunk")
        for source in sources:
            self.assertNotIn(self.token, source.read_text(encoding="utf-8"), source.relative_to(ROOT).as_posix())

    def test_the_token_is_never_in_a_route_response(self):
        for rule in api_rules():
            for r in (self.call(rule.rule, self.token), self.call(rule.rule, "wrong")):
                self.assertNotIn(self.token, r.get_data(as_text=True), rule.rule)
                self.assertNotIn(self.token, json.dumps(dict(r.headers)), rule.rule)

    def test_the_help_pages_hold_no_token_because_they_call_nothing(self):
        for page in ("/help/setup", "/help/team-managed"):
            self.assertNotIn(self.token, self.client.get(page).get_data(as_text=True))

    def test_no_script_builds_its_own_authorisation_or_posts_outside_the_wrapper(self):
        for path in (ROOT / "static").glob("*.js"):
            text = path.read_text(encoding="utf-8")
            if path.name == "api.js":
                continue
            self.assertNotIn("X-JWI-Token", text, path.name)
            self.assertNotIn("XMLHttpRequest", text, path.name)
            for url in re.findall(r"fetch\(\s*[\"']([^\"']+)", text):
                self.assertTrue(url.startswith("/api/"), f"{path.name} fetches {url}")


class DebugMode(Guarded):
    def test_debug_is_off(self):
        self.assertFalse(app_module.app.debug)

    def test_the_environment_cannot_turn_it_on(self):
        env = dict(os.environ, FLASK_DEBUG="1", FLASK_ENV="development")
        out = subprocess.run([sys.executable, "-c", "import app; print(app.app.debug)"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "False", out.stderr)

    def test_the_server_start_has_debug_and_the_reloader_off(self):
        tree = ast.parse((ROOT / "app.py").read_text(encoding="utf-8"))
        runs = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "run"
                and isinstance(n.func.value, ast.Name) and n.func.value.id == "app"]
        self.assertEqual(len(runs), 1)
        kwargs = {k.arg: k.value for k in runs[0].keywords}
        self.assertIsInstance(kwargs["debug"], ast.Constant)
        self.assertIs(kwargs["debug"].value, False, "app.run(debug=...) must be False")
        self.assertIs(kwargs["use_reloader"].value, False)
        self.assertIsInstance(kwargs["host"], ast.Name)
        self.assertEqual(kwargs["host"].id, "HOST")
        self.assertEqual(app_module.HOST, "127.0.0.1")
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"debug\s*=\s*True")
        self.assertNotRegex(source, r"use_reloader\s*=\s*True")

    def test_a_debug_server_would_refuse_everything(self):
        app_module.app.debug = True
        try:
            for page in PAGES:
                r = self.client.get(page)
                self.assertEqual(r.status_code, 500, page)
                self.assertIn("Debug mode is on", r.get_json()["error"])
            self.assertEqual(self.call("/api/epics/list", self.token).status_code, 500)
        finally:
            app_module.app.debug = False
        self.assertEqual(self.client.get("/fields").status_code, 200)


class ThePortAndThePins(unittest.TestCase):
    def test_start_bat_follows_the_port_the_server_uses(self):
        bat = (ROOT / "start.bat").read_text(encoding="ascii")
        self.assertIn("%PORT%", bat)
        self.assertIn("settings.Settings(", bat)  # asks the app's own parser, the same one the Host check uses
        self.assertNotRegex(bat, r"127\.0\.0\.1:5000")
        self.assertNotRegex(bat, r"localhost:5000")

    def test_the_port_comes_from_env_writer_or_defaults_to_5000(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(Settings(tmp).port(), 5000)
            (Path(tmp) / ".env.writer").write_text("PORT=5123\n", encoding="utf-8")
            self.assertEqual(Settings(tmp).port(), 5123)

    def test_the_server_listens_on_localhost_only(self):
        self.assertEqual(app_module.HOST, "127.0.0.1")
        for name in ("start.bat", "install.bat"):
            self.assertNotIn("0.0.0.0", (ROOT / name).read_text(encoding="ascii"))
        self.assertNotIn("0.0.0.0", (ROOT / "app.py").read_text(encoding="utf-8"))

    def test_requirements_are_exact_pins_and_record_the_python_version(self):
        lines = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        self.assertRegex(lines[0], r"^# Python \d+\.\d+\.\d+")
        pins = [l for l in lines if l.strip() and not l.startswith("#")]
        self.assertGreaterEqual(len(pins), 5)
        for line in pins:
            self.assertRegex(line, r"^[A-Za-z0-9_.\-]+==\d+(\.\d+)*$", line)
        names = {l.split("==")[0].lower() for l in pins}
        self.assertTrue({"flask", "pyyaml", "requests", "python-dotenv", "markdown"} <= names)

    def test_the_pins_are_what_the_tests_run_against(self):
        for line in (l for l in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")):
            name, version = line.split("==")
            self.assertEqual(metadata.version(name), version, name)

    def test_the_plan_says_to_rerun_the_audit_when_versions_change(self):
        plan = (ROOT / "docs" / "implementation-plan.md").read_text(encoding="utf-8")
        self.assertIn("re-run", plan.lower())
        self.assertIn("pip-audit", plan)


class ExportWritesOnlyWhenAskedAndOnlyWithTheToken(EpicsApp):
    """POST /api/epics/export previews by default and writes under output/ only for write: true, like any write route."""

    def setUp(self):
        self.open(complete_site())
        self.untokened = api_client(app_module.app, token=False)
        self.post("/api/epics/create", epic="epic:1")
        self.output = self.dir / "output"

    def export(self, client, **body):
        body.setdefault("yaml_text", THREE)
        body.setdefault("project", "TRASH")
        return client.post("/api/epics/export", json=body)

    def test_the_write_is_refused_without_the_token_and_writes_nothing(self):
        for token in (None, "stale"):
            client = self.untokened
            headers = {} if token is None else {"X-JWI-Token": token}
            r = client.post("/api/epics/export", json={"yaml_text": THREE, "project": "TRASH", "write": True}, headers=headers)
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.get_json()["error"], STALE)
        self.assertFalse(self.output.exists())

    def test_a_preview_with_the_token_writes_nothing(self):
        for body in ({}, {"write": False}, {"write": "true"}, {"write": 1}, {"write": None}):
            r = self.export(self.client, **body)
            self.assertTrue(r.get_json()["ok"])
            self.assertEqual(r.get_json()["written"], [])
        self.assertFalse(self.output.exists())

    def test_the_write_with_the_token_and_exactly_true_writes(self):
        r = self.export(self.client, write=True).get_json()
        self.assertTrue(r["written"])
        self.assertTrue((self.output / "epics.resolved.yaml").is_file())

    def test_the_page_previews_after_each_list_and_writes_only_from_its_save_button(self):
        script = (ROOT / "static" / "epics.js").read_text(encoding="utf-8")
        self.assertEqual(script.count("exportNow(false)"), 1)  # the automatic call, after every refresh
        self.assertEqual(script.count("exportNow(true)"), 1)  # the "Save to the output folder" button
        self.assertIn('$("exportSave").addEventListener("click", () => exportNow(true))', script)
        refresh = script.split("async function refresh()")[1].split('$("epicSelect").addEventListener("change"')[0]
        self.assertIn("exportNow(false)", refresh)
        self.assertIn('save ? { write: true } : {}', script)

    def test_there_are_no_plain_get_download_links(self):
        pages = "".join(self.client.get(p).get_data(as_text=True) for p in PAGES)
        self.assertNotIn("download=", pages)
        for rule in app_module.app.url_map.iter_rules():
            if "export" in rule.rule or "download" in rule.rule:
                self.assertEqual(rule.methods - {"OPTIONS"}, {"POST"}, rule.rule)


if __name__ == "__main__":
    unittest.main()
