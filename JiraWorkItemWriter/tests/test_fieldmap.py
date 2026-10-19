"""Which Jira field each YAML key fills, per project and issue type. No network."""

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jwi.access.fieldmap import PLAIN, FieldMapError, FieldSpec, builtin_specs, fields_for  # noqa: E402
from jwi.access.jira_payload import load_field_map  # noqa: E402
from test_field_discovery import SAVED, trash_config  # noqa: E402

FIELD_MAP = load_field_map(ROOT / "field_map.json")


def specs(issue_type, config=None, cache=None, field_map=None):
    return fields_for(config or trash_config(), cache or SAVED, "TRASH", issue_type, field_map or FIELD_MAP)


class BuiltIns(unittest.TestCase):
    def test_summary_and_description_come_from_field_map_json(self):
        a, b = builtin_specs(FIELD_MAP)
        self.assertEqual((a.yaml_key, a.jira_field, a.format, a.custom), ("summary", "summary", PLAIN, False))
        self.assertEqual((b.yaml_key, b.jira_field, b.format, b.custom), ("description", "description", "text", False))

    def test_a_built_in_needs_a_jira_field(self):
        with self.assertRaises(FieldMapError) as cm:
            builtin_specs({"fields": {"acceptance_criteria": {"format": "noformat"}}})
        self.assertIn("needs a jira_field", str(cm.exception))
        self.assertIn("config.json", str(cm.exception))  # points at where custom fields belong

    def test_an_unknown_format_names_the_choices(self):
        with self.assertRaises(FieldMapError) as cm:
            builtin_specs({"fields": {"description": {"jira_field": "description", "format": "monospace"}}})
        self.assertIn("unknown format 'monospace'", str(cm.exception))
        self.assertIn("markdown-rendered", str(cm.exception))

    def test_a_missing_format_means_plain(self):
        (spec,) = builtin_specs({"fields": {"summary": {"jira_field": "summary"}}})
        self.assertEqual(spec.format, PLAIN)

    def test_no_fields_at_all_is_empty_not_an_error(self):
        self.assertEqual(builtin_specs({}), [])


class StoryFields(unittest.TestCase):
    def test_builtins_first_then_the_configured_custom_fields_in_order(self):
        got = specs("Story")
        self.assertEqual([s.yaml_key for s in got], [
            "summary", "description", "acceptance_criteria", "implementation_prompt",
            "technical_architectural_guardrails", "unit_integration_test_specifications"])

    def test_the_ids_come_from_the_field_check_not_from_any_file_of_ours(self):
        got = {s.yaml_key: s.jira_field for s in specs("Story")}
        self.assertEqual(got["acceptance_criteria"], "customfield_10046")
        self.assertEqual(got["unit_integration_test_specifications"], "customfield_10049")
        self.assertEqual((got["summary"], got["description"]), ("summary", "description"))

    def test_a_different_cache_gives_different_ids_with_no_other_change(self):
        moved = copy.deepcopy(SAVED)
        moved["projects"]["TRASH"]["issue_types"]["Story"]["fields"]["Acceptance Criteria"] = "customfield_20001"
        self.assertEqual({s.yaml_key: s.jira_field for s in specs("Story", cache=moved)}["acceptance_criteria"], "customfield_20001")

    def test_formats_come_from_config_json(self):
        got = {s.yaml_key: s.format for s in specs("Story")}
        self.assertEqual(got["acceptance_criteria"], "gherkin")
        self.assertEqual(got["implementation_prompt"], "markdown")
        self.assertEqual(got["technical_architectural_guardrails"], "markdown")
        self.assertEqual(got["unit_integration_test_specifications"], "markdown-rendered")
        self.assertEqual(got["description"], "text")

    def test_only_multi_line_fields_are_rich(self):
        got = {s.yaml_key: s.rich for s in specs("Story")}
        self.assertFalse(got["summary"])
        self.assertTrue(all(got[k] for k in ("description", "acceptance_criteria", "unit_integration_test_specifications")))

    def test_every_spec_knows_its_human_name_and_whether_it_is_custom(self):
        by_key = {s.yaml_key: s for s in specs("Story")}
        self.assertEqual(by_key["acceptance_criteria"].name, "Acceptance Criteria")
        self.assertTrue(by_key["acceptance_criteria"].custom)
        self.assertFalse(by_key["summary"].custom)


