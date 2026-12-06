"""The setup guide page, the self-check page and its endpoints."""

import json
import re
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
from fake_site import ADMIN_EMAIL, WRITER_EMAIL, complete_site, the_users_site  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from jwi.core import settings as settings_module  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

GUIDE = ROOT / "docs" / "support" / "SETUP-service-accounts.md"
ADMIN_TOKEN, WRITER_TOKEN = "s3cret-admin-token", "s3cret-writer-token"


class Guide(unittest.TestCase):
    def setUp(self):
        self.client = api_client(app_module.app)

    def test_the_guide_page_renders_the_file(self):
        r = self.client.get("/help/setup")
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("Setting up the Jira service accounts", GUIDE.read_text(encoding="utf-8"))  # the source is the one file
        for heading in ("Before you start", "Step 1: Find your site", "Step 6: Verify the credentials", "Troubleshooting"):
            self.assertIn(heading, page)
        self.assertIn("<table>", page)
        self.assertIn("<pre><code>", page)

    def test_the_page_has_a_contents_list_that_links_to_real_sections(self):
        page = self.client.get("/help/setup").get_data(as_text=True)
        links = re.findall(r'<li><a href="#([^"]+)">', page)
        self.assertGreaterEqual(len(links), 8)
        for anchor in links:
            self.assertIn(f'id="{anchor}"', page)

    def test_external_links_open_safely_in_a_new_tab(self):
        page = self.client.get("/help/setup").get_data(as_text=True)
        for tag in re.findall(r'<a href="https?://[^>]+>', page):
            self.assertIn('rel="noopener noreferrer"', tag)
            self.assertIn('target="_blank"', tag)

    def test_the_guide_no_longer_sends_anyone_to_the_retired_bat_files(self):
        text = GUIDE.read_text(encoding="utf-8")
        for retired in ("Test_1.bat", "Test_2.bat", "Test_3.bat", "check_jira_fields"):
            self.assertNotIn(retired, text)

    def test_the_guide_describes_the_pages_that_exist(self):
        text = GUIDE.read_text(encoding="utf-8")
        for page in ("Self-check", "Setup", "Field check", "Epics", "Stories"):
            self.assertIn(page, text)
        self.assertNotIn("Upload", text)  # the page was renamed Stories
        self.assertIn("optional", text.lower())  # the admin account is optional

    def test_it_says_how_to_start_and_stop_the_app(self):
        text = GUIDE.read_text(encoding="utf-8")
        section = text.split("## Starting and stopping the app")[1].split("\n## ")[0]
        for needle in ("start.bat", "Ctrl+C", "close the window", "Get-NetTCPConnection -LocalPort 5000", "PORT",
                       "This page is from an earlier session of the app. Reload it.", "Reload"):
            self.assertIn(needle, section)
        self.assertNotIn("Stop the app", section)  # no such button: Ctrl+C or the window is enough

    def test_the_stale_page_message_in_the_guide_is_the_one_the_app_sends(self):
        self.assertIn(app_module.STALE_PAGE, GUIDE.read_text(encoding="utf-8"))

    def test_the_first_real_run_checklist_is_complete_and_in_order(self):
        text = GUIDE.read_text(encoding="utf-8")
        section = text.split("## Before the first real run")[1].split("\n## ")[0]
        steps = re.findall(r"^(\d)\. \*\*([^*]+)\*\*", section, re.M)
        self.assertEqual([n for n, _ in steps], ["1", "2", "3", "4", "5", "6", "7"])
        titles = [t for _, t in steps]
        self.assertIn("clean local state", titles[0])
        self.assertIn("writer service account", titles[1])
        self.assertIn("allowed to create and edit", titles[2])
        self.assertIn("seven fields", titles[3])
        self.assertIn("only the target project", titles[4])
        self.assertIn("checks", titles[5])
        self.assertIn("Back up", titles[6])
        for needle in ("read:project:jira", "read:jira-work", "write:jira-work", "Access", "/help/team-managed",
                       "Field check", "Self-check", "Setup", "`site`"):
            self.assertIn(needle, section)

    def test_the_reset_step_names_the_real_files_and_does_not_send_anyone_to_forget(self):
        text = GUIDE.read_text(encoding="utf-8")
        section = text.split("## Before the first real run")[1].split("\n## ")[0]
        for name in (settings_module.DATABASE_FILE, "workitems.db-journal", "workitems.db-wal", "workitems.db-shm", "output",
                     settings_module.FIELD_IDS_FILE, "field_ids.report.json", "not in Git and not a synced folder"):
            self.assertIn(name, section)
        self.assertIn("is not a reset", section)  # "forget this mapping" is for an issue deleted in Jira
        self.assertIn("fresh, empty", section)

    def test_the_backup_section_says_when_how_and_where(self):
        text = GUIDE.read_text(encoding="utf-8")
        section = text.split("## Back up `workitems.db` before each real session")[1].split("\n## ")[0]
        for needle in ("only record", "before each real session", "not in Git and not synced", "workitems.db.2026-10-05", "Restore",
                       "unencrypted", "adopting Stories"):
            self.assertIn(needle, section)

    def test_the_file_names_in_the_guide_are_the_ones_the_app_uses(self):
        text = GUIDE.read_text(encoding="utf-8")
        for name in (settings_module.WRITER_FILE, settings_module.ADMIN_FILE, settings_module.CONFIG_FILE, settings_module.DATABASE_FILE):
            self.assertIn(name, text)

    def test_the_new_sections_are_in_the_contents_list_of_the_page(self):
        page = self.client.get("/help/setup").get_data(as_text=True)
        for heading in ("Starting and stopping the app", "Before the first real run", "Back up"):
            self.assertIn(heading, page)

    PLACEHOLDER = "(to be filled in)"

    def test_checklist_step_3_states_the_drop_facts_and_warns_against_copying_them(self):
        text = GUIDE.read_text(encoding="utf-8")
        step3 = re.search(r"^3\. \*\*The writer is allowed.*?(?=^4\. )", text, re.M | re.S).group(0)
        for needle in ("Everyone's an admin", "not listed in the space's People", "cannot be added from the People page",
                       "site-wide access", "Do not copy this to a real space", "Field check", "one test Epic",
                       "Private", "Limited", "Open", "need the writer to be added", "has not been tested"):
            self.assertIn(needle, step3)
        self.assertNotIn(self.PLACEHOLDER, text)  # the facts were given by the project owner; nothing is left to fill in

    def test_the_scope_table_lists_the_attachment_scope_as_optional_and_unused(self):
        text = GUIDE.read_text(encoding="utf-8")
        row = next(l for l in text.splitlines() if l.startswith("| `write:attachment:jira`"))
        for needle in ("Optional", "not used by the app today", "planned feature", "may already cover adding attachments",
                       "scopes-for-oauth-2-3LO-and-forge-apps", "Create attachments", "Use only the scopes the app uses today"):
            self.assertIn(needle, row)
        step2 = re.search(r"^2\. \*\*The writer service account.*?(?=^3\. )", text, re.M | re.S).group(0)
        self.assertIn("`write:attachment:jira` is optional and unused today", step2)

    def test_the_guide_says_which_pages_read_the_admin_credential(self):
        text = GUIDE.read_text(encoding="utf-8")
        row = next(l for l in text.splitlines() if l.startswith("| **Interim-Site-Admin**"))
        self.assertIn("**Setup** page (plan and apply)", row)
        self.assertIn("**Self-check** page's read-only admin check", row)
        self.assertNotIn("page only", row)

    def test_a_leaked_writer_token_is_described_as_reaching_every_space_it_can_edit(self):
        text = GUIDE.read_text(encoding="utf-8")
        self.assertIn("in every space the account can edit, not only the target space", text)

    def test_the_run_is_not_declared_ready_while_a_placeholder_is_left(self):
        plan = (ROOT / "docs" / "implementation-plan.md").read_text(encoding="utf-8")
        status = re.search(r"\*\*Real-site run status: ([^*.]+)\.?\*\*", plan)
        self.assertIsNotNone(status, "the plan has no 'Real-site run status' line")
        value = status.group(1).strip().lower()
        self.assertIn(value, ("not ready", "ready"))
        if value == "ready":
            for name in ("docs/support/SETUP-service-accounts.md", "docs/security-notes.md"):
                text = (ROOT / name).read_text(encoding="utf-8")
                self.assertNotIn(self.PLACEHOLDER, text, f"{name} still has a placeholder, but the real-site run is declared ready")

    def test_the_guide_does_not_contain_a_real_looking_secret(self):
        text = GUIDE.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"ATATT[A-Za-z0-9_\-]{20,}")  # Atlassian API token prefix

    def test_a_missing_guide_is_a_readable_404(self):
        saved = app_module.GUIDE_PATH
        app_module.GUIDE_PATH = ROOT / "docs" / "support" / "nope.md"
        self.addCleanup(setattr, app_module, "GUIDE_PATH", saved)
        r = self.client.get("/help/setup")
        self.assertEqual(r.status_code, 404)
        self.assertIn("SETUP-service-accounts.md", r.get_data(as_text=True))

    def test_every_page_links_to_every_other(self):
        for url in ("/epics", "/", "/fields", "/setup", "/selfcheck", "/help/setup"):
            page = self.client.get(url).get_data(as_text=True)
            for target in ("/epics", "/", "/fields", "/setup", "/selfcheck", "/help/setup"):
                if target != url:
                    self.assertIn(f'href="{target}"', page, f"{url} should link to {target}")


