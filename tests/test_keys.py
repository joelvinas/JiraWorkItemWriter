"""Proposed keys: recognising them, whole-token matching and replacement. No network."""

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.core import keys  # noqa: E402
from jwi.core.keys import KeyFormat, KeyToken, find_tokens, parse_key, references, render, render_value, unresolved  # noqa: E402

EPIC_01 = yaml.safe_load((ROOT / "samples" / "proj-epic-01.yaml").read_text(encoding="utf-8"))[0]
EXPORT = yaml.safe_load((ROOT / "samples" / "sample-export.yaml").read_text(encoding="utf-8"))


class Recognising(unittest.TestCase):
    def test_both_formats_for_epics_and_stories(self):
        cases = {
            "@@Epic-03@@": ("epic", (3,)),
            "PROJ-Epic-03": ("epic", (3,)),
            "@@Story-03-01@@": ("story", (3, 1)),
            "PROJ-Story-03-01": ("story", (3, 1)),
        }
        for text, (kind, numbers) in cases.items():
            (token,) = find_tokens(f"see {text} for details")
            self.assertEqual((token.kind, token.numbers, token.text), (kind, numbers, text), text)

    def test_every_spelling_of_one_key_is_the_same_key(self):
        spellings = ["@@Epic-3@@", "@@Epic-03@@", "@@Epic-003@@", "PROJ-Epic-3", "PROJ-Epic-03"]
        self.assertEqual({find_tokens(s)[0].canonical for s in spellings}, {"epic:3"})
        self.assertEqual({find_tokens(s)[0].canonical for s in ["@@Story-3-1@@", "PROJ-Story-03-01"]}, {"story:3:1"})

    def test_a_story_is_never_read_as_an_epic(self):
        (token,) = find_tokens("PROJ-Story-03-01")
        self.assertEqual(token.kind, "story")
        (token,) = find_tokens("@@Story-03-01@@")
        self.assertEqual(token.kind, "story")

    def test_the_epic_number_of_a_story_is_its_parent(self):
        self.assertEqual(find_tokens("@@Story-07-12@@")[0].epic_number, 7)

    def test_text_that_only_looks_similar_is_not_a_key(self):
        for text in ("TRASH-12", "PROJ-12", "PROJ-Epic", "PROJ-Epic-", "@@Epic@@", "@@Epic-@@", "@Epic-3@", "@@Epic-03@",
                     "proj-epic-03", "@@epic-03@@", "PROJ-Story-03", "@@Story-03@@", "ICE-TBD-4"):
            self.assertEqual(find_tokens(text), [], text)

    def test_tokens_are_found_in_order_with_repeats(self):
        text = "@@Epic-02@@ then PROJ-Epic-17, then @@Epic-02@@ again"
        self.assertEqual([t.text for t in find_tokens(text)], ["@@Epic-02@@", "PROJ-Epic-17", "@@Epic-02@@"])

    def test_empty_and_none(self):
        self.assertEqual(find_tokens(""), [])
        self.assertEqual(find_tokens(None), [])


