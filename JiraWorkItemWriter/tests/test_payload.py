"""Building Jira v3 requests from story and Epic YAML: ADF fields, one-line strings, links, placeholders."""

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import jira_payload  # noqa: E402
from adf import adf_to_text, find_nodes  # noqa: E402
from fieldmap import fields_for  # noqa: E402
from jira_payload import (  # noqa: E402
    StoryFileError,
    build_payload,
    detect_placeholder,
    fields_from,
    load_field_map,
    load_yaml,
    parse_story,
)
from test_field_discovery import SAVED, trash_config  # noqa: E402

FIELD_MAP = load_field_map(ROOT / "field_map.json")
STORY_SPECS = fields_for(trash_config(), SAVED, "TRASH", "Story", FIELD_MAP)
EPIC_SPECS = fields_for(trash_config(), SAVED, "TRASH", "Epic", FIELD_MAP)

SPEC_TABLE = "| # | Scenario | Test |\n|---|---|---|\n| 1 | Null key | row dropped |"
GHERKIN = "Feature: Range\n\n  Scenario: Out of range\n    Given a value of 200\n    Then it is rejected"
PROMPT = "You are a Senior Engineer.\n\nTest Specifications:\n" + SPEC_TABLE + "\n\nRequired Plan Contents:\n1. Files"


def story(**over):
    data = {
        "key": "@@Story-03-01@@", "parent": "TRASH-14", "summary": "Add Range Check",
        "description": "As a developer, I want a range check,\nso that bad values are caught.\n\nSecond paragraph.",
        "acceptance_criteria": GHERKIN, "implementation_prompt": PROMPT,
        "technical_architectural_guardrails": "- one handler\n- read limits from the manifest",
        "unit_integration_test_specifications": SPEC_TABLE, "dependencies": [],
    }
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


def build(story_data=None, **kw):
    return build_payload(story_data or story(), STORY_SPECS, FIELD_MAP, kw.pop("issue_key", "TRASH-12"), **kw)


class TheRequestBody(unittest.TestCase):
    def setUp(self):
        self.result = build()
        self.fields = self.result["payload"]["fields"]

    def test_the_fields_are_the_stories_jira_fields(self):
        self.assertEqual(set(self.fields), {"summary", "description", "customfield_10046", "customfield_10047",
                                            "customfield_10048", "customfield_10049"})

    def test_one_line_fields_are_plain_strings(self):
        self.assertEqual(self.fields["summary"], "Add Range Check")

    def test_the_description_is_adf_paragraphs(self):
        doc = self.fields["description"]
        self.assertEqual((doc["version"], doc["type"]), (1, "doc"))
        self.assertEqual([n["type"] for n in doc["content"]], ["paragraph", "paragraph"])
        self.assertEqual(adf_to_text(doc), story()["description"])

    def test_gherkin_is_a_tagged_code_block_with_the_exact_text(self):
        (block,) = self.fields["customfield_10046"]["content"]
        self.assertEqual((block["type"], block["attrs"]), ("codeBlock", {"language": "gherkin"}))
        self.assertEqual(adf_to_text(self.fields["customfield_10046"]), GHERKIN)

    def test_the_implementation_prompt_stays_raw_markdown_with_its_table_untouched(self):
        doc = self.fields["customfield_10047"]
        self.assertEqual(find_nodes(doc, "table"), [])
        self.assertEqual(adf_to_text(doc), PROMPT)
        self.assertEqual(doc["content"][0]["attrs"], {"language": "markdown"})

    def test_the_test_specifications_become_a_real_table(self):
        self.assertEqual(len(find_nodes(self.fields["customfield_10049"], "table")), 1)

    def test_no_wiki_markup_is_produced_anywhere(self):
        text = json.dumps(self.result["payload"])
        for wiki in ("{noformat}", "{{", "h1."):
            self.assertNotIn(wiki, text)

    def test_the_payload_is_plain_json(self):
        self.assertEqual(json.loads(json.dumps(self.result["payload"])), self.result["payload"])

    def test_the_stories_own_identity_keys_are_not_sent_as_fields(self):
        self.assertNotIn("key", self.fields)
        self.assertNotIn("parent", self.fields)
        self.assertFalse(any("key" in w or "parent" in w for w in self.result["warnings"]))

    def test_the_input_is_not_changed(self):
        data = story()
        before = copy.deepcopy(data)
        build(data)
        self.assertEqual(data, before)

    def test_the_wiki_machinery_is_gone(self):
        for name in ("format_text", "FORMATS", "resolve_field_ids"):
            self.assertFalse(hasattr(jira_payload, name), name)


