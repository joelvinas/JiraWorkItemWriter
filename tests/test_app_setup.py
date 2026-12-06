"""The Setup page and its endpoints, against the stateful fake site."""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import ADMIN_EMAIL, WRITER_EMAIL, the_users_site  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

ADMIN_TOKEN = "s3cret-admin-token"
WRITER_TOKEN = "s3cret-writer-token"
FIELDS = ["Phase", "Document Section Reference", "Relative Complexity Note", "Acceptance Criteria",
          "Technical & Architectural Guardrails", "Unit & Integration Test Specifications"]


def caller(request_record):
    return base64.b64decode(request_record["auth"].split(" ", 1)[1]).decode().split(":", 1)[0]


class SetupApp(unittest.TestCase):
    def setUp(self, **site_kw):
        self.site = the_users_site(**site_kw)
        self.site.__enter__()
        self.addCleanup(self.site.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(
            f"JIRA_EMAIL={WRITER_EMAIL}\nJIRA_API_TOKEN={WRITER_TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        (self.dir / ".env.admin").write_text(
            f"JIRA_EMAIL={ADMIN_EMAIL}\nJIRA_API_TOKEN={ADMIN_TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(trash_config()), encoding="utf-8")
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway=self.site.gateway)
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.client = api_client(app_module.app)

    def plan(self):
        return self.client.post("/api/setup/plan", json={})

    def apply(self, ids):
        return self.client.post("/api/setup/apply", json={"ids": ids})

    def callers(self):
        return {caller(r) for r in self.site.fake.requests}


class Page(SetupApp):
    def test_page_renders_without_secrets_and_without_calling_jira(self):
        page = self.client.get("/setup").get_data(as_text=True)
        self.assertIn("Setup", page)
        self.assertIn('data-admin="true"', page)
        for secret in (ADMIN_TOKEN, WRITER_TOKEN, ADMIN_EMAIL, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, page)
        self.assertEqual(self.site.fake.requests, [])

    def test_page_without_the_admin_file_explains_and_stays_inert(self):
        (self.dir / ".env.admin").unlink()
        page = self.client.get("/setup").get_data(as_text=True)
        self.assertIn('data-admin="false"', page)
        self.assertIn(".env.admin", page)
        self.assertIn("SETUP-service-accounts.md", page)
        self.assertNotIn('id="applyFields"', page)  # no controls without the credential

    def test_an_incomplete_admin_file_is_explained(self):
        (self.dir / ".env.admin").write_text("JIRA_EMAIL=a@b.c\n", encoding="utf-8")
        self.assertIn("JIRA_API_TOKEN", self.client.get("/setup").get_data(as_text=True))

    def test_other_pages_link_to_it(self):
        self.assertIn('href="/setup"', self.client.get("/").get_data(as_text=True))
        self.assertIn('href="/setup"', self.client.get("/fields").get_data(as_text=True))

    def test_the_script_reads_jira_on_load_and_asks_before_applying(self):
        script = (ROOT / "static" / "setup.js").read_text(encoding="utf-8")
        self.assertIn('read();', script)
        self.assertIn("showModal()", script)  # a confirmation dialog stands between a click and a change
        self.assertIn("nothing is deleted or changed", script)


class Plan(SetupApp):
    def test_the_plan_lists_six_fields_and_changes_nothing(self):
        data = self.plan().get_json()
        self.assertTrue(data["ok"])
        self.assertEqual([a["id"] for a in data["plan"]["actions"]], [f"field:{n}" for n in FIELDS])
        self.assertTrue(data["plan"]["is_admin"])
        self.assertEqual(self.site.methods_used(), {"GET"})

    def test_setup_calls_use_only_the_admin_account(self):
        self.plan()
        self.assertEqual(self.callers(), {ADMIN_EMAIL})

    def test_without_the_admin_file_nothing_is_sent(self):
        (self.dir / ".env.admin").unlink()
        r = self.plan()
        self.assertEqual(r.status_code, 400)
        self.assertIn(".env.admin", r.get_json()["error"])
        self.assertEqual(self.site.fake.requests, [])

    def test_an_unreachable_jira_is_a_clean_502(self):
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        r = self.plan()
        self.assertEqual(r.status_code, 502)
        self.assertIn("Could not reach Jira", r.get_json()["error"])

    def test_the_response_never_contains_credentials(self):
        text = self.plan().get_data(as_text=True)
        for secret in (ADMIN_TOKEN, WRITER_TOKEN, ADMIN_EMAIL, WRITER_EMAIL):
            self.assertNotIn(secret, text)


class Apply(SetupApp):
    def test_malformed_requests_are_refused_and_nothing_is_sent(self):
        bad = [
            self.client.post("/api/setup/apply", data="ids=field:Phase", content_type="application/x-www-form-urlencoded"),
            self.client.post("/api/setup/apply", json=["field:Phase"]),
            self.client.post("/api/setup/apply", json={}),
            self.client.post("/api/setup/apply", json={"ids": "field:Phase"}),
            self.client.post("/api/setup/apply", json={"ids": [1, 2]}),
            self.client.post("/api/setup/apply", json={"ids": [""]}),
            self.client.post("/api/setup/apply", json={"ids": ["x"] * 201}),
        ]
        self.assertEqual([r.status_code for r in bad], [400] * 7)
        self.assertEqual(self.site.fake.requests, [])

    def test_applying_fields_creates_them_as_the_admin_and_reports_the_writers_view(self):
        data = self.apply([f"field:{n}" for n in FIELDS]).get_json()
        self.assertTrue(data["ok"])
        self.assertTrue(all(r["ok"] for r in data["results"]))
        self.assertEqual(len(self.site.posts("field")), 6)
        post_callers = {caller(r) for r in self.site.fake.requests if r["method"] == "POST"}
        self.assertEqual(post_callers, {ADMIN_EMAIL})  # every change was made by the admin account
        # The writer cannot use them yet: they are not on the screens.
        self.assertFalse(data["writer_check"]["ok"])
        self.assertTrue(any("not creatable" in p for p in data["writer_check"]["problems"]))
        self.assertEqual(self.site.methods_used(), {"GET", "POST"})

    def test_the_whole_setup_through_the_routes_leaves_a_working_cache(self):
        self.apply([f"field:{n}" for n in FIELDS])
        screens = [a["id"] for a in self.plan().get_json()["plan"]["actions"] if a["kind"] == "screen"]
        self.assertEqual(sorted(screens), ["screen:TRASH:19", "screen:TRASH:21"])
        data = self.apply(screens).get_json()
        self.assertTrue(data["plan"]["complete"])
        self.assertTrue(data["writer_check"]["ok"], data["writer_check"])
        cache = json.loads((self.dir / "field_ids.json").read_text(encoding="utf-8"))  # refreshed by the writer's check
        self.assertEqual(cache["projects"]["TRASH"]["issue_types"]["Epic"]["fields"]["Phase"], self.site.field_id("Phase"))
        self.assertNotEqual(cache["fields"]["Phase"]["id"], "customfield_10043")  # the new field, not the old renamed one

    def test_unoffered_ids_do_nothing(self):
        data = self.apply(["field:Jabberwocky", "screen:TRASH:19"]).get_json()
        self.assertTrue(all(r.get("skipped") for r in data["results"]))
        self.assertEqual(self.site.posts(), [])

    def test_the_writer_is_never_used_for_changes(self):
        self.apply([f"field:{n}" for n in FIELDS])
        for r in self.site.fake.requests:
            if r["method"] != "GET":
                self.assertEqual(caller(r), ADMIN_EMAIL)


class AdminNotInTheGroup(SetupApp):
    def setUp(self):
        super().setUp(admin_enabled=False)

    def test_the_plan_warns_that_the_account_is_not_an_administrator(self):
        plan = self.plan().get_json()["plan"]
        self.assertFalse(plan["is_admin"])
        self.assertTrue(plan["denied"])

    def test_every_change_is_refused_with_a_pointer_and_nothing_is_created(self):
        data = self.apply([f"field:{n}" for n in FIELDS]).get_json()
        self.assertTrue(data["ok"])  # the request worked; the changes did not
        self.assertTrue(all(not r["ok"] for r in data["results"]))
        self.assertIn("administrators group", data["results"][0]["message"])
        self.assertFalse(any(f["name"] == "Phase" for f in self.site.fields))


class AdminSwitchedOff(SetupApp):
    """Between setups the admin account is switched off. The page must say what to do, not dump Atlassian's HTML."""

    def setUp(self):
        super().setUp()
        self.site.disabled_accounts.add(ADMIN_EMAIL)

    def test_the_plan_explains_instead_of_dumping_an_error_page(self):
        r = self.plan()
        self.assertEqual(r.status_code, 502)
        error = r.get_json()["error"]
        self.assertIn("switched off", error)
        self.assertIn("Setup guide", error)
        for junk in ("<html", "<script", "contextPath", "(null)"):
            self.assertNotIn(junk, r.get_data(as_text=True))

    def test_apply_explains_too_and_creates_nothing(self):
        r = self.apply(["field:Phase"])
        self.assertEqual(r.status_code, 502)
        self.assertIn("switched off", r.get_json()["error"])
        self.assertEqual(self.site.posts(), [])

    def test_the_writer_side_keeps_working(self):
        self.assertEqual(self.client.post("/api/fields/check", json={}).status_code, 200)


class OtherPagesNeverUseTheAdminAccount(SetupApp):
    def test_the_field_check_uses_only_the_writer(self):
        self.client.post("/api/fields/check", json={})
        self.assertEqual(self.callers(), {WRITER_EMAIL})

    def test_generate_and_send_paths_never_touch_the_admin_file(self):
        (self.dir / ".env.admin").unlink()  # the upload side works without it
        self.assertEqual(self.client.post("/api/fields/check", json={}).status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