class SelfCheckApp(unittest.TestCase):
    def open(self, site, admin_file=True):
        site.__enter__()
        self.addCleanup(site.__exit__)
        self.site = site
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(
            f"JIRA_EMAIL={WRITER_EMAIL}\nJIRA_API_TOKEN={WRITER_TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        if admin_file:
            (self.dir / ".env.admin").write_text(
                f"JIRA_EMAIL={ADMIN_EMAIL}\nJIRA_API_TOKEN={ADMIN_TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(trash_config()), encoding="utf-8")
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway=site.gateway)
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.client = api_client(app_module.app)

    def run_check(self, which):
        r = self.client.post(f"/api/selfcheck/{which}", json={})
        self.assertEqual(r.status_code, 200)
        return {c["id"]: c for c in r.get_json()["checks"]}

    def assert_no_secrets(self, text):
        for secret in (ADMIN_TOKEN, WRITER_TOKEN, ADMIN_EMAIL, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, text)


class Page(SelfCheckApp):
    def test_page_renders_without_secrets_and_without_calling_jira(self):
        self.open(complete_site())
        page = self.client.get("/selfcheck").get_data(as_text=True)
        self.assertIn("Self-check", page)
        self.assert_no_secrets(page)
        self.assertEqual(self.site.fake.requests, [])  # the page's script makes the checks, the server render does not

    def test_the_admin_button_is_disabled_without_an_admin_file(self):
        self.open(complete_site(), admin_file=False)
        page = self.client.get("/selfcheck").get_data(as_text=True)
        self.assertIn("No .env.admin", page)
        self.assertRegex(page, r'id="runAdmin"[^>]*disabled')

    def test_the_script_runs_installation_and_writer_on_load_but_admin_only_on_a_click(self):
        script = (ROOT / "static" / "selfcheck.js").read_text(encoding="utf-8")
        self.assertIn('run("/api/selfcheck/installation"', script)
        self.assertIn('run("/api/selfcheck/writer"', script)
        self.assertIn("runAll();", script)
        self.assertEqual(script.count("/api/selfcheck/admin"), 1)  # only in the button handler


class Installation(SelfCheckApp):
    def test_installation_check_over_http(self):
        self.open(complete_site())
        r = self.client.post("/api/selfcheck/installation", json={})
        data = r.get_json()
        self.assertEqual(data["status"], "ok", data)
        self.assertEqual(self.site.fake.requests, [])  # offline
        self.assert_no_secrets(r.get_data(as_text=True))


class Writer(SelfCheckApp):
    def test_a_ready_writer_passes(self):
        self.open(complete_site())
        checks = self.run_check("writer")
        self.assertEqual(checks["writer-signin"]["status"], "ok")
        self.assertIn("Story-Writer-Bot (app)", checks["writer-signin"]["message"])
        self.assertEqual(checks["writer-fields"]["status"], "ok")

    def test_a_writer_that_cannot_use_the_fields_fails_and_says_which(self):
        self.open(the_users_site())
        checks = self.run_check("writer")
        self.assertEqual(checks["writer-fields"]["status"], "fail")
        self.assertIn("'Phase' does not exist", checks["writer-fields"]["message"])

    def test_it_only_reads_and_uses_only_the_writer_account(self):
        self.open(complete_site())
        self.run_check("writer")
        self.assertEqual(self.site.methods_used(), {"GET"})
        users = {r["auth"] for r in self.site.fake.requests}
        self.assertEqual(len(users), 1)  # one account throughout

    def test_it_refreshes_the_cache_like_the_field_check(self):
        self.open(complete_site())
        self.run_check("writer")
        self.assertTrue((self.dir / "field_ids.json").is_file())

    def test_without_the_writer_file_it_names_it_and_calls_nothing(self):
        self.open(complete_site())
        (self.dir / ".env.writer").unlink()
        checks = self.run_check("writer")
        self.assertEqual(checks["writer-file"]["status"], "fail")
        self.assertIn(".env.writer", checks["writer-file"]["message"])
        self.assertEqual(self.site.fake.requests, [])

    def test_an_unreachable_jira_fails_cleanly_without_secrets(self):
        self.open(complete_site())
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        r = self.client.post("/api/selfcheck/writer", json={})
        self.assertIn("Could not reach Jira", r.get_json()["checks"][0]["message"])
        self.assert_no_secrets(r.get_data(as_text=True))

    def test_a_refused_sign_in_is_reported(self):
        self.open(complete_site())
        self.site.fake.rules.insert(0, {"method": "GET", "prefix": "3/field", "used": 0,
                                        "responses": [(401, {"message": "Unauthorized; scope does not match"})]})
        message = self.client.post("/api/selfcheck/writer", json={}).get_json()["checks"][0]["message"]
        self.assertIn("401", message)


class Admin(SelfCheckApp):
    def test_skipped_without_an_admin_file(self):
        self.open(complete_site(), admin_file=False)
        checks = self.run_check("admin")
        self.assertEqual(checks["admin-signin"]["status"], "skipped")
        self.assertEqual(self.site.fake.requests, [])

    def test_an_administrator_with_everything_in_place(self):
        self.open(complete_site())
        checks = self.run_check("admin")
        self.assertEqual(checks["admin-signin"]["status"], "ok")
        self.assertIn("Interim Site Admin (app)", checks["admin-signin"]["message"])
        self.assertEqual(checks["admin-group"]["status"], "ok")
        self.assertEqual(checks["admin-todo"]["status"], "ok")

    def test_not_in_the_administrators_group_warns_and_does_not_fail(self):
        self.open(complete_site(admin_enabled=False))
        checks = self.run_check("admin")
        self.assertEqual(checks["admin-group"]["status"], "warn")
        self.assertIn("only while Setup runs", checks["admin-group"]["message"])

    def test_pending_setup_is_pointed_at(self):
        self.open(the_users_site())
        checks = self.run_check("admin")
        self.assertEqual(checks["admin-todo"]["status"], "warn")
        self.assertIn("6 items", checks["admin-todo"]["message"])

    def test_it_never_changes_anything(self):
        self.open(the_users_site())
        self.run_check("admin")
        self.assertEqual(self.site.methods_used(), {"GET"})

    def test_an_incomplete_admin_file_is_a_failed_check_not_a_crash(self):
        self.open(complete_site())
        (self.dir / ".env.admin").write_text("JIRA_EMAIL=a@b.c\n", encoding="utf-8")
        checks = self.run_check("admin")
        self.assertEqual(checks["admin-file"]["status"], "fail")
        self.assertIn("JIRA_API_TOKEN", checks["admin-file"]["message"])

    def test_no_secrets_in_the_response(self):
        self.open(the_users_site())
        r = self.client.post("/api/selfcheck/admin", json={})
        self.assert_no_secrets(r.get_data(as_text=True))

    def test_a_switched_off_admin_account_is_a_warning_with_a_clean_message(self):
        """Seen live: Atlassian answers a disabled account with an HTML page. That must not leak into the message."""
        self.open(complete_site())
        self.site.disabled_accounts.add(ADMIN_EMAIL)
        r = self.client.post("/api/selfcheck/admin", json={})
        (check,) = r.get_json()["checks"]
        self.assertEqual((check["id"], check["status"]), ("admin-signin", "warn"))
        self.assertIn("403", check["message"])
        self.assertIn("switched off", check["message"])
        for junk in ("<html", "<script", "contextPath", "(null)"):
            self.assertNotIn(junk, r.get_data(as_text=True))


class WriterRefused(SelfCheckApp):
    def test_a_switched_off_writer_account_is_a_failure_with_a_clean_message(self):
        self.open(complete_site())
        self.site.disabled_accounts.add(WRITER_EMAIL)
        r = self.client.post("/api/selfcheck/writer", json={})
        (check,) = r.get_json()["checks"]
        self.assertEqual((check["id"], check["status"]), ("writer-signin", "fail"))
        self.assertIn("disabled", check["message"])
        self.assertNotIn("<html", r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
