"""Live checks against the real (disposable) Jira, as the writer service account.

Skipped unless RUN_LIVE=1. The write test also needs RUN_LIVE_WRITE=1, because it
creates issues in the first project listed in config.json and cannot delete them.

    set RUN_LIVE=1&& set RUN_LIVE_WRITE=1&& python -m unittest tests.test_live -v

Credentials come from .env.writer exactly as the app reads them. Nothing here
prints a credential. Results are printed to stderr so they show in the run output.
"""

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jira_client import JiraClient, JiraError  # noqa: E402
from settings import Settings  # noqa: E402

LIVE = os.environ.get("RUN_LIVE") == "1"
WRITE = LIVE and os.environ.get("RUN_LIVE_WRITE") == "1"
AUTO_FIELDS = {"summary", "issuetype", "project", "reporter"}


def say(*parts):
    print("  live:", *parts, file=sys.stderr)


@unittest.skipUnless(LIVE, "set RUN_LIVE=1 to run against Jira")
class LiveReadOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        settings = Settings(ROOT)
        cls.config = settings.config()
        cls.project = next(iter(cls.config["projects"]))
        cls.client = JiraClient(settings.writer(), gateway=settings.gateway)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_identity(self):
        say("authenticated as", self.client.whoami())

    def test_fields_list_on_v2_and_v3(self):
        for api in (2, 3):
            fields = self.client.get("/field", api=api)
            names = {f["name"] for f in fields if f.get("custom")}
            wanted = set(self.config["fields"])
            say(f"GET /rest/api/{api}/field -> {len(fields)} fields; configured fields found: {len(wanted & names)}/{len(wanted)}")
            self.assertTrue(fields)

    def test_project_and_issue_types_on_v2(self):
        project = self.client.get(f"/project/{self.project}", api=2)
        self.assertEqual(project["key"], self.project)
        say("project", self.project, "style:", project.get("style"), "id:", project.get("id"))
        types = {t["name"]: t["id"] for t in self.client.get("/issuetype/project", api=2, projectId=project["id"])}
        say("issue types:", ", ".join(sorted(types)))
        self.assertIn("Epic", types)

    def test_createmeta_on_v2(self):
        project = self.client.get(f"/project/{self.project}", api=2)
        types = {t["name"]: t["id"] for t in self.client.get("/issuetype/project", api=2, projectId=project["id"])}
        for name in self.config["projects"][self.project]["issue_types"]:
            meta = {f["fieldId"]: f for f in self.client.paged(
                f"/issue/createmeta/{self.project}/issuetypes/{types[name]}", keys=("fields", "values"), api=2)}
            wanted = {n: next((k for k, v in meta.items() if v.get("name") == n), None) for n in self.config["projects"][self.project]["issue_types"][name]}
            required = sorted(k for k, v in meta.items() if v.get("required") and not v.get("hasDefaultValue") and k not in AUTO_FIELDS)
            say(f"{name}: create-ready fields {wanted}; parent on create: {'parent' in meta}; other required: {required}")
            self.assertTrue(all(wanted.values()), f"{name}: not create-ready for {wanted}")

    def test_link_types_on_v2(self):
        types = self.client.get("/issueLinkType", api=2)["issueLinkTypes"]
        say("link types:", ", ".join(t["name"] for t in types))
        self.assertTrue(types)


@unittest.skipUnless(WRITE, "set RUN_LIVE=1 and RUN_LIVE_WRITE=1 to create issues in Jira")
class LiveWrite(unittest.TestCase):
    """Create, edit and link through /rest/api/2: the calls the app really makes."""

    def test_epic_story_edit_and_link_on_v2(self):
        settings = Settings(ROOT)
        config = settings.config()
        project = next(iter(config["projects"]))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with JiraClient(settings.writer(), gateway=settings.gateway) as client:
            field_id = {f["name"]: f["id"] for f in client.get("/field", api=2) if f.get("custom")}
            epic_fields = {field_id[n]: f"live check value for {n}" for n in config["projects"][project]["issue_types"]["Epic"]}
            ac = field_id["Acceptance Criteria"]

            epic = client.post("/issue", {"fields": {
                "project": {"key": project}, "issuetype": {"name": "Epic"},
                "summary": f"[phase-2 live check] Epic {stamp}", **epic_fields}}, api=2)
            say("created Epic", epic["key"], "id", epic["id"])

            def story(label):
                made = client.post("/issue", {"fields": {
                    "project": {"key": project}, "issuetype": {"name": "Story"},
                    "summary": f"[phase-2 live check] Story {label} {stamp}",
                    "parent": {"key": epic["key"]},
                    ac: "{noformat}\nGiven a story\nThen it is created\n{noformat}"}}, api=2)
                say("created Story", made["key"], "under", epic["key"])
                return made

            a, b = story("A"), story("B")

            self.assertIsNone(client.put(f"/issue/{a['key']}", {"fields": {"summary": f"[phase-2 live check] Story A edited {stamp}"}}, api=2))
            say("edited", a["key"], "with PUT")

            link_type = client.get("/issueLinkType", api=2)["issueLinkTypes"][0]["name"]
            client.post("/issueLink", {"type": {"name": link_type},
                                       "inwardIssue": {"key": a["key"]}, "outwardIssue": {"key": b["key"]}}, api=2)
            say("linked", a["key"], "and", b["key"], "as", link_type)

            got = client.get(f"/issue/{a['key']}", api=2)["fields"]
            self.assertIn("edited", got["summary"])
            self.assertEqual(got["parent"]["key"], epic["key"])
            self.assertIn("Then it is created", got[ac])
            self.assertEqual(len(got["issuelinks"]), 1)
            say("read back", a["key"], ": summary edited, parent set, custom field stored, 1 link")


if __name__ == "__main__":
    unittest.main()
