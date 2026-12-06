"""The self-check's offline checks and its summaries of what Jira said. No network."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jwi.fields import selfcheck  # noqa: E402
from jwi.fields.selfcheck import FAIL, OK, SKIPPED, WARN  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

TOKEN = "s3cret-token-value"
EMAIL = "bot@serviceaccount.atlassian.com"


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID=c1\n", encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(trash_config()), encoding="utf-8")
        self.field_map = self.dir / "field_map.json"
        shutil.copy(ROOT / "field_map.json", self.field_map)
        self.guide = self.dir / "guide.md"
        self.guide.write_text("# Guide\n", encoding="utf-8")

    def run_checks(self):
        checks = selfcheck.installation(Settings(self.dir), self.field_map, self.guide)
        return {c["id"]: c for c in checks}

    def test_a_healthy_installation_passes_every_check(self):
        checks = self.run_checks()
        self.assertEqual({c["status"] for c in checks.values()}, {OK}, checks)
        self.assertEqual(selfcheck.overall(list(checks.values())), OK)
        self.assertIn("project(s): TRASH", checks["config"]["message"])
        self.assertIn("Flask", checks["packages"]["message"])

    def test_no_message_ever_contains_a_credential(self):
        (self.dir / ".env.admin").write_text(f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID=c1\nJIRA_CLIENT_ID=x\n", encoding="utf-8")
        text = json.dumps(self.run_checks())
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(EMAIL, text)

    def test_a_missing_writer_file_fails_and_names_the_file(self):
        (self.dir / ".env.writer").unlink()
        checks = self.run_checks()
        self.assertEqual(checks["writer-file"]["status"], FAIL)
        self.assertIn(".env.writer", checks["writer-file"]["message"])
        self.assertEqual(selfcheck.overall(list(checks.values())), FAIL)

    def test_an_incomplete_writer_file_names_the_variable_not_the_value(self):
        (self.dir / ".env.writer").write_text(f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\n", encoding="utf-8")
        message = self.run_checks()["writer-file"]["message"]
        self.assertIn("JIRA_CLOUD_ID", message)
        self.assertNotIn(TOKEN, message)

    def test_the_admin_file_is_optional(self):
        check = self.run_checks()["admin-file"]
        self.assertEqual(check["status"], OK)
        self.assertIn("Not present", check["message"])

    def test_an_incomplete_admin_file_fails(self):
        (self.dir / ".env.admin").write_text("JIRA_EMAIL=a@b.c\n", encoding="utf-8")
        self.assertEqual(self.run_checks()["admin-file"]["status"], FAIL)

    def test_a_complete_admin_file_passes_and_oauth_lines_warn(self):
        admin = f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID=c1\n"
        (self.dir / ".env.admin").write_text(admin, encoding="utf-8")
        self.assertEqual(self.run_checks()["admin-file"]["status"], OK)
        (self.dir / ".env.admin").write_text(admin + "JIRA_CLIENT_SECRET=x\n", encoding="utf-8")
        check = self.run_checks()["admin-file"]
        self.assertEqual(check["status"], WARN)
        self.assertIn("ignores", check["message"])

    def test_the_example_project_key_must_be_replaced(self):
        shutil.copy(ROOT / "config.example.json", self.dir / "config.json")
        check = self.run_checks()["config"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("YOURPROJECTKEY", check["message"])

    def test_a_broken_config_fails_with_its_problems(self):
        (self.dir / "config.json").write_text('{"fields": {"Phase": {}}, "projects": {}}', encoding="utf-8")
        check = self.run_checks()["config"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("missing 'type'", check["message"])

    def test_a_missing_config_points_at_the_example(self):
        (self.dir / "config.json").unlink()
        self.assertIn("config.example.json", self.run_checks()["config"]["message"])

    def test_field_map_missing_or_broken_fails(self):
        self.field_map.unlink()
        self.assertEqual(self.run_checks()["field-map"]["status"], FAIL)
        self.field_map.write_text("{nope", encoding="utf-8")
        self.assertEqual(self.run_checks()["field-map"]["status"], FAIL)
        self.field_map.write_text("[]", encoding="utf-8")
        self.assertEqual(self.run_checks()["field-map"]["status"], FAIL)

    def test_the_database_is_created_on_first_use_and_described(self):
        self.assertFalse((self.dir / "workitems.db").exists())
        check = self.run_checks()["database"]
        self.assertEqual(check["status"], OK)
        self.assertIn("Schema 1", check["message"])
        self.assertIn("0 issue(s) registered", check["message"])
        self.assertTrue((self.dir / "workitems.db").is_file())

    def test_the_database_check_counts_what_is_in_it(self):
        from jwi.core.store import Store
        store = Store(self.dir / "workitems.db")
        store.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-12", 10051)
        store.record_snapshot(10051, "TRASH-12", "created", {"summary": "x"})
        store.add_pending_ref("epic:1", "epic:7")
        message = self.run_checks()["database"]["message"]
        self.assertIn("1 issue(s) registered", message)
        self.assertIn("1 snapshot(s) kept", message)
        self.assertIn("1 reference(s)", message)

    def test_a_damaged_database_file_fails_with_advice(self):
        (self.dir / "workitems.db").write_bytes(b"this is not a sqlite file at all" * 50)
        check = self.run_checks()["database"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("Could not open", check["message"])
        self.assertIn("move it aside", check["message"])

    def test_a_database_from_a_newer_version_fails_clearly(self):
        import sqlite3
        from jwi.core.store import Store
        Store(self.dir / "workitems.db")
        conn = sqlite3.connect(self.dir / "workitems.db")
        conn.execute("PRAGMA user_version = 99")
        conn.close()
        check = self.run_checks()["database"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("newer version", check["message"])

    def test_a_missing_guide_is_only_a_warning(self):
        self.guide.unlink()
        self.assertEqual(self.run_checks()["guide"]["status"], WARN)

    def test_an_old_python_fails(self):
        old = SimpleNamespace(version_info=SimpleNamespace(major=3, minor=8, micro=1))
        with mock.patch.object(selfcheck, "sys", old):
            check = self.run_checks()["python"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("3.8.1", check["message"])

    def test_a_missing_package_fails_and_says_to_run_install(self):
        real = selfcheck.importlib.util.find_spec
        with mock.patch.object(selfcheck.importlib.util, "find_spec", lambda name: None if name == "markdown" else real(name)):
            check = self.run_checks()["packages"]
        self.assertEqual(check["status"], FAIL)
        self.assertIn("Markdown", check["message"])
        self.assertIn("install.bat", check["message"])


class OverallStatus(unittest.TestCase):
    def test_fail_beats_warn_beats_ok(self):
        ok, warn, fail = ({"status": s} for s in (OK, WARN, FAIL))
        self.assertEqual(selfcheck.overall([ok, ok]), OK)
        self.assertEqual(selfcheck.overall([ok, warn]), WARN)
        self.assertEqual(selfcheck.overall([ok, warn, fail]), FAIL)
        self.assertEqual(selfcheck.overall([{"status": SKIPPED}]), OK)


class WriterResult(unittest.TestCase):
    def test_a_ready_writer(self):
        checks = selfcheck.writer_result("Story-Writer-Bot (app)", {"ok": True, "problems": [], "warnings": []})
        self.assertEqual([c["status"] for c in checks], [OK, OK])
        self.assertIn("Authenticated as: Story-Writer-Bot (app)", checks[0]["message"])

    def test_problems_fail_the_check_and_are_listed(self):
        checks = selfcheck.writer_result("x", {"ok": False, "problems": ["field 'Phase' does not exist", "other"], "warnings": []})
        self.assertEqual(checks[1]["status"], FAIL)
        self.assertIn("field 'Phase' does not exist; other", checks[1]["message"])

    def test_warnings_are_carried_as_notes(self):
        checks = selfcheck.writer_result("x", {"ok": True, "problems": [], "warnings": ["TRASH/Epic: 'Phase' is not on the edit screen"]})
        self.assertEqual(checks[-1]["status"], WARN)


class AdminResult(unittest.TestCase):
    def plan(self, **kw):
        base = {"is_admin": True, "actions": [], "manual": [], "denied": [], "problems": [], "warnings": [], "complete": True}
        base.update(kw)
        return base

    def statuses(self, plan):
        return {c["id"]: c["status"] for c in selfcheck.admin_result("Interim Site Admin (app)", plan)}

    def test_an_administrator_with_nothing_to_add(self):
        self.assertEqual(self.statuses(self.plan()), {"admin-signin": OK, "admin-group": OK, "admin-todo": OK})

    def test_not_an_administrator_is_a_warning_not_a_failure(self):
        got = self.statuses(self.plan(is_admin=False, denied=[{"call": "GET /screens"}]))
        self.assertEqual(got["admin-group"], WARN)
        self.assertNotIn("admin-refused", got)  # the refusals are explained by the group, no need to list them
        self.assertNotIn("admin-todo", got)

    def test_unknown_administrator_status(self):
        self.assertEqual(self.statuses(self.plan(is_admin=None))["admin-group"], WARN)

    def test_pending_items_point_at_the_setup_page(self):
        checks = selfcheck.admin_result("x", self.plan(actions=[{}, {}], complete=False))
        todo = next(c for c in checks if c["id"] == "admin-todo")
        self.assertEqual(todo["status"], WARN)
        self.assertIn("2 items", todo["message"])
        self.assertIn("Setup page", todo["message"])

    def test_one_item_is_singular(self):
        todo = next(c for c in selfcheck.admin_result("x", self.plan(actions=[{}])) if c["id"] == "admin-todo")
        self.assertIn("1 item could", todo["message"])

    def test_manual_items_and_refused_calls_are_listed(self):
        got = self.statuses(self.plan(manual=["field 'X' is ambiguous"], denied=[{"call": "GET /screens"}]))
        self.assertEqual(got["admin-manual"], WARN)
        self.assertEqual(got["admin-refused"], WARN)

    def test_skipped_without_an_admin_file(self):
        (check,) = selfcheck.skipped_admin()
        self.assertEqual(check["status"], SKIPPED)
        self.assertIn(".env.admin", check["message"])


if __name__ == "__main__":
    unittest.main()
