"""JiraClient against a scripted fake gateway. No network."""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_jira import CLOUD_ID, FakeJira  # noqa: E402
from jwi.access.jira_client import ATTEMPTS, JiraClient, JiraError  # noqa: E402
from jwi.core.settings import Credentials  # noqa: E402

EMAIL = "story-writer-bot@serviceaccount.atlassian.com"
TOKEN = "s3cret-writer-token"


class ClientCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeJira()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__)
        self.slept = []
        self.client = JiraClient(
            Credentials("writer", EMAIL, TOKEN, CLOUD_ID), gateway=self.fake.gateway, sleep=self.slept.append
        )
        self.addCleanup(self.client.close)


class Basics(ClientCase):
    def test_get_uses_gateway_path_basic_auth_and_params(self):
        self.fake.on("GET", "3/project/search", (200, {"values": []}))
        self.client.get("/project/search", query="TRASH")
        (req,) = self.fake.requests
        self.assertEqual(req["path"], f"/ex/jira/{CLOUD_ID}/rest/api/3/project/search")
        self.assertEqual(req["query"], {"query": "TRASH"})
        self.assertEqual(req["auth"], "Basic " + base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode())

    def test_api_version_is_chosen_per_call(self):
        self.fake.on("GET", "2/field", (200, []))
        self.fake.on("GET", "3/field", (200, []))
        self.client.get("/field", api=2)
        self.client.get("/field")
        self.assertEqual([r["rest"] for r in self.fake.requests], ["2/field", "3/field"])

    def test_post_and_put_send_json_bodies(self):
        self.fake.on("POST", "2/issue", (201, {"id": "10051", "key": "TRASH-12"}))
        self.fake.on("PUT", "2/issue/TRASH-12", (204, None))
        self.assertEqual(self.client.post("/issue", {"fields": {"summary": "x"}}, api=2)["key"], "TRASH-12")
        self.assertIsNone(self.client.put("/issue/TRASH-12", {"fields": {"summary": "y"}}, api=2))
        self.assertEqual([r["body"] for r in self.fake.requests], [{"fields": {"summary": "x"}}, {"fields": {"summary": "y"}}])

    def test_empty_response_returns_none(self):
        self.fake.on("PUT", "2/issue/TRASH-1", (204, None))
        self.assertIsNone(self.client.put("/issue/TRASH-1", {"fields": {}}, api=2))

    def test_whoami(self):
        self.fake.on("GET", "3/myself", (200, {"displayName": "Story Writer", "accountType": "app"}))
        self.assertEqual(self.client.whoami(), "Story Writer (app)")

    def test_whoami_explains_a_refusal(self):
        self.fake.on("GET", "3/myself", (401, {"message": "Unauthorized; scope does not match"}))
        text = self.client.whoami()
        self.assertIn("401", text)
        self.assertIn("read:jira-user", text)


class Retries(ClientCase):
    def test_get_retries_5xx_then_succeeds(self):
        self.fake.on("GET", "3/field", [(500, None), (502, None), (200, [{"id": "a"}])])
        self.assertEqual(self.client.get("/field"), [{"id": "a"}])
        self.assertEqual(len(self.fake.requests), 3)
        self.assertEqual(self.slept, [1.0, 2.0])  # exponential back-off

    def test_get_gives_up_after_the_attempt_limit(self):
        self.fake.on("GET", "3/field", (503, {"errorMessages": ["down"]}))
        with self.assertRaises(JiraError) as cm:
            self.client.get("/field")
        self.assertEqual(cm.exception.status, 503)
        self.assertEqual(len(self.fake.requests), ATTEMPTS)

    def test_post_is_never_retried_after_a_5xx(self):
        self.fake.on("POST", "2/issue", [(500, {"errorMessages": ["boom"]}), (201, {"key": "TRASH-9"})])
        with self.assertRaises(JiraError) as cm:
            self.client.post("/issue", {"fields": {"summary": "x"}}, api=2)
        self.assertEqual(cm.exception.status, 500)
        self.assertEqual(len(self.fake.requests), 1)  # a retry could have created a duplicate
        self.assertEqual(self.slept, [])

    def test_429_is_retried_for_post_and_honours_retry_after(self):
        self.fake.on("POST", "2/issue", [(429, None, {"Retry-After": "3"}), (201, {"key": "TRASH-9"})])
        self.assertEqual(self.client.post("/issue", {"fields": {}}, api=2)["key"], "TRASH-9")
        self.assertEqual(self.slept, [3.0])

    def test_retry_after_is_capped(self):
        self.fake.on("GET", "3/field", [(429, None, {"Retry-After": "9999"}), (200, [])])
        self.client.get("/field")
        self.assertEqual(self.slept, [60])

    def test_a_bad_retry_after_falls_back_to_backoff(self):
        self.fake.on("GET", "3/field", [(429, None, {"Retry-After": "soon"}), (200, [])])
        self.client.get("/field")
        self.assertEqual(self.slept, [1])

    def test_4xx_other_than_429_is_not_retried(self):
        self.fake.on("GET", "3/field", (400, {"errorMessages": ["bad"]}))
        with self.assertRaises(JiraError):
            self.client.get("/field")
        self.assertEqual(len(self.fake.requests), 1)