class WholeTokensOnly(unittest.TestCase):
    """Epic 1 must never be found inside Epic 17 (or Story 3-1 inside 3-10)."""

    MAP = {"epic:1": "TRASH-1", "story:3:1": "TRASH-31"}

    def test_epic_1_is_not_found_inside_epic_17(self):
        for one, seventeen in (("@@Epic-1@@", "@@Epic-17@@"), ("PROJ-Epic-1", "PROJ-Epic-17")):
            self.assertEqual(render(f"{one} and {seventeen}", self.MAP), "TRASH-1 and " + seventeen, one)

    def test_epic_1_is_not_found_inside_epic_100_or_a_longer_word(self):
        self.assertEqual(render("PROJ-Epic-100 PROJ-Epic-1a PROJ-Epic-1-x", self.MAP), "PROJ-Epic-100 PROJ-Epic-1a PROJ-Epic-1-x")

    def test_story_3_1_is_not_found_inside_story_3_10(self):
        self.assertEqual(render("PROJ-Story-03-01 / PROJ-Story-03-010 / PROJ-Story-03-01x", self.MAP),
                         "TRASH-31 / PROJ-Story-03-010 / PROJ-Story-03-01x")

    def test_a_key_inside_another_word_is_left_alone(self):
        self.assertEqual(render("xPROJ-Epic-1 and _PROJ-Epic-1 and PROJ-Epic-1_", self.MAP), "xPROJ-Epic-1 and _PROJ-Epic-1 and PROJ-Epic-1_")

    def test_punctuation_around_a_key_is_fine(self):
        text = "(PROJ-Epic-1), PROJ-Epic-1. 'PROJ-Epic-1'; PROJ-Epic-1: [PROJ-Epic-1] `@@Epic-1@@` \"@@Epic-1@@\""
        self.assertEqual(render(text, self.MAP), "(TRASH-1), TRASH-1. 'TRASH-1'; TRASH-1: [TRASH-1] `TRASH-1` \"TRASH-1\"")

    def test_a_key_at_the_start_end_or_on_its_own_line(self):
        self.assertEqual(render("@@Epic-1@@", self.MAP), "TRASH-1")
        self.assertEqual(render("a\n@@Epic-1@@\nb", self.MAP), "a\nTRASH-1\nb")

    def test_adjacent_keys(self):
        self.assertEqual(render("@@Epic-1@@@@Epic-1@@", self.MAP), "TRASH-1TRASH-1")


class Replacing(unittest.TestCase):
    MAP = {"epic:2": "TRASH-13", "epic:3": "TRASH-14"}

    def test_known_keys_are_replaced_and_unknown_ones_left_exactly_as_written(self):
        text = "scrub (@@Epic-02@@, PROJ-Epic-03) and runtime (@@Epic-07@@)"
        self.assertEqual(render(text, self.MAP), "scrub (TRASH-13, TRASH-14) and runtime (@@Epic-07@@)")

    def test_a_map_built_from_one_format_resolves_the_other(self):
        self.assertEqual(render("PROJ-Epic-02 and @@Epic-2@@", self.MAP), "TRASH-13 and TRASH-13")

    def test_real_jira_keys_in_the_text_are_untouched(self):
        self.assertEqual(render("already TRASH-13 and @@Epic-03@@", self.MAP), "already TRASH-13 and TRASH-14")

    def test_rendering_twice_changes_nothing_more(self):
        once = render("@@Epic-02@@ @@Epic-09@@", self.MAP)
        self.assertEqual(render(once, self.MAP), once)

    def test_nothing_to_do(self):
        self.assertEqual(render("plain text", self.MAP), "plain text")
        self.assertEqual(render("@@Epic-02@@", {}), "@@Epic-02@@")
        self.assertEqual(render("", self.MAP), "")
        self.assertIsNone(render(None, self.MAP))

    def test_nested_values_are_rendered_without_changing_the_input(self):
        original = {"a": "@@Epic-02@@", "b": ["x @@Epic-03@@", {"c": "PROJ-Epic-02"}], "n": 5, "none": None, "t": True}
        snapshot = repr(original)
        out = render_value(original, self.MAP)
        self.assertEqual(out, {"a": "TRASH-13", "b": ["x TRASH-14", {"c": "TRASH-13"}], "n": 5, "none": None, "t": True})
        self.assertEqual(repr(original), snapshot)

    def test_the_real_epic_text(self):
        """Epic-01's description cites 02-07, 17 and 18. With 02 and 03 created, only those two change."""
        rendered = render(EPIC_01["description"], {"epic:2": "TRASH-13", "epic:3": "TRASH-14"})
        self.assertIn("(TRASH-13, TRASH-14)", rendered)
        self.assertIn("(PROJ-Epic-04, PROJ-Epic-05)", rendered)
        self.assertIn("(PROJ-Epic-17 and PROJ-Epic-18", rendered)
        self.assertNotIn("PROJ-Epic-02", rendered)


