"""The field-check page and endpoint, against the TRASH-scripted fake Jira.

The central rule: the answer always comes from Jira, never from a saved file.
"""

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
from fake_jira import CLOUD_ID, FakeJira  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from test_field_discovery import SAVED, field_list, trash, trash_config  # noqa: E402

EMAIL = "story-writer-bot@serviceaccount.atlassian.com"
TOKEN = "s3cret-writer-token"


class FieldsApp(unittest.TestCase):
    """Base: a temp project folder with writer credentials, config.json and a fake Jira. Has no tests itself."""

    def setUp(self):
        self.fake = FakeJira()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(
            f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(trash_config()), encoding="utf-8")
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway=self.fake.gateway)
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.client = api_client(app_module.app)

    def check(self):
        return self.client.post("/api/fields/check", json={})

    def script(self, **kw):
        """(Re)script the fake Jira, discarding earlier rules so a later call can change what Jira says."""
        self.fake.rules.clear()
        trash(self.fake, **kw)

    @property
    def cache(self):
        return self.dir / "field_ids.json"

    @property
    def report(self):
        return self.dir / "field_ids.report.json"


class Page(FieldsApp):
    def test_page_renders_without_credentials_or_a_call_to_jira(self):
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertIn("Field check", page)
        self.assertIn('data-configured="true"', page)
        for secret in (TOKEN, EMAIL, CLOUD_ID):
            self.assertNotIn(secret, page)
        self.assertEqual(self.fake.requests, [])  # the page's script makes the check, the server render does not

    def test_page_describes_a_read_only_live_check_not_a_rebuild(self):
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertIn("Check again", page)
        self.assertIn("Read-only", page)
        self.assertNotIn("Rebuild", page)

    def test_the_page_never_shows_a_saved_report_as_the_status(self):
        self.script()
        self.check()  # leaves field_ids.json and the report on disk
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertNotIn("last check", page.lower())
        self.assertNotIn("All checks passed", page)
        self.assertEqual(self.client.get("/api/fields/report").status_code, 404)  # no saved-report endpoint

    def test_the_page_script_runs_the_check_on_load_and_does_not_read_saved_files(self):
        script = (ROOT / "static" / "fields.js").read_text(encoding="utf-8")
        self.assertIn("/api/fields/check", script)
        self.assertNotIn("/api/fields/report", script)
        self.assertIn("if (configured) {\n    check();", script)

    def test_page_says_which_file_is_missing(self):
        (self.dir / ".env.writer").unlink()
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertIn(".env.writer", page)
        self.assertIn('data-configured="false"', page)

    def test_upload_page_links_to_it(self):
        self.assertIn('href="/fields"', self.client.get("/").get_data(as_text=True))


class TheAnswerComesFromJira(FieldsApp):
    """The scenarios from the browser walkthrough: renaming fields in Jira must change the result."""

    def test_a_passing_check_writes_the_cache_and_matches_the_saved_trash_file(self):
        self.script()
        data = self.check().get_json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["result"]["ok"])
        self.assertTrue(data["cache_written"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)
        self.assertTrue(self.report.is_file())

    def test_renaming_a_field_in_jira_fails_the_next_check_even_though_a_cache_exists(self):
        self.script()
        self.assertTrue(self.check().get_json()["result"]["ok"])
        self.assertTrue(self.cache.is_file())
        # Someone prefixes the field name in Jira ("[OLD] Phase"). Jira now reports a different name.
        renamed = field_list(Phase={"id": "customfield_10043", "name": "[OLD] Phase", "custom": True,
                                    "schema": {"custom": "com.atlassian.jira.plugin.system.customfieldtypes:textfield"}})
        self.script(fields=renamed)
        data = self.check().get_json()
        self.assertFalse(data["result"]["ok"])
        self.assertIn("'Phase' does not exist", data["result"]["problems"][0])

    def test_a_failed_check_removes_the_old_cache_so_nothing_stale_is_trusted(self):
        self.script()
        self.check()
        self.assertTrue(self.cache.exists())
        self.script(fields=field_list(Phase=None))
        data = self.check().get_json()
        self.assertFalse(data["result"]["ok"])
        self.assertFalse(data["cache_written"])
        self.assertEqual(data["cache_projects"], [])
        self.assertFalse(self.cache.exists())

    def test_every_field_renamed_to_its_id_fails_all_of_them(self):
        fields = [{"id": "summary", "name": "Summary", "custom": False}]
        for name, saved in SAVED["fields"].items():
            fields.append({"id": saved["id"], "name": saved["id"], "custom": True, "schema": {"custom": saved["type"]}})
        self.script(fields=fields)
        problems = self.check().get_json()["result"]["problems"]
        self.assertEqual(len(problems), len(SAVED["fields"]))
        self.assertTrue(all("does not exist in Jira" in p for p in problems))

    def test_one_field_restored_is_noticed_without_any_saved_files(self):
        broken = [{"id": "summary", "name": "Summary", "custom": False}]
        for name, saved in SAVED["fields"].items():
            nm = name if name == "Implementation Prompt" else saved["id"]
            broken.append({"id": saved["id"], "name": nm, "custom": True, "schema": {"custom": saved["type"]}})
        self.script(fields=broken)
        result = self.check().get_json()["result"]
        self.assertEqual(list(result["fields"]), ["Implementation Prompt"])
        self.assertEqual(len(result["problems"]), len(SAVED["fields"]) - 1)
        self.assertFalse(self.cache.exists())  # nothing saved was needed, and nothing wrong was saved

    def test_deleting_the_saved_files_changes_nothing_they_come_back(self):
        self.script()
        self.check()
        self.cache.unlink()
        self.report.unlink()
        data = self.check().get_json()
        self.assertTrue(data["result"]["ok"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)
        self.assertTrue(self.report.is_file())

    def test_corrupt_saved_files_are_ignored_and_replaced(self):
        self.cache.write_text("{not json", encoding="utf-8")
        self.report.write_text("{not json", encoding="utf-8")
        self.script()
        self.assertTrue(self.check().get_json()["result"]["ok"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)

    def test_only_reads_from_jira(self):
        self.script()
        self.check()
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})


class Errors(FieldsApp):
    def test_without_credentials_nothing_is_sent(self):
        (self.dir / ".env.writer").unlink()
        r = self.check()
        self.assertEqual(r.status_code, 400)
        self.assertIn(".env.writer", r.get_json()["error"])
        self.assertEqual(self.fake.requests, [])

    def test_without_config_json_it_says_so(self):
        (self.dir / "config.json").unlink()
        r = self.check()
        self.assertEqual(r.status_code, 400)
        self.assertIn("config.json", r.get_json()["error"])

    def test_jira_refusing_the_field_list_is_a_clean_502_without_secrets(self):
        self.fake.on("GET", "3/field", (401, {"message": "Unauthorized; scope does not match"}))
        r = self.check()
        self.assertEqual(r.status_code, 502)
        error = r.get_json()["error"]
        self.assertIn("401", error)
        self.assertIn("scope does not match", error)
        for secret in (TOKEN, EMAIL):
            self.assertNotIn(secret, error)
        self.assertFalse(self.cache.exists())

    def test_an_unreachable_jira_is_a_clean_502(self):
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")  # nothing listens on port 9
        r = self.check()
        self.assertEqual(r.status_code, 502)
        self.assertIn("Could not reach Jira", r.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
