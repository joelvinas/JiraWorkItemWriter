"""Reading Epic and Story files: shapes, key rules, level checks. No network."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.flows.intake import IntakeError, check_story_set, detect_level, parse_epics, parse_story_file  # noqa: E402
from jwi.access.jira_payload import StoryFileError  # noqa: E402

EPIC_01 = (ROOT / "samples" / "proj-epic-01.yaml").read_text(encoding="utf-8")
EXPORT = (ROOT / "samples" / "sample-export.yaml").read_text(encoding="utf-8")


def epic(n, summary=None, **extra):
    """The YAML of one Epic list item, indented for an `epics:` list."""
    fields = {"key": f'"@@Epic-{n:02d}@@"', "summary": f'"{summary or f"Epic {n} title"}"', "description": '"Text."',
              "phase": '"Phase 1"', "document_section_reference": '"§1"', "relative_complexity_note": '"Note."'}
    if "summary_raw" in extra:  # a raw YAML value, for cases like an empty summary
        fields["summary"] = extra.pop("summary_raw")
    fields.update({k: v for k, v in extra.items()})
    lines = [f"  - {k}: {v}" if i == 0 else f"    {k}: {v}" for i, (k, v) in enumerate(f for f in fields.items() if f[1] is not None)]
    return "\n".join(lines)


def epics_file(*items):
    return "epics:\n" + "\n".join(items) + "\n"


def story(key="@@Story-03-01@@", parent="TRASH-14", **over):
    fields = {"key": None if key is None else f'"{key}"', "parent": None if parent is None else f'"{parent}"',
              "summary": '"Add Range Check"',
              "description": '"As a developer, I want x, so that y."', "acceptance_criteria": '"Feature: x"',
              "dependencies": "[]", "technical_architectural_guardrails": '"- g"',
              "unit_integration_test_specifications": '"| a |"', "implementation_prompt": '"You are"'}
    fields.update(over)
    return "jira_fields:\n" + "\n".join(f"  {k}: {v}" for k, v in fields.items() if v is not None) + "\n"


class EpicShapes(unittest.TestCase):
    def test_a_list_of_epics_the_shape_of_the_sample(self):
        parsed = parse_epics(EPIC_01)
        self.assertEqual(parsed.shape, "list")
        (e,) = parsed.epics
        self.assertEqual((e.proposed, e.canonical, e.jira_key, e.jira_id), ("PROJ-Epic-01", "epic:1", None, None))
        self.assertIn("Platform Foundation", e.summary)
        self.assertEqual(e.warnings, [])
        self.assertEqual(parsed.all_warnings(), [])  # one Epic citing others is normal

    def test_an_epics_mapping(self):
        parsed = parse_epics(epics_file(epic(1), epic(2), epic(3)))
        self.assertEqual(parsed.shape, "epics")
        self.assertEqual([e.canonical for e in parsed.epics], ["epic:1", "epic:2", "epic:3"])
        self.assertEqual([e.index for e in parsed.epics], [0, 1, 2])

    def test_a_single_bare_epic(self):
        text = "key: '@@Epic-05@@'\nsummary: Five\ndescription: d\nphase: p\ndocument_section_reference: s\nrelative_complexity_note: n\n"
        parsed = parse_epics(text)
        self.assertEqual((parsed.shape, parsed.epics[0].canonical), ("single", "epic:5"))

    def test_an_exported_epic_carries_the_real_key_and_remembers_the_proposed_one(self):
        parsed = parse_epics(EXPORT)
        e = parsed.epics[0]
        self.assertEqual(parsed.shape, "single")
        self.assertEqual((e.jira_key, e.jira_id, e.proposed, e.canonical), ("TRASH-12", "10051", "@@Epic-01@@", "epic:1"))
        self.assertEqual(e.warnings, [])

    def test_the_whole_mapping_is_kept_in_file_order(self):
        e = parse_epics(EXPORT).epics[0]
        self.assertEqual(list(e.data)[:4], ["key", "proposed_key", "jira_id", "summary"])

    def test_yaml_fence_and_bom_are_tolerated(self):
        text = "﻿```yaml\n" + epics_file(epic(1)) + "```\n"
        self.assertEqual(len(parse_epics(text).epics), 1)

    def test_a_yaml_error_says_where(self):
        with self.assertRaises(StoryFileError) as cm:
            parse_epics("epics:\n  - key: [oops\n")
        self.assertIn("line", str(cm.exception))


class EpicRules(unittest.TestCase):
    def problems(self, text):
        with self.assertRaises(IntakeError) as cm:
            parse_epics(text)
        return str(cm.exception)

    def test_every_problem_is_reported_together(self):
        text = epics_file(epic(1, key=None), epic(2, key='"Foundation"'), epic(3, summary_raw='""'), "  - just a string")
        message = self.problems(text)
        self.assertIn("Epic 1", message)
        self.assertIn("has no key", message)
        self.assertIn("'Foundation' is not a proposed Epic key", message)
        self.assertIn("has no summary", message)
        self.assertIn("must be a mapping", message)

    def test_duplicate_keys_name_both_epics(self):
        message = self.problems(epics_file(epic(1, summary="First"), epic(1, summary="Second")))
        self.assertIn("uses the same key as", message)
        self.assertIn("First", message)
        self.assertIn("Second", message)

    def test_spellings_of_one_key_still_count_as_duplicates(self):
        message = self.problems(epics_file(epic(3, key='"PROJ-Epic-03"'), epic(4, key='"@@Epic-3@@"')))
        self.assertIn("same key", message)

    def test_a_story_key_is_not_an_epic_key(self):
        self.assertIn("Story key, not an Epic key", self.problems(epics_file(epic(1, key='"@@Story-01-01@@"'))))

    def test_a_real_jira_key_needs_its_proposed_key(self):
        self.assertIn("no proposed_key", self.problems("key: TRASH-12\nsummary: x\n"))
        self.assertIn("no proposed_key", self.problems(epics_file(epic(2, key='"TRASH-9"'))))
        self.assertIn("different proposed_key", self.problems("key: '@@Epic-01@@'\nproposed_key: '@@Epic-02@@'\nsummary: x\n"))

    def test_fields_must_be_text(self):
        message = self.problems(epics_file(epic(1, phase="1")))
        self.assertIn("phase must be text", message)

    def test_empty_and_wrong_shapes(self):
        self.assertIn("no Epics", self.problems("epics: []\n"))
        self.assertIn("must be a list", self.problems("epics: nope\n"))
        self.assertIn("none of those", self.problems("a: 1\n"))
        self.assertIn("none of those", self.problems("just text\n"))

    def test_missing_optional_fields_are_warnings_naming_the_field(self):
        parsed = parse_epics(epics_file(epic(1, relative_complexity_note=None)))
        self.assertEqual(parsed.epics[0].warnings, ["relative_complexity_note is missing, so that field is left empty in Jira"])
        self.assertTrue(parsed.all_warnings()[0].startswith('@@Epic-01@@ "Epic 1 title": relative_complexity_note'))

    def test_unknown_keys_are_warned_about_not_dropped(self):
        parsed = parse_epics(epics_file(epic(1, owner='"Joel"')))
        self.assertIn("owner", parsed.epics[0].warnings[0])
        self.assertEqual(parsed.epics[0].data["owner"], "Joel")

    def test_a_non_numeric_jira_id_is_a_warning(self):
        parsed = parse_epics("key: TRASH-12\nproposed_key: '@@Epic-01@@'\njira_id: abc\nsummary: x\n")
        self.assertTrue(any("jira_id" in w for w in parsed.epics[0].warnings))


class EpicCrossChecks(unittest.TestCase):
    def test_numbering_out_of_order_or_with_gaps_is_a_warning(self):
        parsed = parse_epics(epics_file(epic(1), epic(3)))
        self.assertTrue(any("not numbered 01 to 02" in w for w in parsed.warnings))
        self.assertEqual(parse_epics(epics_file(epic(1), epic(2))).warnings, [])

    def test_a_reference_to_an_epic_that_is_not_in_a_multi_epic_file_is_warned(self):
        parsed = parse_epics(epics_file(epic(1, description='"Deferred to @@Epic-07@@ and @@Epic-02@@."'), epic(2)))
        self.assertEqual(parsed.epics[0].warnings, ["refers to @@Epic-07@@, which is not in this file"])
        self.assertEqual(parsed.epics[1].warnings, [])

    def test_references_across_formats_resolve_inside_the_file(self):
        parsed = parse_epics(epics_file(epic(1, description='"See PROJ-Epic-02."'), epic(2)))
        self.assertEqual(parsed.epics[0].warnings, [])

    def test_a_single_epic_is_not_warned_about_references_it_cannot_resolve(self):
        self.assertEqual(parse_epics(EXPORT).all_warnings(), [])  # the export cites later Epics on purpose

    def test_an_epics_own_key_is_not_a_reference(self):
        self.assertEqual(parse_epics(epics_file(epic(1), epic(2))).all_warnings(), [])


class LevelChecks(unittest.TestCase):
    def test_detecting_the_level(self):
        self.assertEqual(detect_level(EPIC_01), "epic")
        self.assertEqual(detect_level(EXPORT), "epic")
        self.assertEqual(detect_level(epics_file(epic(1))), "epic")
        self.assertEqual(detect_level(story()), "story")
        self.assertEqual(detect_level("key: '@@Story-03-01@@'\nsummary: x\n"), "story")  # a flat story is still a story
        self.assertIsNone(detect_level("a: 1\n"))
        self.assertIsNone(detect_level("just text"))

    def test_a_story_file_given_at_epic_level(self):
        with self.assertRaises(IntakeError) as cm:
            parse_epics(story())
        self.assertIn("story file", str(cm.exception))
        self.assertIn("Story level", str(cm.exception))

    def test_an_epic_file_given_at_story_level(self):
        for text in (epics_file(epic(1)), EPIC_01):
            with self.assertRaises(IntakeError) as cm:
                parse_story_file(text)
            self.assertIn("Epic file", str(cm.exception))
            self.assertIn("Epic level", str(cm.exception))

    def test_a_story_without_the_jira_fields_heading(self):
        with self.assertRaises(IntakeError) as cm:
            parse_story_file("key: '@@Story-03-01@@'\nsummary: x\n")
        self.assertIn("jira_fields", str(cm.exception))
        self.assertIn("missing the jira_fields", str(cm.exception))


class StoryFiles(unittest.TestCase):
    def problems(self, text):
        with self.assertRaises(IntakeError) as cm:
            parse_story_file(text)
        return str(cm.exception)

    def test_a_good_story(self):
        s = parse_story_file(story())
        self.assertEqual((s.proposed, s.canonical, s.epic_number, s.parent, s.parent_jira_key, s.parent_token),
                         ("@@Story-03-01@@", "story:3:1", 3, "TRASH-14", "TRASH-14", None))
        self.assertEqual(s.warnings, [])
        self.assertEqual(s.dependencies, [])
        self.assertEqual(s.parent_id, "TRASH-14")

    def test_the_legacy_key_format_is_accepted(self):
        s = parse_story_file(story(key="PROJ-Story-03-01", parent="PROJ-Epic-03"))
        self.assertEqual((s.canonical, s.parent_token.canonical, s.parent_id), ("story:3:1", "epic:3", "epic:3"))

    def test_the_parent_may_be_a_real_key_or_a_proposed_epic_key(self):
        self.assertEqual(parse_story_file(story(parent="@@Epic-03@@")).parent_token.canonical, "epic:3")
        self.assertEqual(parse_story_file(story(parent="TRASH-14")).parent_jira_key, "TRASH-14")

    def test_a_missing_or_bad_key_and_parent(self):
        self.assertIn("has no key", self.problems(story(key=None)))
        self.assertIn("not a proposed Story key", self.problems(story(key="TRASH-12")))
        self.assertIn("not a proposed Story key", self.problems(story(key="@@Epic-03@@")))
        self.assertIn("has no parent", self.problems(story(parent=None)))
        self.assertIn("neither a Jira key", self.problems(story(parent="the scrub epic")))
        self.assertIn("neither a Jira key", self.problems(story(parent="@@Story-03-01@@")))

    def test_the_parent_epic_number_must_match_the_stories_epic_number(self):
        message = self.problems(story(key="@@Story-03-01@@", parent="@@Epic-05@@"))
        self.assertIn("Epic 5", message)
        self.assertIn("Epic 3", message)

    def test_a_missing_summary_and_non_text_fields(self):
        self.assertIn("no summary", self.problems(story(summary=None)))
        self.assertIn("must be text", self.problems(story(acceptance_criteria="[a, b]")))

    def test_missing_expected_fields_are_warnings_and_unknown_keys_are_noted(self):
        s = parse_story_file(story(implementation_prompt=None, extra_field="'x'"))
        self.assertTrue(any("implementation_prompt is missing" in w for w in s.warnings))
        self.assertTrue(any("extra_field" in w for w in s.warnings))

    def test_a_long_summary_is_a_warning(self):
        s = parse_story_file(story(summary='"A summary that is far too long to make a clean branch name"'))
        self.assertTrue(any("longer than 30" in w for w in s.warnings))

    def test_a_missing_dependencies_key_is_a_warning(self):
        s = parse_story_file(story(dependencies=None))
        self.assertTrue(any("dependencies is missing" in w for w in s.warnings))


class Dependencies(unittest.TestCase):
    def deps(self, entries, key="@@Story-03-02@@"):
        text = story(key=key, dependencies="\n" + "\n".join(entries))
        return parse_story_file(text)

    def entry(self, inward="@@Story-03-02@@", outward="@@Story-03-01@@", link="Blocks"):
        return (f'    - link_type: "{link}"\n      inward_issue: "{inward}"\n      outward_issue: "{outward}"')

    def test_a_dependency_on_a_sibling_story(self):
        s = self.deps([self.entry()])
        (d,) = s.dependencies
        self.assertEqual((d.link_type, d.inward_token.canonical, d.outward_token.canonical), ("Blocks", "story:3:2", "story:3:1"))
        self.assertEqual(s.warnings, [])

    def test_the_story_may_be_either_end(self):
        self.assertEqual(self.deps([self.entry(inward="@@Story-03-01@@", outward="@@Story-03-02@@")]).warnings, [])

    def test_a_dependency_that_does_not_involve_this_story_is_warned(self):
        s = self.deps([self.entry(inward="@@Story-03-04@@", outward="@@Story-03-05@@")])
        self.assertTrue(any("does not involve this story" in w for w in s.warnings))

    def test_cross_epic_dependencies_are_refused(self):
        with self.assertRaises(IntakeError) as cm:
            self.deps([self.entry(outward="@@Story-04-01@@")])
        self.assertIn("belongs to Epic 4, not Epic 3", str(cm.exception))

    def test_only_proposed_story_keys_are_allowed(self):
        with self.assertRaises(IntakeError) as cm:
            self.deps([self.entry(outward="TRASH-5")])
        self.assertIn("proposed Story key", str(cm.exception))

    def test_incomplete_and_malformed_entries(self):
        for entries, fragment in (
            (['    - link_type: "Blocks"'], "missing inward_issue, outward_issue"),
            (["    - just text"], "must be a mapping"),
        ):
            with self.assertRaises(IntakeError) as cm:
                self.deps(entries)
            self.assertIn(fragment, str(cm.exception))
        with self.assertRaises(IntakeError) as cm:
            parse_story_file(story(dependencies="not a list"))
        self.assertIn("must be a list", str(cm.exception))

    def test_legacy_story_keys_in_dependencies(self):
        s = self.deps([self.entry(inward="PROJ-Story-03-02", outward="PROJ-Story-03-01")])
        self.assertEqual(len(s.dependencies), 1)


class StorySets(unittest.TestCase):
    def one(self, key, parent="TRASH-14", deps=None):
        text = story(key=key, parent=parent, dependencies=deps) if deps else story(key=key, parent=parent)
        return parse_story_file(text)

    def test_a_consistent_set_has_no_warnings(self):
        self.assertEqual(check_story_set([self.one("@@Story-03-01@@"), self.one("@@Story-03-02@@")]), [])

    def test_duplicate_keys_conflict(self):
        with self.assertRaises(IntakeError) as cm:
            check_story_set([self.one("@@Story-03-01@@"), self.one("PROJ-Story-03-01")])
        self.assertIn("same key", str(cm.exception))

    def test_stories_of_different_epics_or_parents_conflict(self):
        with self.assertRaises(IntakeError) as cm:
            check_story_set([self.one("@@Story-03-01@@"), self.one("@@Story-04-01@@", parent="TRASH-15")])
        self.assertIn("different Epics", str(cm.exception))
        self.assertIn("different parents", str(cm.exception))

    def test_a_dependency_on_a_story_outside_the_set_is_a_warning_not_an_error(self):
        deps = '\n    - link_type: "Blocks"\n      inward_issue: "@@Story-03-01@@"\n      outward_issue: "@@Story-03-09@@"'
        warnings = check_story_set([self.one("@@Story-03-01@@", deps=deps)])
        self.assertEqual(len(warnings), 1)
        self.assertIn("@@Story-03-09@@", warnings[0])
        self.assertIn("will wait", warnings[0])


if __name__ == "__main__":
    unittest.main()