class OneLineFields(unittest.TestCase):
    def test_line_breaks_in_a_summary_become_spaces_and_the_ends_are_trimmed(self):
        fields = build(story(summary="  Add Range\n  Check \n"))["payload"]["fields"]
        self.assertEqual(fields["summary"], "Add Range Check")

    def test_a_summary_over_255_characters_is_refused_with_its_length(self):
        with self.assertRaises(StoryFileError) as cm:
            build(story(summary="x" * 256))
        self.assertIn("256 characters", str(cm.exception))
        self.assertIn("255", str(cm.exception))
        build(story(summary="x" * 255))  # exactly the limit is fine

    def test_a_short_text_custom_field_on_an_epic_is_a_plain_string(self):
        fields, _, _ = fields_from({"summary": "E", "phase": "Phase 1", "document_section_reference": "§3\n§4",
                                    "relative_complexity_note": "Heavy lift."}, EPIC_SPECS)
        self.assertEqual(fields["customfield_10043"], "Phase 1")
        self.assertEqual(fields["customfield_10044"], "§3 §4")
        self.assertEqual(fields["customfield_10045"]["type"], "doc")  # the note is rich text

    def test_non_text_values_are_refused(self):
        for bad in (5, ["a"], {"a": 1}, True):
            with self.assertRaises(StoryFileError) as cm:
                build(story(summary=bad))
            self.assertIn("summary must be text", str(cm.exception))


class MissingAndExtra(unittest.TestCase):
    def test_a_missing_or_empty_field_is_left_out_with_a_warning(self):
        result = build(story(implementation_prompt=None, technical_architectural_guardrails="  \n"))
        self.assertNotIn("customfield_10047", result["payload"]["fields"])
        self.assertNotIn("customfield_10048", result["payload"]["fields"])
        warnings = " ".join(result["warnings"])
        self.assertIn("implementation_prompt is missing or empty", warnings)
        self.assertIn("technical_architectural_guardrails is missing or empty", warnings)
        self.assertIn("Jira's value is left unchanged", warnings)

    def test_nothing_to_send_is_an_error(self):
        with self.assertRaises(StoryFileError) as cm:
            build({"key": "@@Story-03-01@@", "parent": "TRASH-14"})
        self.assertIn("Nothing to send", str(cm.exception))

    def test_unknown_keys_are_named_in_a_warning(self):
        result = build(story(owner="Joel", priority="High"))
        self.assertIn("Not mapped for this issue type, so ignored: owner, priority.", result["warnings"])

    def test_an_epic_key_is_not_mapped_for_a_story(self):
        result = build(story(phase="Phase 1"))
        self.assertTrue(any("phase" in w and "ignored" in w for w in result["warnings"]))
        self.assertNotIn("customfield_10043", result["payload"]["fields"])


class TheReadableSummary(unittest.TestCase):
    def setUp(self):
        self.report = {r["yaml_key"]: r for r in build()["fields"]}

    def test_each_filled_field_is_described(self):
        r = self.report["acceptance_criteria"]
        self.assertEqual((r["jira_field"], r["name"], r["format"]), ("customfield_10046", "Acceptance Criteria", "gherkin"))
        self.assertEqual(r["chars"], len(GHERKIN))

    def test_the_preview_is_the_first_non_blank_line(self):
        self.assertEqual(self.report["summary"]["preview"], "Add Range Check")
        self.assertEqual(self.report["acceptance_criteria"]["preview"], "Feature: Range")
        self.assertEqual(self.report["description"]["preview"], "As a developer, I want a range check,")

    def test_a_table_previews_as_its_header_row(self):
        self.assertEqual(self.report["unit_integration_test_specifications"]["preview"], "# | Scenario | Test")

    def test_a_long_first_line_is_shortened_with_an_ellipsis(self):
        long_line = "word " * 60
        preview = {r["yaml_key"]: r for r in build(story(description=long_line))["fields"]}["description"]["preview"]
        self.assertEqual(len(preview), 100)
        self.assertTrue(preview.endswith("…"))

    def test_the_report_is_in_the_order_of_the_specs(self):
        self.assertEqual(list(self.report), ["summary", "description", "acceptance_criteria", "implementation_prompt",
                                             "technical_architectural_guardrails", "unit_integration_test_specifications"])


