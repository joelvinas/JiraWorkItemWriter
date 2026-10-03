"""Live checks against the real (disposable) Jira, as the writer service account, on REST API v3.

Skipped unless RUN_LIVE=1. The write tests also need RUN_LIVE_WRITE=1, because they
create issues in the first project listed in config.json and the writer cannot delete them.

    set RUN_LIVE=1&& set RUN_LIVE_WRITE=1&& python -m unittest tests.test_live -v

Credentials come from .env.writer exactly as the app reads them. Nothing here
prints a credential. Results are printed to stderr so they show in the run output.

These tests are for development only: drop the write tests once the working version is accepted.
"""

import json
import os
import sys
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from adf import adf_to_text, comparable, field_to_adf, find_nodes, text_to_adf  # noqa: E402
from field_discovery import cache_from, discover  # noqa: E402
from jira_client import JiraClient, JiraError  # noqa: E402
from settings import Settings  # noqa: E402

LIVE = os.environ.get("RUN_LIVE") == "1"
WRITE = LIVE and os.environ.get("RUN_LIVE_WRITE") == "1"
AUTO_FIELDS = {"summary", "issuetype", "project", "reporter"}
EPIC = yaml.safe_load((ROOT / "samples" / "proj-epic-01.yaml").read_text(encoding="utf-8"))[0]
GHERKIN = "Feature: Scrub\n\n  Scenario: Null key\n    Given a row with no key\n    When the scrub runs\n    Then the row is dropped"
GUARDRAILS = (
    "- Reference Blueprints: look for any existing rule or policy types under the scrub layer.\n"
    "- All rejected rows pass through a single rejection handler (`reject_rows`).\n"
    "- Read `max_reviewable_distinct_values` from the manifest, never from code."
)
SPEC_TABLE = (
    "| # | Scenario Mapped | Level | Test Case |\n"
    "|---|---|---|---|\n"
    "| 1 | Null key is dropped | Unit + PySpark job | Row with null `complaint_id` is **absent** from output |\n"
    "| 2 | Unexpected value flagged | Integration + Postgres | `pending_value` has one row per distinct value, count = 3 |\n"
    "| 3 | Pipe in a cell | Unit | Value `a\\|b` is kept |"
)
PROMPT = (
    "You are a Senior Python/PySpark Engineer.\n\n"
    "Architectural Guardrails (the plan must satisfy these):\n" + GUARDRAILS + "\n\n"
    "Test Specifications (the plan must address each of these):\n" + SPEC_TABLE + "\n\n"
    "Required Plan Contents:\n1. Proposed file list\n2. Interface sketches"
)
# What the app will do: each multi-line field is written in the format config.json declares for it.
CONTENT = {
    "Acceptance Criteria": GHERKIN,
    "Implementation Prompt": PROMPT,
    "Technical & Architectural Guardrails": GUARDRAILS,
    "Unit & Integration Test Specifications": SPEC_TABLE,
}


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

    def test_configured_fields_exist(self):
        fields = self.client.get("/field")
        names = {f["name"] for f in fields if f.get("custom")}
        wanted = set(self.config["fields"])
        say(f"GET /field -> {len(fields)} fields; configured fields found: {len(wanted & names)}/{len(wanted)}")
        self.assertEqual(wanted - names, set())

    def test_createmeta_says_what_can_be_created(self):
        project = self.client.get(f"/project/{self.project}")
        self.assertEqual(project["key"], self.project)
        types = {t["name"]: t["id"] for t in self.client.get("/issuetype/project", projectId=project["id"])}
        say("project", self.project, "style:", project.get("style"), "| issue types:", ", ".join(sorted(types)))
        for name, wanted_names in self.config["projects"][self.project]["issue_types"].items():
            meta = {f["fieldId"]: f for f in self.client.paged(
                f"/issue/createmeta/{self.project}/issuetypes/{types[name]}", keys=("fields", "values"))}
            ids = {n: next((k for k, v in meta.items() if v.get("name") == n), None) for n in wanted_names}
            required = sorted(k for k, v in meta.items() if v.get("required") and not v.get("hasDefaultValue") and k not in AUTO_FIELDS)
            say(f"{name}: create-ready {ids}; parent on create: {'parent' in meta}; other required: {required}")
            self.assertTrue(all(ids.values()), f"{name}: not create-ready for {ids}")

    def test_field_discovery_rebuilds_the_cache_from_jira_alone(self):
        """GET calls alone, as the writer, find every declared field. Ids are not pinned: they change if fields are recreated.

        tests/fixtures/field_ids.trash.json is the offline tests' model of TRASH as first set up; the live
        site may have newer ids (the fields were recreated by Setup), so only the structure is compared.
        """
        model = json.loads((ROOT / "tests" / "fixtures" / "field_ids.trash.json").read_text(encoding="utf-8"))
        result = discover(self.client, self.config)
        say("discovery ok:", result["ok"], "| problems:", result["problems"], "| warnings:", result["warnings"])
        say("calls the writer could not make:", [d["call"] for d in result["denied"]] or "none")
        self.assertTrue(result["ok"], result["problems"])
        cache = cache_from(result)
        self.assertEqual(list(cache["fields"]), list(model["fields"]))  # same fields, same order
        for name, field in cache["fields"].items():
            self.assertRegex(field["id"], r"^customfield_\d+$")
            self.assertEqual(field["type"], model["fields"][name]["type"])
            self.assertEqual(field["yaml_key"], model["fields"][name]["yaml_key"])
            self.assertEqual(field["jql"], f"cf[{field['id'].split('_')[-1]}]")
        project = cache["projects"][self.project]
        for issue_type, entry in model["projects"][self.project]["issue_types"].items():
            self.assertEqual(list(project["issue_types"][issue_type]["fields"]), list(entry["fields"]))
        say("found all", len(cache["fields"]), "fields with the right types and yaml keys:",
            {n: f["id"] for n, f in cache["fields"].items()})

    def test_link_types(self):
        types = self.client.get("/issueLinkType")["issueLinkTypes"]
        say("link types:", ", ".join(t["name"] for t in types))
        self.assertTrue(types)

    def test_jql_search_finds_issues_in_the_project(self):
        data = self.client.get("/search/jql", jql=f"project = {self.project} ORDER BY created DESC", maxResults=5, fields="summary")
        say("JQL search ok; sample of recent issues:", [i["key"] for i in data.get("issues", [])])
        self.assertIn("issues", data)


