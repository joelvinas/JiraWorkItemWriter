"""The app's send path through the Atlassian gateway. A local fake server stands in for Jira.

Independent of the RTFD-12 samples, so it runs even where the older story tests cannot.
"""

import base64
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from jwi.core.settings import Settings  # noqa: E402

EMAIL = "story-writer-bot@serviceaccount.atlassian.com"
TOKEN = "s3cret-writer-token"
CLOUD = "11111111-2222-3333-4444-555555555555"


class FakeGateway(BaseHTTPRequestHandler):
    seen = []  # (method, path, auth header, body)
    reply = (204, None)

    def do_PUT(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"null")
        FakeGateway.seen.append((self.command, self.path, self.headers.get("Authorization"), body))
        status, payload = FakeGateway.reply
        self.send_response(status)
        if payload is None:
            self.end_headers()
            return
        data = json.dumps(payload).encode()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class SendThroughGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeGateway)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.gateway = f"http://127.0.0.1:{cls.server.server_port}/ex/jira"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeGateway.seen.clear()
        FakeGateway.reply = (204, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(
            f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID={CLOUD}\nPORT=5077\n", encoding="utf-8"
        )
        (self.dir / "config.json").write_text(json.dumps({"site": "https://example.atlassian.net"}), encoding="utf-8")
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway=self.gateway)
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.client = api_client(app_module.app)

    def send(self, payload=None):
        return self.client.post(
            "/api/send", json={"issue_key": "TRASH-12", "payload": payload or {"fields": {"summary": "x"}}}
        )

    def test_send_goes_to_the_gateway_with_basic_auth(self):
        data = self.send().get_json()
        self.assertTrue(data["ok"])
        (method, path, auth, body), = FakeGateway.seen
        self.assertEqual((method, path), ("PUT", f"/ex/jira/{CLOUD}/rest/api/3/issue/TRASH-12"))
        self.assertEqual(auth, "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode())
        self.assertEqual(body, {"fields": {"summary": "x"}})

    def test_browse_link_uses_the_configured_site(self):
        self.assertEqual(self.send().get_json()["browse_url"], "https://example.atlassian.net/browse/TRASH-12")

    def test_no_browse_link_when_config_has_no_site(self):
        (self.dir / "config.json").unlink()
        self.assertIsNone(self.send().get_json()["browse_url"])

    def test_jira_errors_are_passed_through(self):
        FakeGateway.reply = (400, {"errorMessages": [], "errors": {"customfield_10046": "Field cannot be set."}})
        data = self.send().get_json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["status"], 400)
        self.assertIn("customfield_10046", data["detail"]["errors"])

    def test_send_without_credentials_names_the_file_and_sends_nothing(self):
        (self.dir / ".env.writer").unlink()
        r = self.send()
        self.assertEqual(r.status_code, 400)
        self.assertIn(".env.writer", r.get_json()["error"])
        self.assertEqual(FakeGateway.seen, [])

    def test_send_with_an_incomplete_file_names_the_variable_not_the_values(self):
        (self.dir / ".env.writer").write_text(f"JIRA_EMAIL={EMAIL}\nJIRA_API_TOKEN={TOKEN}\n", encoding="utf-8")
        r = self.send()
        self.assertEqual(r.status_code, 400)
        error = r.get_json()["error"]
        self.assertIn("JIRA_CLOUD_ID", error)
        self.assertNotIn(TOKEN, error)

    def test_page_never_contains_credentials(self):
        page = self.client.get("/").get_data(as_text=True)
        for secret in (TOKEN, EMAIL, CLOUD):
            self.assertNotIn(secret, page)
        self.assertNotIn('id="mono"', page)  # the wiki monospace option is gone: descriptions are ADF now

    def test_page_tells_the_operator_which_file_is_missing(self):
        (self.dir / ".env.writer").unlink()
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn(".env.writer", page)
        self.assertIn('data-configured="false"', page)

    def test_port_comes_from_the_writer_file(self):
        self.assertEqual(app_module.settings.port(), 5077)
        (self.dir / ".env.writer").unlink()
        self.assertEqual(app_module.settings.port(), 5000)

    def test_send_needs_json_content_type(self):
        r = self.client.post("/api/send", data="issue_key=TRASH-12", content_type="application/x-www-form-urlencoded")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(FakeGateway.seen, [])

    def test_an_adf_payload_is_sent_as_it_is(self):
        from jwi.core.adf import field_to_adf
        payload = {"fields": {"summary": "x", "description": field_to_adf("Hello\n\nWorld", "text")}}
        self.assertTrue(self.send(payload).get_json()["ok"])
        self.assertEqual(FakeGateway.seen[-1][3], payload)

    def test_send_still_refuses_odd_payloads(self):
        for bad in ({"transition": {"id": "31"}}, {}, [], "x"):
            r = self.client.post("/api/send", json={"issue_key": "TRASH-12", "payload": bad})
            self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(FakeGateway.seen, [])


if __name__ == "__main__":
    unittest.main()
