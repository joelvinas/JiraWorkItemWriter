"""Exercises the Flask endpoints. A tiny local server stands in for Jira."""

import base64
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

STORY_TEXT = (ROOT / "samples" / "RTFD-12_YAML.md").read_text(encoding="utf-8")


class FakeJira(BaseHTTPRequestHandler):
    seen = []  # (method, path, auth header, parsed body)
    reply = (204, None)

    def do_PUT(self):
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"null")
        FakeJira.seen.append((self.command, self.path, self.headers.get("Authorization"), body))
        status, payload = FakeJira.reply
        self.send_response(status)
        if payload is not None:
            data = json.dumps(payload).encode()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.end_headers()

    def log_message(self, *args):
        pass


class AppEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeJira)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        os.environ["JIRA_BASE_URL"] = f"http://127.0.0.1:{cls.server.server_port}/"
        os.environ["JIRA_USER"] = "joel@example.com"
        os.environ["JIRA_API_TOKEN"] = "s3cret-token"
        import app as app_module

        cls.client = app_module.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeJira.seen.clear()
        FakeJira.reply = (204, None)

    def generate(self, **overrides):
        body = {"yaml_text": STORY_TEXT, "issue_key": "RTFD-12", "include_links": True}
        body.update(overrides)
        return self.client.post("/api/generate", json=body)

    def test_index_renders_without_leaking_credentials(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("Story to Jira", page)
        self.assertNotIn("s3cret-token", page)
        self.assertNotIn("joel@example.com", page)
        self.assertIn("&#123;&#123;", page)  # the literal braces survived Jinja

    def test_generate(self):
        data = self.generate().get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["endpoint"], "/rest/api/2/issue/RTFD-12")
        self.assertEqual(data["placeholder"], "ICE-TBD-4")
        self.assertEqual(
            set(data["payload"]["fields"]),
            {"summary", "description", "customfield_10074", "customfield_10075", "customfield_10140", "customfield_10141"},
        )

    def test_generate_errors_are_readable(self):
        self.assertEqual(self.generate(issue_key="nope").status_code, 400)
        self.assertIn("issue key", self.generate(issue_key="nope").get_json()["error"])
        self.assertEqual(self.generate(yaml_text="").status_code, 400)
        self.assertIn("line", self.generate(yaml_text="a: [x\n").get_json()["error"])

    def test_send_makes_the_expected_request(self):
        payload = self.generate().get_json()["payload"]
        data = self.client.post("/api/send", json={"issue_key": "RTFD-12", "payload": payload}).get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["status"], 204)
        (method, path, auth, body), = FakeJira.seen
        self.assertEqual(method, "PUT")
        self.assertEqual(path, "/rest/api/2/issue/RTFD-12")
        self.assertEqual(auth, "Basic " + base64.b64encode(b"joel@example.com:s3cret-token").decode())
        self.assertEqual(body, payload)

    def test_jira_errors_are_passed_through(self):
        FakeJira.reply = (400, {"errorMessages": [], "errors": {"customfield_10074": "Field cannot be set."}})
        payload = self.generate().get_json()["payload"]
        data = self.client.post("/api/send", json={"issue_key": "RTFD-12", "payload": payload}).get_json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["status"], 400)
        self.assertIn("customfield_10074", data["detail"]["errors"])

    def test_send_refuses_odd_payloads(self):
        for bad in ({"transition": {"id": "31"}}, {}, [], "x"):
            r = self.client.post("/api/send", json={"issue_key": "RTFD-12", "payload": bad})
            self.assertEqual(r.status_code, 400, bad)
        r = self.client.post("/api/send", json={"issue_key": "../etc", "payload": {"fields": {"summary": "x"}}})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(FakeJira.seen, [])

    def test_send_needs_json_content_type(self):
        r = self.client.post("/api/send", data="issue_key=RTFD-12", content_type="application/x-www-form-urlencoded")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(FakeJira.seen, [])

    def test_send_reports_missing_env(self):
        saved = os.environ.pop("JIRA_API_TOKEN")
        try:
            r = self.client.post("/api/send", json={"issue_key": "RTFD-12", "payload": {"fields": {"summary": "x"}}})
            self.assertEqual(r.status_code, 400)
            self.assertIn("JIRA_API_TOKEN", r.get_json()["error"])
        finally:
            os.environ["JIRA_API_TOKEN"] = saved


if __name__ == "__main__":
    unittest.main()