class PlaceholdersAndProposedKeys(unittest.TestCase):
    def test_the_stories_own_placeholder_is_detected_and_replaced_with_its_key(self):
        data = story(description="This is atomic story ICE-TBD-4, see ICE-TBD-4 and ICE-TBD-40.")
        self.assertEqual(detect_placeholder(data), "ICE-TBD-4")
        result = build(data)
        self.assertEqual(result["placeholder"], "ICE-TBD-4")
        text = adf_to_text(result["payload"]["fields"]["description"])
        self.assertEqual(text, "This is atomic story TRASH-12, see TRASH-12 and ICE-TBD-40.")  # whole tokens only

    def test_an_explicit_placeholder_wins(self):
        result = build(story(description="See ICE-TBD-9 and ICE-TBD-4."), placeholder="ICE-TBD-9")
        self.assertEqual(adf_to_text(result["payload"]["fields"]["description"]), "See TRASH-12 and ICE-TBD-4.")

    def test_the_most_common_placeholder_is_chosen_when_none_is_named(self):
        self.assertEqual(detect_placeholder({"a": "ICE-TBD-1 ICE-TBD-2 ICE-TBD-2"}), "ICE-TBD-2")
        self.assertIsNone(detect_placeholder({"a": "nothing here"}))

    def test_placeholders_left_over_are_warned_about(self):
        result = build(story(description="Needs ICE-TBD-7 and ICE-TBD-8 and atomic story ICE-TBD-4."))
        self.assertTrue(any("Placeholders still present: ICE-TBD-7, ICE-TBD-8" in w for w in result["warnings"]))

    def test_proposed_keys_still_in_the_text_are_warned_about(self):
        result = build(story(description="Blocked by @@Story-03-02@@ and PROJ-Epic-07."))
        warning = next(w for w in result["warnings"] if w.startswith("Proposed keys still present"))
        self.assertIn("@@Story-03-02@@", warning)
        self.assertIn("PROJ-Epic-07", warning)

    def test_no_warning_when_there_are_none(self):
        self.assertFalse(any("Proposed keys" in w for w in build()["warnings"]))


class Links(unittest.TestCase):
    def dep(self, inward="TRASH-12", outward="TRASH-5", link="Blocks"):
        return {"link_type": link, "inward_issue": inward, "outward_issue": outward}

    def links_of(self, deps, **kw):
        result = build(story(dependencies=deps), **kw)
        return result["payload"].get("update", {}).get("issuelinks"), result

    def test_this_issue_as_the_inward_end(self):
        links, result = self.links_of([self.dep()])
        self.assertEqual(links, [{"add": {"type": {"name": "Blocks"}, "inwardIssue": {"key": "TRASH-5"}}}])
        self.assertEqual(result["fields"][-1]["format"], "1 link")
        self.assertEqual(result["fields"][-1]["preview"], "Blocks TRASH-5")

    def test_this_issue_as_the_outward_end(self):
        links, _ = self.links_of([self.dep(inward="TRASH-5", outward="TRASH-12")])
        self.assertEqual(links, [{"add": {"type": {"name": "Blocks"}, "outwardIssue": {"key": "TRASH-5"}}}])

    def test_several_links_are_pluralised(self):
        _, result = self.links_of([self.dep(), self.dep(outward="TRASH-6", link="Relates")])
        self.assertEqual(result["fields"][-1]["format"], "2 links")

    def test_a_link_that_does_not_involve_this_issue_is_skipped_with_a_warning(self):
        links, result = self.links_of([self.dep(inward="TRASH-7", outward="TRASH-8")])
        self.assertIsNone(links)
        self.assertTrue(any("does not involve TRASH-12" in w for w in result["warnings"]))

    def test_an_incomplete_link_is_skipped_with_a_warning(self):
        links, result = self.links_of([{"link_type": "Blocks", "inward_issue": "TRASH-12"}])
        self.assertIsNone(links)
        self.assertTrue(any("needs link_type, inward_issue and outward_issue" in w for w in result["warnings"]))

    def test_links_can_be_switched_off(self):
        links, _ = self.links_of([self.dep()], include_links=False)
        self.assertIsNone(links)

    def test_dependencies_must_be_a_list(self):
        with self.assertRaises(StoryFileError):
            build(story(dependencies="TRASH-5"))

    def test_the_update_section_is_absent_when_there_are_no_links(self):
        self.assertNotIn("update", build()["payload"])


class TheIssueKey(unittest.TestCase):
    def test_it_is_cleaned_and_checked(self):
        self.assertEqual(build(issue_key=" trash-12 ")["payload"]["fields"]["summary"], "Add Range Check")
        for bad in ("", "nope", "../etc", "TRASH-", "12"):
            with self.assertRaises(StoryFileError) as cm:
                build(issue_key=bad)
            self.assertIn("issue key", str(cm.exception))


class ReadingTheYaml(unittest.TestCase):
    TEXT = "jira_fields:\n  summary: x\n  description: y\n"

    def test_the_jira_fields_mapping_is_returned(self):
        self.assertEqual(parse_story(self.TEXT), {"summary": "x", "description": "y"})

    def test_a_flat_mapping_is_accepted_too(self):
        self.assertEqual(parse_story("summary: x\n"), {"summary": "x"})

    def test_a_bom_and_a_code_fence_are_tolerated(self):
        self.assertEqual(parse_story("﻿```yaml\n" + self.TEXT + "```\n")["summary"], "x")

    def test_a_yaml_error_says_where(self):
        with self.assertRaises(StoryFileError) as cm:
            parse_story("a: [x\n")
        self.assertIn("line", str(cm.exception))

    def test_things_that_are_not_mappings_are_refused(self):
        for text in ("- a\n- b\n", "just text\n", "jira_fields: nope\n"):
            with self.assertRaises(StoryFileError):
                parse_story(text)

    def test_load_yaml_returns_any_shape(self):
        self.assertEqual(load_yaml("- a\n- b\n"), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
