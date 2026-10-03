"""The field-check page and its rebuild endpoint, against the TRASH-scripted fake Jira."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from fake_jira import CLOUD_ID, FakeJira  # noqa: E402
from settings import Settings  # noqa: E402
from test_field_discovery import SAVED, field_list, trash, trash_config  # noqa: E402

EMAIL = "story-writer-bot@serviceaccount.atlassian.com"
TOKEN = "s3cret-writer-token"


class FieldsApp(unittest.TestCase):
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
        self.client = app_module.app.test_client()

    def rebuild(self):
        return self.client.post("/api/fields/rebuild", json={})

    @property
    def cache(self):
        return self.dir / "field_ids.json"


class Page(FieldsApp):
    def test_page_renders_without_credentials(self):
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertIn("Field check", page)
        self.assertIn('data-configured="true"', page)
        for secret in (TOKEN, EMAIL, CLOUD_ID):
            self.assertNotIn(secret, page)

    def test_page_says_which_file_is_missing(self):
        (self.dir / ".env.writer").unlink()
        page = self.client.get("/fields").get_data(as_text=True)
        self.assertIn(".env.writer", page)
        self.assertIn('data-configured="false"', page)

    def test_upload_page_links_to_it(self):
        self.assertIn('href="/fields"', self.client.get("/").get_data(as_text=True))


class Rebuild(FieldsApp):
    def test_rebuild_writes_the_cache_and_matches_the_saved_trash_file(self):
        trash(self.fake)
        data = self.rebuild().get_json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["result"]["ok"])
        self.assertTrue(data["cache_written"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)
        self.assertTrue((self.dir / "field_ids.report.json").is_file())

    def test_rebuild_only_reads_from_jira(self):
        trash(self.fake)
        self.rebuild()
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_a_failed_check_reports_problems_and_keeps_the_old_cache(self):
        trash(self.fake, fields=field_list(Phase=None))
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        data = self.rebuild().get_json()
        self.assertTrue(data["ok"])  # the check ran
        self.assertFalse(data["result"]["ok"])  # but found a problem
        self.assertFalse(data["cache_written"])
        self.assertIn("'Phase' does not exist", data["result"]["problems"][0])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)

    def test_without_credentials_nothing_is_sent(self):
        (self.dir / ".env.writer").unlink()
        r = self.rebuild()
        self.assertEqual(r.status_code, 400)
        self.assertIn(".env.writer", r.get_json()["error"])
        self.assertEqual(self.fake.requests, [])

    def test_without_config_json_it_says_so(self):
        (self.dir / "config.json").unlink()
        r = self.rebuild()
        self.assertEqual(r.status_code, 400)
        self.assertIn("config.json", r.get_json()["error"])

    def test_jira_refusing_the_field_list_is_a_clean_502_without_secrets(self):
        self.fake.on("GET", "3/field", (401, {"message": "Unauthorized; scope does not match"}))
        r = self.rebuild()
        self.assertEqual(r.status_code, 502)
        error = r.get_json()["error"]
        self.assertIn("401", error)
        self.assertIn("scope does not match", error)
        for secret in (TOKEN, EMAIL):
            self.assertNotIn(secret, error)
        self.assertFalse(self.cache.exists())

    def test_an_unreachable_jira_is_a_clean_502(self):
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")  # nothing listens on port 9
        r = self.rebuild()
        self.assertEqual(r.status_code, 502)
        self.assertIn("Could not reach Jira", r.get_json()["error"])


class Report(FieldsApp):
    def test_before_any_check(self):
        data = self.client.get("/api/fields/report").get_json()
        self.assertEqual(data, {"report": None, "cache_exists": False})

    def test_after_a_check_the_last_report_is_available(self):
        trash(self.fake)
        self.rebuild()
        data = self.client.get("/api/fields/report").get_json()
        self.assertTrue(data["report"]["ok"])
        self.assertTrue(data["cache_exists"])
        self.assertIn("TRASH", data["report"]["projects"])

    def test_a_corrupt_report_file_is_ignored(self):
        (self.dir / "field_ids.report.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.client.get("/api/fields/report").get_json()["report"])


if __name__ == "__main__":
    unittest.main()
