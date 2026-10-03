"""Generating a story payload: Jira field ids come from the field check, and a missing field_map.json is a message, not a crash."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from jira_payload import StoryFileError, load_field_map, resolve_field_ids  # noqa: E402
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
        from settings import Settings
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        r = self.generate()
        self.assertEqual(r.status_code, 400)
        self.assertIn("could not be reached", r.get_json()["error"])

    def test_a_project_that_is_not_in_the_cache_is_named(self):
        self.cache.write_text(json.dumps(SAVED), encoding="utf-8")
        r = self.generate(key="DEMO-1")
        self.assertEqual(r.status_code, 400)
        self.assertIn("DEMO / Story is not in field_ids.json", r.get_json()["error"])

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
    """field_map.json must not carry Jira ids for custom fields: the field check supplies them."""

    def test_no_custom_field_ids_are_stored(self):
        self.assertNotIn("customfield_", (ROOT / "field_map.json").read_text(encoding="utf-8").replace(
            "Custom fields carry NO", ""))

    def test_only_built_in_fields_name_their_jira_field(self):
        fields = load_field_map(ROOT / "field_map.json")["fields"]
        self.assertEqual({k for k, v in fields.items() if "jira_field" in v}, {"summary", "description"})

    def test_resolve_field_ids_fills_custom_fields_and_leaves_built_ins(self):
        ids = {"acceptance_criteria": "customfield_1", "implementation_prompt": "customfield_2",
               "technical_architectural_guardrails": "customfield_3", "unit_integration_test_specifications": "customfield_4"}
        resolved = resolve_field_ids(load_field_map(ROOT / "field_map.json"), ids)
        self.assertEqual(resolved["fields"]["summary"]["jira_field"], "summary")
        self.assertEqual(resolved["fields"]["acceptance_criteria"]["jira_field"], "customfield_1")

    def test_resolving_does_not_change_the_original(self):
        original = load_field_map(ROOT / "field_map.json")
        resolve_field_ids(original, {"acceptance_criteria": "customfield_1", "implementation_prompt": "x",
                                     "technical_architectural_guardrails": "y", "unit_integration_test_specifications": "z"})
        self.assertNotIn("jira_field", original["fields"]["acceptance_criteria"])

    def test_unknown_ids_are_named(self):
        with self.assertRaises(StoryFileError) as cm:
            resolve_field_ids(load_field_map(ROOT / "field_map.json"), {"acceptance_criteria": "customfield_1"})
        message = str(cm.exception)
        self.assertIn("implementation_prompt", message)
        self.assertNotIn("acceptance_criteria", message)


if __name__ == "__main__":
    unittest.main()