class Errors(ClientCase):
    def raised(self, status, body, method="GET", path="/thing"):
        self.fake.on(method, "3" + path, (status, body))
        with self.assertRaises(JiraError) as cm:
            self.client.request(method, path)
        return cm.exception

    def test_jira_style_body(self):
        err = self.raised(400, {"errorMessages": ["Bad."], "errors": {"customfield_10046": "Field cannot be set."}})
        self.assertIn("Bad.", err.detail)
        self.assertIn("customfield_10046: Field cannot be set.", err.detail)

    def test_gateway_style_body(self):
        self.assertIn("Unauthorized; scope does not match", self.raised(401, {"message": "Unauthorized; scope does not match"}).detail)

    def test_non_json_body(self):
        self.assertEqual(self.raised(502, "  plain   text\nfrom a proxy ", method="PUT").detail, "plain text from a proxy")

    def test_an_html_error_page_is_summarised_not_dumped(self):
        """Atlassian answers a switched-off account with an HTML page (seen on TRASH)."""
        page = "\n\n\n<html>\n<head>\n<title> (null)</title>\n<script>var contextPath = '';</script></head></html>"
        err = self.raised(403, page)
        self.assertEqual(err.detail, "an HTML error page instead of JSON")
        self.assertNotIn("<", str(err))
        self.assertEqual(self.raised(403, "<!DOCTYPE html><p>no</p>", method="PUT").detail, "an HTML error page instead of JSON")

    def test_forbidden_calls_are_recorded_with_numbers_normalised(self):
        for path, status in (("/field/customfield_10046/context", 403), ("/screens/12/tabs", 401)):
            self.fake.on("GET", "3" + path, (status, {"errorMessages": ["no"]}))
            with self.assertRaises(JiraError) as cm:
                self.client.get(path)
            self.assertTrue(cm.exception.forbidden)
        self.assertEqual(
            sorted(self.client.denied),
            [("GET", "/field/customfield_{n}/context"), ("GET", "/screens/{n}/tabs")],
        )

    def test_other_errors_are_not_recorded_as_denied(self):
        self.raised(404, {"errorMessages": ["nope"]})
        self.assertEqual(self.client.denied, {})

    def test_the_credentials_never_appear_in_errors_or_repr(self):
        err = self.raised(401, {"message": "Unauthorized"})
        for text in (str(err), repr(self.client), str(self.client.denied)):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(EMAIL, text)


class Paging(ClientCase):
    def test_follows_is_last(self):
        self.fake.on("GET", "3/things", [(200, {"values": [1, 2], "isLast": False}), (200, {"values": [3], "isLast": True})])
        self.assertEqual(list(self.client.paged("/things")), [1, 2, 3])
        self.assertEqual([r["query"]["startAt"] for r in self.fake.requests], ["0", "2"])

    def test_stops_on_total(self):
        self.fake.on("GET", "3/things", [(200, {"values": [1, 2], "total": 3}), (200, {"values": [3], "total": 3})])
        self.assertEqual(list(self.client.paged("/things")), [1, 2, 3])
        self.assertEqual(len(self.fake.requests), 2)

    def test_stops_on_a_short_page_without_total(self):
        self.fake.on("GET", "3/things", (200, {"values": [1, 2], "maxResults": 50}))
        self.assertEqual(list(self.client.paged("/things")), [1, 2])
        self.assertEqual(len(self.fake.requests), 1)

    def test_stops_on_an_empty_page(self):
        self.fake.on("GET", "3/things", (200, {"values": []}))
        self.assertEqual(list(self.client.paged("/things")), [])

    def test_alternate_item_key(self):
        self.fake.on("GET", "3/issue/createmeta", (200, {"fields": [{"fieldId": "summary"}], "isLast": True}))
        self.assertEqual(list(self.client.paged("/issue/createmeta", keys=("fields", "values"))), [{"fieldId": "summary"}])


class Tracing(unittest.TestCase):
    def test_trace_records_calls_but_never_credentials(self):
        fake = FakeJira()
        with fake, tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            client = JiraClient(Credentials("writer", EMAIL, TOKEN, CLOUD_ID), gateway=fake.gateway, trace_path=trace)
            fake.on("POST", "2/issue", (201, {"key": "TRASH-9"}))
            client.post("/issue", {"fields": {"summary": "x"}}, api=2)
            text = trace.read_text(encoding="utf-8")  # flushed per call, readable before close
            client.close()
        (entry,) = [json.loads(line) for line in text.splitlines()]
        self.assertEqual((entry["method"], entry["api"], entry["path"], entry["status"]), ("POST", 2, "/issue", 201))
        self.assertEqual(entry["body"], {"fields": {"summary": "x"}})
        for secret in (TOKEN, EMAIL, CLOUD_ID, "Basic "):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