class EpicFields(unittest.TestCase):
    def test_an_epic_has_its_own_fields_and_none_of_the_stories(self):
        got = specs("Epic")
        self.assertEqual([s.yaml_key for s in got], ["summary", "description", "phase", "document_section_reference", "relative_complexity_note"])
        self.assertEqual({s.yaml_key: s.jira_field for s in got if s.custom},
                         {"phase": "customfield_10043", "document_section_reference": "customfield_10044",
                          "relative_complexity_note": "customfield_10045"})

    def test_one_line_custom_fields_are_plain_and_the_note_follows_its_declared_format(self):
        got = {s.yaml_key: s.format for s in specs("Epic")}
        self.assertEqual((got["phase"], got["document_section_reference"]), (PLAIN, PLAIN))
        self.assertEqual(got["relative_complexity_note"], "text")

    def test_story_and_epic_do_not_share_custom_fields(self):
        epic = {s.jira_field for s in specs("Epic") if s.custom}
        story = {s.jira_field for s in specs("Story") if s.custom}
        self.assertFalse(epic & story)


class WhatCannotBeBuilt(unittest.TestCase):
    def error(self, **kw):
        with self.assertRaises(FieldMapError) as cm:
            fields_for(kw.get("config", trash_config()), kw.get("cache", SAVED), kw.get("project", "TRASH"),
                       kw.get("issue_type", "Story"), kw.get("field_map", FIELD_MAP))
        return str(cm.exception)

    def test_a_project_not_in_the_cache(self):
        message = self.error(project="DEMO")
        self.assertIn("DEMO / Story is not in field_ids.json", message)
        self.assertIn("Field check", message)

    def test_an_issue_type_not_in_the_cache(self):
        self.assertIn("TRASH / Bug is not in field_ids.json", self.error(issue_type="Bug"))

    def test_issue_type_names_must_match_config_json_exactly(self):
        self.assertIn("TRASH / story is not in field_ids.json", self.error(issue_type="story"))

    def test_a_field_missing_from_the_cache(self):
        broken = copy.deepcopy(SAVED)
        del broken["projects"]["TRASH"]["issue_types"]["Story"]["fields"]["Acceptance Criteria"]
        message = self.error(cache=broken)
        self.assertIn("no id for 'Acceptance Criteria'", message)
        self.assertIn("Field check", message)

    def test_a_field_with_no_yaml_key_in_the_config(self):
        cfg = trash_config()
        del cfg["fields"]["Acceptance Criteria"]["yaml_key"]
        self.assertIn("'Acceptance Criteria' has no yaml_key", self.error(config=cfg))

    def test_a_config_that_lists_an_undeclared_field(self):
        cfg = trash_config()
        cfg["projects"]["TRASH"]["issue_types"]["Story"].append("Ghost")
        broken = copy.deepcopy(SAVED)
        broken["projects"]["TRASH"]["issue_types"]["Story"]["fields"]["Ghost"] = "customfield_1"
        self.assertIn("does not declare it", self.error(config=cfg, cache=broken))

    def test_a_config_that_does_not_list_the_project(self):
        cfg = trash_config()
        cfg["projects"] = {"OTHER": cfg["projects"]["TRASH"]}
        self.assertIn("config.json does not list project TRASH", self.error(config=cfg))

    def test_a_field_type_the_app_cannot_fill(self):
        cfg = trash_config()
        cfg["fields"]["Phase"]["type"] = "com.atlassian.jira.plugin.system.customfieldtypes:select"
        self.assertIn("cannot fill from YAML", self.error(config=cfg, issue_type="Epic"))

    def test_two_fields_cannot_share_a_yaml_key(self):
        cfg = trash_config()
        cfg["fields"]["Acceptance Criteria"]["yaml_key"] = "summary"
        self.assertIn("'summary' is used by both", self.error(config=cfg))

    def test_a_textarea_without_a_format_defaults_to_text(self):
        cfg = trash_config()
        del cfg["fields"]["Relative Complexity Note"]["format"]
        self.assertEqual({s.yaml_key: s.format for s in specs("Epic", config=cfg)}["relative_complexity_note"], "text")


class TheShippedFilesAgree(unittest.TestCase):
    def test_the_example_config_and_field_map_build_specs_for_both_issue_types(self):
        cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        cfg["projects"] = {"TRASH": cfg["projects"]["YOURPROJECTKEY"]}
        for issue_type in ("Epic", "Story"):
            built = fields_for(cfg, SAVED, "TRASH", issue_type, FIELD_MAP)
            self.assertTrue(all(isinstance(s, FieldSpec) for s in built))
            self.assertEqual(len({s.yaml_key for s in built}), len(built))


if __name__ == "__main__":
    unittest.main()