@unittest.skipUnless(WRITE, "set RUN_LIVE=1 and RUN_LIVE_WRITE=1 to create issues in Jira")
class LiveWrite(unittest.TestCase):
    """Create, edit and link through /rest/api/3 with ADF: the calls the app will really make."""

    @classmethod
    def setUpClass(cls):
        settings = Settings(ROOT)
        cls.config = settings.config()
        cls.project = next(iter(cls.config["projects"]))
        cls.client = JiraClient(settings.writer(), gateway=settings.gateway)
        cls.field_id = {f["name"]: f["id"] for f in cls.client.get("/field") if f.get("custom")}

    @classmethod
    def tearDownClass(cls):
        cls.client.close()

    def test_a_plain_string_is_refused_for_a_rich_text_field(self):
        """Documents why ADF is needed: v3 rejects wiki-style strings for description."""
        with self.assertRaises(JiraError) as cm:
            self.client.post("/issue", {"fields": {
                "project": {"key": self.project}, "issuetype": {"name": "Story"},
                "summary": "[v3 live check] should never be created", "description": "plain string"}})
        say("plain-string description refused:", cm.exception.status, cm.exception.detail[:120])
        self.assertEqual(cm.exception.status, 400)

    def test_epic_story_edit_fixup_and_link_on_v3(self):
        c, f = self.client, self.field_id
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")

        epic = c.post("/issue", {"fields": {
            "project": {"key": self.project}, "issuetype": {"name": "Epic"},
            "summary": f"[v3 live check] Epic {stamp}",
            "description": text_to_adf(EPIC["description"]),
            f["Phase"]: EPIC["phase"],
            f["Document Section Reference"]: EPIC["document_section_reference"],
            f["Relative Complexity Note"]: text_to_adf(EPIC["relative_complexity_note"]),
        }})
        say("created Epic", epic["key"], "id", epic["id"], f"(description {len(EPIC['description'])} chars)")

        def fmt(name):
            return self.config["fields"][name].get("format", "text")

        def story(label):
            made = c.post("/issue", {"fields": {
                "project": {"key": self.project}, "issuetype": {"name": "Story"},
                "summary": f"[v3 live check] Story {label} {stamp}",
                "parent": {"key": epic["key"]},
                "description": text_to_adf(f"As a developer, I want {label}, so that it works."),
                **{f[name]: field_to_adf(text, fmt(name)) for name, text in CONTENT.items()},
            }})
            say("created Story", made["key"], "under", epic["key"],
                "| formats:", {n.split(" ")[0]: fmt(n) for n in CONTENT})
            return made

        a, b = story("A"), story("B")

        # Fix-up pass: swap a proposed key for a real one in the Epic text, as the app will do.
        fixed = EPIC["description"].replace("PROJ-Epic-02", b["key"])
        self.assertNotEqual(fixed, EPIC["description"])
        self.assertIsNone(c.put(f"/issue/{epic['key']}", {"fields": {"description": text_to_adf(fixed)}}))
        say("rewrote the Epic description with PUT, swapping PROJ-Epic-02 for", b["key"])

        self.assertIsNone(c.put(f"/issue/{a['key']}", {"fields": {"summary": f"[v3 live check] Story A edited {stamp}"}}))

        link_type = c.get("/issueLinkType")["issueLinkTypes"][0]["name"]
        c.post("/issueLink", {"type": {"name": link_type},
                              "inwardIssue": {"key": a["key"]}, "outwardIssue": {"key": b["key"]}})
        say("linked", a["key"], "and", b["key"], "as", link_type)

        # Read everything back and compare what Jira stored with what we sent.
        got_epic = c.get(f"/issue/{epic['key']}")["fields"]
        self.assertEqual(comparable(adf_to_text(got_epic["description"])), comparable(fixed))
        self.assertIn(b["key"], adf_to_text(got_epic["description"]))
        self.assertNotIn("PROJ-Epic-02", adf_to_text(got_epic["description"]))
        self.assertEqual(got_epic[f["Phase"]], EPIC["phase"])
        self.assertEqual(got_epic[f["Document Section Reference"]], EPIC["document_section_reference"])
        self.assertEqual(comparable(adf_to_text(got_epic[f["Relative Complexity Note"]])), comparable(EPIC["relative_complexity_note"]))

        got_a = c.get(f"/issue/{a['key']}")["fields"]
        self.assertIn("edited", got_a["summary"])
        self.assertEqual(got_a["parent"]["key"], epic["key"])
        self.assertEqual(len(got_a["issuelinks"]), 1)

        # Per-format results, read back from Jira.
        def stored(name):
            return got_a[f[name]]

        for name, text in CONTENT.items():
            doc = stored(name)
            kinds = [n["type"] for n in doc["content"]]
            langs = [n.get("attrs", {}).get("language") for n in find_nodes(doc, "codeBlock")]
            say(f"{name}: format={fmt(name)}, Jira stored blocks={kinds}, code language={langs}")

        self.assertEqual(adf_to_text(stored("Acceptance Criteria")), GHERKIN)
        self.assertEqual(len(find_nodes(stored("Acceptance Criteria"), "codeBlock")), 1)

        # The prompt is raw text, with its embedded table untouched, ready to paste into an IDE agent.
        prompt_doc = stored("Implementation Prompt")
        self.assertEqual(find_nodes(prompt_doc, "table"), [])
        self.assertEqual(adf_to_text(prompt_doc), PROMPT)

        self.assertEqual(find_nodes(stored("Technical & Architectural Guardrails"), "table"), [])
        self.assertEqual(adf_to_text(stored("Technical & Architectural Guardrails")), GUARDRAILS)

        # The test specifications are a real grid.
        spec_doc = stored("Unit & Integration Test Specifications")
        (table,) = find_nodes(spec_doc, "table")
        self.assertEqual(len(table["content"]), 4)
        self.assertEqual([c["type"] for c in table["content"][0]["content"]], ["tableHeader"] * 4)
        self.assertEqual(adf_to_text(spec_doc), adf_to_text(field_to_adf(SPEC_TABLE, "markdown-rendered")))
        say("read back: Epic text and key swap, Story parent and link, gherkin and markdown code blocks, "
            "raw prompt with its embedded table, and the test specifications as a real table all match what was sent")


if __name__ == "__main__":
    unittest.main()
