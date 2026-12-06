"""Generating a story payload: Jira field ids come from the field check, and a missing field_map.json is a message, not a crash."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from jwi.core.adf import adf_to_text, find_nodes  # noqa: E402
from jwi.access.jira_payload import load_field_map  # noqa: E402
from test_app_fields import FieldsApp, SAVED  # noqa: E402
from test_field_discovery import field_list  # noqa: E402

STORY = """\
jira_fields:
  summary: "Add Range Check"
  description: "As a developer, I want a range check, so that bad values are caught."
  acceptance_criteria: |
    Feature: Range
      Scenario: Out of range
        Given a value of 200
        Then it is rejected
  implementation_prompt: |
    You are a Senior Engineer.
  technical_architectural_guardrails: |
    - one handler
  unit_integration_test_specifications: |
    | # | Case |
    |---|---|
    | 1 | rejects 200 |
"""


class Generate(FieldsApp):
    def generate(self, key="TRASH-12", text=STORY, **extra):
        return self.client.post("/api/generate", json={"yaml_text": text, "issue_key": key, **extra})

    def test_custom_field_ids_come_from_the_cache(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        data = self.generate().get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(
            set(data["payload"]["fields"]),
            {"summary", "description", "customfield_10046", "customfield_10047", "customfield_10048", "customfield_10049"},
        )
        self.assertEqual(self.fake.requests, [])  # a cache hit needs no call to Jira

    def test_no_stale_rtfd_ids_are_ever_used(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        fields = set(self.generate().get_json()["payload"]["fields"])
        self.assertFalse(fields & {"customfield_10074", "customfield_10075", "customfield_10140", "customfield_10141"})

    def test_a_missing_cache_is_rebuilt_from_jira_and_saved(self):
        self.script()
        data = self.generate().get_json()
        self.assertTrue(data["ok"], data)
        self.assertIn("customfield_10046", data["payload"]["fields"])
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_a_missing_cache_and_a_failing_check_says_why_and_guesses_nothing(self):
        self.script(fields=field_list(Phase=None))
        r = self.generate()
        self.assertEqual(r.status_code, 400)
        error = r.get_json()["error"]
        self.assertIn("field ids are unknown", error)
        self.assertIn("'Phase' does not exist", error)
        self.assertIn("Field check page", error)
        self.assertFalse(self.cache.exists())

    def test_a_missing_cache_and_unreachable_jira_is_a_readable_error(self):
        from jwi.core.settings import Settings
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        r = self.generate()
        self.assertEqual(r.status_code, 400)
        self.assertIn("could not be reached", r.get_json()["error"])

    def test_a_project_that_is_not_in_the_cache_is_named(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        self.script()  # a project missing from the cache makes the app ask Jira again; DEMO is still not configured
        r = self.generate(key="DEMO-1")
        self.assertEqual(r.status_code, 400)
        self.assertIn("DEMO / Story is not in field_ids.json", r.get_json()["error"])

    def test_a_project_missing_from_the_cache_is_rebuilt_live_never_read_from_a_stale_entry(self):
        stale = json.loads(json.dumps(SAVED))
        stale["projects"] = {"OTHER": stale["projects"]["TRASH"]}  # a cache that lacks TRASH
        self.cache.write_text(json.dumps(stale), encoding="utf-8")
        self.script()
        data = self.generate().get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), SAVED)
        self.assertTrue(self.fake.requests)  # it did ask Jira

    def test_a_failed_project_is_named_and_not_guessed_from_an_old_cache(self):
        stale = json.loads(json.dumps(SAVED))
        stale["projects"] = {}  # what the check leaves when TRASH failed last time: no entry for it
        self.cache.write_text(json.dumps(stale), encoding="utf-8")
        self.script(fields=field_list(Phase=None))  # and it still fails now
        r = self.generate()
        self.assertEqual(r.status_code, 400)
        self.assertIn("field ids are unknown for TRASH", r.get_json()["error"])
        self.assertIn("'Phase' does not exist", r.get_json()["error"])

    def test_the_request_is_a_v3_edit_with_adf_fields(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        data = self.generate().get_json()
        self.assertEqual(data["endpoint"], "/rest/api/3/issue/TRASH-12")
        fields = data["payload"]["fields"]
        self.assertEqual(fields["summary"], "Add Range Check")  # one line: a plain string
        self.assertEqual(fields["description"]["type"], "doc")  # rich text: ADF
        (block,) = fields["customfield_10046"]["content"]
        self.assertEqual(block["attrs"], {"language": "gherkin"})  # the format config.json declares for the field
        self.assertEqual(len(find_nodes(fields["customfield_10049"], "table")), 1)  # markdown-rendered: a real table
        self.assertIn("rejects 200", adf_to_text(fields["customfield_10049"]))

    def test_the_readable_summary_describes_each_field(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        report = {f["yaml_key"]: f for f in self.generate().get_json()["fields"]}
        self.assertEqual(report["acceptance_criteria"]["name"], "Acceptance Criteria")
        self.assertEqual(report["acceptance_criteria"]["format"], "gherkin")
        self.assertEqual(report["acceptance_criteria"]["preview"], "Feature: Range")
        self.assertEqual(report["summary"]["format"], "plain")

    def test_the_formats_follow_config_json_when_it_changes(self):
        """Change a field's format in config.json and the very next request follows it, with no code change."""
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        cfg = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        cfg["fields"]["Acceptance Criteria"]["format"] = "text"
        (self.dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        data = self.generate().get_json()
        self.assertEqual(data["payload"]["fields"]["customfield_10046"]["content"][0]["type"], "paragraph")

    def test_an_epic_only_field_in_a_story_file_is_reported_as_ignored(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        data = self.generate(text=STORY + "  phase: \"Phase 1\"\n").get_json()
        self.assertTrue(any("phase" in w and "ignored" in w for w in data["warnings"]))

    def test_the_mise_identity_keys_are_accepted_and_not_sent(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        text = STORY.replace("jira_fields:\n", "jira_fields:\n  key: \"@@Story-03-01@@\"\n  parent: \"TRASH-14\"\n")
        data = self.generate(text=text).get_json()
        self.assertTrue(data["ok"], data)
        self.assertFalse(any("ignored" in w for w in data["warnings"]))

    def test_yaml_errors_and_empty_files_are_readable(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        bad = self.generate(text="a: [x\n")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("line", bad.get_json()["error"])
        empty = self.client.post("/api/generate", json={"yaml_text": "", "issue_key": "TRASH-12"})
        self.assertEqual(empty.status_code, 400)
        self.assertIn("Choose a YAML file", empty.get_json()["error"])

    def test_a_config_problem_is_a_message_not_a_crash(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        cfg = json.loads((self.dir / "config.json").read_text(encoding="utf-8"))
        del cfg["fields"]["Acceptance Criteria"]["yaml_key"]
        (self.dir / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        r = self.generate()
        self.assertEqual(r.status_code, 400)
        self.assertIn("has no yaml_key", r.get_json()["error"])

    def test_an_invalid_key_still_gets_the_original_message(self):
        r = self.generate(key="nope")
        self.assertEqual(r.status_code, 400)
        self.assertIn("issue key", r.get_json()["error"])
        self.assertEqual(self.fake.requests, [])


class FieldMapFile(FieldsApp):
    def point_at(self, path):
        saved = app_module.FIELD_MAP_PATH
        app_module.FIELD_MAP_PATH = path
        self.addCleanup(setattr, app_module, "FIELD_MAP_PATH", saved)

    def test_a_missing_field_map_does_not_crash_the_site(self):
        self.point_at(self.dir / "field_map.json")  # absent
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/fields").status_code, 200)

    def test_the_upload_page_says_the_file_is_missing(self):
        self.point_at(self.dir / "field_map.json")
        self.assertIn("field_map.json is missing", self.client.get("/").get_data(as_text=True))

    def test_the_field_check_does_not_need_field_map_json(self):
        self.point_at(self.dir / "field_map.json")
        self.script()
        self.assertTrue(self.check().get_json()["result"]["ok"])

    def test_generate_reports_a_missing_field_map(self):
        self.point_at(self.dir / "field_map.json")
        r = self.client.post("/api/generate", json={"yaml_text": STORY, "issue_key": "TRASH-12"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("field_map.json is missing", r.get_json()["error"])

    def test_a_broken_field_map_is_a_message(self):
        broken = self.dir / "field_map.json"
        broken.write_text("{nope", encoding="utf-8")
        self.point_at(broken)
        self.assertEqual(self.client.get("/").status_code, 200)
        r = self.client.post("/api/generate", json={"yaml_text": STORY, "issue_key": "TRASH-12"})
        self.assertIn("not valid JSON", r.get_json()["error"])


class ShippedFieldMap(unittest.TestCase):
    """field_map.json describes only the built-in fields: custom fields come from config.json and the field check."""

    def test_no_custom_field_ids_are_stored(self):
        text = (ROOT / "field_map.json").read_text(encoding="utf-8")
        self.assertNotIn("customfield_", text)

    def test_only_summary_and_description_are_listed_and_both_name_their_jira_field(self):
        fields = load_field_map(ROOT / "field_map.json")["fields"]
        self.assertEqual(list(fields), ["summary", "description"])
        self.assertTrue(all("jira_field" in v for v in fields.values()))

    def test_no_wiki_formats_remain(self):
        text = (ROOT / "field_map.json").read_text(encoding="utf-8")
        for wiki in ('"noformat"', '"monospace"'):
            self.assertNotIn(wiki, text)


if __name__ == "__main__":
    unittest.main()
