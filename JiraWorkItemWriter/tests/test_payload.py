"""Checks the generated payload against what Jira rendered for RTFD-12.

samples/RTFD-12.xml is the Jira export of the finished issue, so it is the
ground truth for how each YAML key should land in Jira.
"""

import html
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jira_payload import (  # noqa: E402
    StoryFileError,
    build_payload,
    detect_placeholder,
    load_field_map,
    parse_story,
)

FIELD_MAP = load_field_map(ROOT / "field_map.json")
STORY_TEXT = (ROOT / "samples" / "RTFD-12_YAML.md").read_text(encoding="utf-8")
XML = ET.parse(ROOT / "samples" / "RTFD-12.xml").getroot()


def jira_preformatted(field_id: str) -> str:
    """Text inside the rendered {noformat} panel of a custom field."""
    for cf in XML.iter("customfield"):
        if cf.get("id") == field_id:
            raw = cf.find("customfieldvalues/customfieldvalue").text
            return html.unescape(re.search(r"<pre>(.*?)</pre>", raw, re.DOTALL).group(1))
    raise AssertionError(f"{field_id} not found in XML")


def unwrap_noformat(value: str) -> str:
    assert value.startswith("{noformat}\n") and value.endswith("\n{noformat}")
    return value[len("{noformat}\n") : -len("\n{noformat}")]


class PayloadMatchesJira(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        story = parse_story(STORY_TEXT)
        cls.result = build_payload(story, FIELD_MAP, "RTFD-12")
        cls.payload = cls.result["payload"]

    def test_placeholder_detected(self):
        self.assertEqual(detect_placeholder(parse_story(STORY_TEXT)), "ICE-TBD-4")
        self.assertEqual(self.result["placeholder"], "ICE-TBD-4")

    def test_summary(self):
        self.assertEqual(self.payload["fields"]["summary"], XML.find(".//item/summary").text)

    def test_description_is_monospace_markup(self):
        desc = html.unescape(re.search(r"<tt>(.*?)</tt>", XML.find(".//item/description").text, re.DOTALL).group(1))
        self.assertEqual(self.payload["fields"]["description"], "{{" + desc + "}}")

    def test_each_textarea_matches_the_rendered_text(self):
        for yaml_key, cfg in FIELD_MAP["fields"].items():
            if cfg["format"] != "noformat":
                continue
            with self.subTest(field=yaml_key):
                sent = unwrap_noformat(self.payload["fields"][cfg["jira_field"]])
                # Jira kept a stray trailing newline on one field; it is invisible, so ignore it.
                self.assertEqual(sent, jira_preformatted(cfg["jira_field"]).rstrip())

    def test_issue_link_direction(self):
        # RTFD-12 "is blocked by" ICE-113 in the export.
        inward = XML.find(".//issuelinktype/inwardlinks/issuelink/issuekey").text
        self.assertEqual(inward, "ICE-113")
        self.assertEqual(
            self.payload["update"]["issuelinks"],
            [{"add": {"type": {"name": "Blocks"}, "inwardIssue": {"key": "ICE-113"}}}],
        )

    def test_no_placeholder_left_and_no_warnings(self):
        self.assertNotIn("TBD", str(self.payload))
        self.assertEqual(self.result["warnings"], [])


class Options(unittest.TestCase):
    def setUp(self):
        self.story = parse_story(STORY_TEXT)

    def test_links_can_be_left_out(self):
        result = build_payload(self.story, FIELD_MAP, "RTFD-12", include_links=False)
        self.assertNotIn("update", result["payload"])

    def test_description_can_be_plain(self):
        result = build_payload(self.story, FIELD_MAP, "RTFD-12", format_overrides={"description": "plain"})
        self.assertFalse(result["payload"]["fields"]["description"].startswith("{{"))

    def test_outward_side_uses_outward_issue(self):
        story = {"summary": "s", "dependencies": [{"link_type": "Blocks", "inward_issue": "ICE-9", "outward_issue": "RTFD-12"}]}
        result = build_payload(story, FIELD_MAP, "RTFD-12")
        self.assertEqual(
            result["payload"]["update"]["issuelinks"][0]["add"]["outwardIssue"], {"key": "ICE-9"}
        )

    def test_fenced_markdown_is_accepted(self):
        fenced = "```yaml\n" + STORY_TEXT + "\n```\n"
        plain = build_payload(parse_story(STORY_TEXT), FIELD_MAP, "RTFD-12")["payload"]
        self.assertEqual(build_payload(parse_story(fenced), FIELD_MAP, "RTFD-12")["payload"], plain)

    def test_bad_issue_key(self):
        with self.assertRaises(StoryFileError):
            build_payload(self.story, FIELD_MAP, "not a key")

    def test_bad_yaml_reports_a_line(self):
        with self.assertRaises(StoryFileError) as ctx:
            parse_story("jira_fields:\n  summary: [unclosed\n")
        self.assertIn("line", str(ctx.exception))

    def test_other_placeholders_are_flagged_not_replaced(self):
        story = {"summary": "Needs ICE-TBD-9 first", "implementation_prompt": "atomic story ICE-TBD-4"}
        result = build_payload(story, FIELD_MAP, "RTFD-12")
        self.assertIn("ICE-TBD-9", result["payload"]["fields"]["summary"])
        self.assertTrue(any("ICE-TBD-9" in w for w in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
