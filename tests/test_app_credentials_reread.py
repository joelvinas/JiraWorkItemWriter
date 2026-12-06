"""The README says a change to .env.writer or config.json needs no restart. test_settings.py proves that Settings re-reads
its files; this proves the app does too: every route builds its Jira client (or direct request) from a fresh read, so the
second request carries the credentials that are in the file now, and sees the config that is in the file now.
Nothing here reloads or re-imports anything."""

import base64
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from fake_jira import CLOUD_ID, FakeJira  # noqa: E402
from fake_site import WRITER_EMAIL, complete_site  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402
from test_app_epics import THREE, TOKEN, EpicsApp  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

SECOND_EMAIL = "second-writer@serviceaccount.atlassian.com"
SECOND_TOKEN = "second-writer-token"


def basic(email, token):
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


def write_env(folder, email, token):
    (folder / ".env.writer").write_text(f"JIRA_EMAIL={email}\nJIRA_API_TOKEN={token}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")


class RoutesUsingTheJiraClient(EpicsApp):
    """The Epics (prepare) and Self-check routes build a JiraClient from settings.writer() on each request."""

    def calls_and_their_auth(self, post):
        self.site.fake.requests.clear()
        post()
        auths = {r["auth"] for r in self.site.fake.requests}
        self.assertTrue(self.site.fake.requests, "the route made no call to Jira, so nothing was proved")
        return auths

    def test_the_epics_prepare_route_uses_the_credentials_in_the_file_now(self):
        self.open(complete_site())
        first = self.calls_and_their_auth(lambda: self.post("/api/epics/prepare", epic="epic:1"))
        self.assertEqual(first, {basic(WRITER_EMAIL, TOKEN)})
        write_env(self.dir, SECOND_EMAIL, SECOND_TOKEN)
        second = self.calls_and_their_auth(lambda: self.post("/api/epics/prepare", epic="epic:1"))
        self.assertEqual(second, {basic(SECOND_EMAIL, SECOND_TOKEN)})

    def test_the_selfcheck_route_uses_the_credentials_in_the_file_now(self):
        self.open(complete_site())
        run = lambda: self.client.post("/api/selfcheck/writer", json={})  # noqa: E731
        self.assertEqual(self.calls_and_their_auth(run), {basic(WRITER_EMAIL, TOKEN)})
        write_env(self.dir, SECOND_EMAIL, SECOND_TOKEN)
        self.assertEqual(self.calls_and_their_auth(run), {basic(SECOND_EMAIL, SECOND_TOKEN)})

    def test_a_removed_credentials_file_is_noticed_by_the_next_request(self):
        self.open(complete_site())
        self.assertTrue(self.post("/api/epics/prepare", epic="epic:1").get_json()["ok"])
        (self.dir / ".env.writer").unlink()
        self.site.fake.requests.clear()
        self.assertNotEqual(self.post("/api/epics/prepare", epic="epic:1").status_code, 200)
        self.assertEqual(self.site.fake.requests, [])  # nothing was sent with the old credentials

    def test_a_changed_config_is_seen_by_the_next_request(self):
        self.open(complete_site())
        self.assertEqual(self.post("/api/epics/prepare", epic="epic:1").status_code, 200)
        config = trash_config()
        config["projects"] = {"OTHER": config["projects"]["TRASH"]}
        (self.dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
        refused = self.post("/api/epics/prepare", epic="epic:1")  # TRASH is no longer listed
        self.assertNotEqual(refused.status_code, 200)
        self.assertIn("config.json does not list the project", refused.get_json()["error"])


class TheDirectSendRoute(unittest.TestCase):
    """/api/send makes its own request with settings.writer(); it too reads the file on each request."""

    def test_send_uses_the_credentials_in_the_file_now(self):
        import tempfile
        with FakeJira() as fake, tempfile.TemporaryDirectory() as folder:
            fake.on("PUT", "3/issue/TRASH-12", (204, None))
            base = Path(folder)
            write_env(base, WRITER_EMAIL, TOKEN)
            saved = app_module.settings
            app_module.settings = Settings(base, gateway=fake.gateway)
            try:
                client = api_client(app_module.app)
                send = lambda: client.post("/api/send", json={"issue_key": "TRASH-12", "payload": {"fields": {"summary": "x"}}})  # noqa: E731
                self.assertTrue(send().get_json()["ok"])
                write_env(base, SECOND_EMAIL, SECOND_TOKEN)
                self.assertTrue(send().get_json()["ok"])
            finally:
                app_module.settings = saved
            self.assertEqual([r["auth"] for r in fake.seen("PUT")],
                             [basic(WRITER_EMAIL, TOKEN), basic(SECOND_EMAIL, SECOND_TOKEN)])


class NothingIsCapturedAtImport(unittest.TestCase):
    """The only module-level state the app keeps is the Settings object (paths only), the per-run token and Flask's own
    configuration. No credentials and no config are held at module level."""

    def test_settings_holds_paths_and_no_credentials(self):
        self.assertEqual(set(vars(Settings(ROOT))), {"base_dir", "gateway"})

    def test_no_module_level_value_in_the_app_is_a_client_or_credentials(self):
        from jwi.access.jira_client import JiraClient
        from jwi.core.settings import Credentials
        for name, value in vars(app_module).items():
            self.assertNotIsInstance(value, (JiraClient, Credentials), name)


if __name__ == "__main__":
    unittest.main()