class WhatIsLeftOrReferenced(unittest.TestCase):
    def test_references_are_canonical_first_seen_and_without_repeats(self):
        value = {"d": "see PROJ-Epic-17 and @@Epic-02@@", "e": ["@@Epic-17@@", "PROJ-Epic-02"]}
        self.assertEqual(references(value), ["epic:17", "epic:2"])

    def test_the_real_epic_references_epics_2_to_7_17_and_18_in_its_text(self):
        self.assertEqual(references(EPIC_01["description"]), [f"epic:{n}" for n in (2, 3, 4, 5, 6, 7, 17, 18)])

    def test_a_whole_epic_also_counts_its_own_key(self):
        self.assertEqual(references(EPIC_01)[0], "epic:1")

    def test_unresolved_lists_what_has_no_real_key_as_written(self):
        value = "@@Epic-02@@, PROJ-Epic-03, @@Epic-07@@, @@Epic-07@@"
        self.assertEqual(unresolved(value, {"epic:2": "TRASH-13"}), ["PROJ-Epic-03", "@@Epic-07@@"])
        self.assertEqual(unresolved(value, {"epic:2": "TRASH-13", "epic:3": "T-3", "epic:7": "T-7"}), [])

    def test_unresolved_without_a_map_lists_everything(self):
        self.assertEqual(unresolved(EXPORT["description"]), ["@@Epic-04@@", "@@Epic-05@@", "@@Epic-06@@", "@@Epic-07@@", "@@Epic-17@@", "@@Epic-18@@"])

    def test_the_exported_sample_has_real_keys_for_epics_already_created(self):
        self.assertIn("TRASH-13", EXPORT["description"])
        self.assertNotIn("@@Epic-02@@", EXPORT["description"])
        self.assertEqual(find_tokens(EXPORT["key"]), [])  # its key is a real Jira key, not a proposed one


class ParsingAKey(unittest.TestCase):
    def test_a_key_on_its_own(self):
        token = parse_key("@@Epic-03@@")
        self.assertEqual((token.kind, token.canonical), ("epic", "epic:3"))
        self.assertEqual(parse_key("  PROJ-Story-03-01 \n").canonical, "story:3:1")

    def test_anything_else_is_not_a_key(self):
        for value in ("TRASH-12", "", "  ", "see @@Epic-03@@", "@@Epic-03@@ extra", "@@Epic-03@@ @@Epic-04@@", None, 3, ["@@Epic-03@@"]):
            self.assertIsNone(parse_key(value), repr(value))

    def test_keytoken_is_hashable_and_comparable(self):
        self.assertEqual(KeyToken("epic", (3,), "@@Epic-03@@"), KeyToken("epic", (3,), "@@Epic-03@@"))
        self.assertEqual(len({KeyToken("epic", (3,), "a"), KeyToken("epic", (3,), "a")}), 1)


class FormatsAreDefinedInOnePlace(unittest.TestCase):
    def test_changing_formats_changes_what_every_function_recognises(self):
        other = KeyFormat("other", epic=re.compile(r"EPIC<(?P<e>\d+)>"), story=re.compile(r"STORY<(?P<e>\d+)\.(?P<n>\d+)>"))
        with mock.patch.object(keys, "FORMATS", (other,)):
            self.assertEqual(find_tokens("EPIC<3> STORY<3.1> @@Epic-03@@ PROJ-Epic-03"),
                             [KeyToken("epic", (3,), "EPIC<3>"), KeyToken("story", (3, 1), "STORY<3.1>")])
            self.assertEqual(render("EPIC<3>", {"epic:3": "TRASH-3"}), "TRASH-3")
            self.assertEqual(parse_key("STORY<3.1>").canonical, "story:3:1")
            self.assertEqual(unresolved("EPIC<9>"), ["EPIC<9>"])

    def test_the_shipped_formats_are_the_current_one_and_the_legacy_one(self):
        self.assertEqual([f.name for f in keys.FORMATS], ["current", "legacy"])


if __name__ == "__main__":
    unittest.main()
