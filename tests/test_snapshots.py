"""Snapshots and field-by-field comparison, on responses shaped like GET /rest/api/3/issue/{key}."""

import copy
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.flows import snapshots  # noqa: E402
from jwi.core.adf import field_to_adf  # noqa: E402
from jwi.flows.snapshots import CHANGED, FORMATTING, NOT_TRACKED, SAME, VALUE, WORDS, compare, guard, managed_values  # noqa: E402
from jwi.core.store import Store  # noqa: E402

IDS = {"phase": "customfield_10050", "acceptance_criteria": "customfield_10053",
       "unit_integration_test_specifications": "customfield_10055"}
PHASE, AC, TESTS = IDS["phase"], IDS["acceptance_criteria"], IDS["unit_integration_test_specifications"]
SPEC = "| # | Scenario | Test |\n|---|---|---|\n| 1 | Null key | row dropped |\n| 2 | Range | value `200` **rejected** |"
GHERKIN = "Feature: x\n\n  Scenario: y\n    Given a\n    Then b"


def issue(**over):
    """A GET /issue response: the managed fields, plus a lot that is not ours."""
    fields = {
        "summary": "Add Range Check",
        "description": field_to_adf("As a developer, I want x, so that y.", "text"),
        "parent": {"id": "10000", "key": "TRASH-10", "fields": {"summary": "The Epic"}},
        PHASE: "Phase 1",
        AC: field_to_adf(GHERKIN, "gherkin"),
        TESTS: field_to_adf(SPEC, "markdown-rendered"),
        # not managed: none of these may ever look like drift
        "comment": {"comments": [], "total": 0},
        "labels": [],
        "status": {"name": "To Do"},
        "assignee": None,
        "updated": "2026-10-04T12:00:00.000+0000",
        "customfield_99999": "someone else's field",
        "issuelinks": [],
        "watches": {"watchCount": 1},
    }
    fields.update(over)
    return {"id": "10051", "key": "TRASH-12", "fields": fields}


class Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 4, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


class SnapshotCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "w.db", clock=Clock())

    def baseline(self, **over):
        return snapshots.record(self.store, issue(**over), IDS, "created")

    def check(self, current, only=None):
        return snapshots.check(self.store, current, IDS, only)


class WhatIsManaged(unittest.TestCase):
    def test_summary_description_parent_and_the_configured_custom_fields(self):
        values = managed_values(issue(), IDS)
        self.assertEqual(sorted(values), sorted(["summary", "description", "parent", PHASE, AC, TESTS]))

    def test_the_parent_is_recorded_as_its_key(self):
        self.assertEqual(managed_values(issue(), IDS)["parent"], "TRASH-10")
        self.assertIsNone(managed_values(issue(parent=None), IDS)["parent"])

    def test_nothing_out_of_scope_is_picked_up(self):
        values = managed_values(issue(), IDS)
        for other in ("comment", "labels", "status", "assignee", "updated", "customfield_99999", "issuelinks", "watches"):
            self.assertNotIn(other, values)

    def test_values_are_exactly_what_jira_returned(self):
        current = issue()
        values = managed_values(current, IDS)
        self.assertEqual(values["description"], current["fields"]["description"])
        self.assertEqual(values[TESTS], current["fields"][TESTS])

    def test_a_configured_field_jira_leaves_out_is_none(self):
        current = issue()
        del current["fields"][PHASE]
        self.assertIsNone(managed_values(current, IDS)[PHASE])

    def test_ids_may_be_given_as_a_mapping_or_a_list(self):
        self.assertEqual(managed_values(issue(), IDS), managed_values(issue(), list(IDS.values())))

    def test_the_response_is_not_changed(self):
        current = issue()
        snapshot = copy.deepcopy(current)
        managed_values(current, IDS)
        self.assertEqual(current, snapshot)


class WhatDoesNotLookLikeDrift(SnapshotCase):
    """The reason for storing field by field: only the fields that matter are compared."""

    def test_an_unchanged_issue_has_no_changes(self):
        self.baseline()
        result = self.check(issue())
        self.assertTrue(result.has_baseline)
        self.assertFalse(result.drifted)
        self.assertTrue(all(f.status == SAME for f in result.fields))

    def test_comments_labels_status_and_assignee_changing_is_not_drift(self):
        self.baseline()
        noisy = issue(comment={"comments": [{"body": "looks good"}], "total": 1}, labels=["urgent"],
                      status={"name": "In Progress"}, assignee={"displayName": "Someone"},
                      updated="2026-10-05T09:30:00.000+0000", watches={"watchCount": 7})
        self.assertFalse(self.check(noisy).drifted)

    def test_a_field_added_to_jira_that_is_out_of_scope_is_ignored(self):
        self.baseline()
        self.assertFalse(self.check(issue(customfield_12345="a brand new field")).drifted)

    def test_a_person_adding_a_link_is_not_an_edit_of_what_we_wrote(self):
        self.baseline()
        self.assertFalse(self.check(issue(issuelinks=[{"type": {"name": "Relates"}}])).drifted)


class WhatIsDrift(SnapshotCase):
    def changes_of(self, **over):
        self.baseline()
        return {c.field_id: c for c in self.check(issue(**over)).changes}

    def test_a_reworded_summary_is_that_field_only(self):
        changes = self.changes_of(summary="Add Range Validation")
        self.assertEqual(list(changes), ["summary"])
        self.assertEqual((changes["summary"].before, changes["summary"].after), ("Add Range Check", "Add Range Validation"))
        self.assertEqual(changes["summary"].kind, VALUE)

    def test_one_changed_word_in_the_description_is_words(self):
        changes = self.changes_of(description=field_to_adf("As a developer, I want z, so that y.", "text"))
        self.assertEqual(list(changes), ["description"])
        self.assertEqual(changes["description"].kind, WORDS)

    def test_the_same_words_made_bold_is_formatting_only(self):
        bold = field_to_adf("As a developer, I want x, so that y.", "text")
        bold["content"][0]["content"][0]["marks"] = [{"type": "strong"}]
        changes = self.changes_of(description=bold)
        self.assertEqual(list(changes), ["description"])
        self.assertEqual(changes["description"].kind, FORMATTING)

    def test_one_changed_cell_in_the_table_is_words(self):
        changes = self.changes_of(**{TESTS: field_to_adf(SPEC.replace("row dropped", "row kept"), "markdown-rendered")})
        self.assertEqual(list(changes), [TESTS])
        self.assertEqual(changes[TESTS].kind, WORDS)

    def test_the_gherkin_field(self):
        changes = self.changes_of(**{AC: field_to_adf(GHERKIN.replace("Given a", "Given z"), "gherkin")})
        self.assertEqual((list(changes), changes[AC].kind), ([AC], WORDS))

    def test_a_custom_text_field(self):
        changes = self.changes_of(**{PHASE: "Phase 2"})
        self.assertEqual((list(changes), changes[PHASE].kind), ([PHASE], VALUE))

    def test_the_parent_changing(self):
        changes = self.changes_of(parent={"id": "10001", "key": "TRASH-11"})
        self.assertEqual((changes["parent"].before, changes["parent"].after), ("TRASH-10", "TRASH-11"))

    def test_several_fields_are_each_reported(self):
        changes = self.changes_of(summary="x", **{PHASE: "Phase 3"})
        self.assertEqual(sorted(changes), sorted(["summary", PHASE]))

    def test_someone_filling_in_an_empty_field_is_a_change(self):
        self.baseline(**{PHASE: None, AC: None})
        changes = {c.field_id: c for c in self.check(issue(**{PHASE: "Phase 9"})).changes}
        self.assertEqual((changes[PHASE].before, changes[PHASE].after, changes[PHASE].kind), (None, "Phase 9", VALUE))
        filled = field_to_adf(GHERKIN, "gherkin")
        changes = {c.field_id: c for c in self.check(issue(**{PHASE: None, AC: filled})).changes}
        self.assertEqual((changes[AC].before, changes[AC].kind), (None, WORDS))  # a rich field filled in: words appeared

    def test_someone_emptying_a_field_is_a_change(self):
        changes = self.changes_of(**{PHASE: None, AC: None})
        self.assertEqual((changes[PHASE].after, changes[PHASE].kind), (None, VALUE))
        self.assertEqual((changes[AC].after, changes[AC].kind), (None, WORDS))

    def test_a_plain_value_never_claims_formatting_only(self):
        self.assertEqual(snapshots._kind("Phase 1", "Phase 1 "), VALUE)
        self.assertEqual(snapshots._kind("TRASH-10", "TRASH-11"), VALUE)
        self.assertEqual(snapshots._kind(3, 4), VALUE)

    def test_the_order_of_keys_inside_the_adf_makes_no_difference(self):
        self.baseline()
        reordered = issue()
        node = reordered["fields"]["description"]
        reordered["fields"]["description"] = {k: node[k] for k in reversed(list(node))}
        self.assertFalse(self.check(reordered).drifted)

    def test_changes_carry_what_was_recorded_and_what_is_there_now(self):
        self.baseline()
        edited = field_to_adf("completely different", "text")
        (change,) = self.check(issue(description=edited)).changes
        self.assertEqual(change.after, edited)
        self.assertEqual(change.before, issue()["fields"]["description"])


class OnlyTheFieldsAboutToBeOverwritten(SnapshotCase):
    def test_a_change_elsewhere_does_not_count(self):
        self.baseline()
        current = issue(**{PHASE: "Phase 2"})  # someone edited Phase; we are about to rewrite the description
        self.assertFalse(self.check(current, only=["description"]).drifted)
        self.assertTrue(self.check(current, only=["description", PHASE]).drifted)
        self.assertTrue(self.check(current).drifted)

    def test_a_change_in_the_field_we_will_overwrite_does_count(self):
        self.baseline()
        current = issue(description=field_to_adf("someone rewrote this", "text"))
        result = self.check(current, only=["description"])
        self.assertEqual([c.field_id for c in result.changes], ["description"])
        self.assertEqual([f.field_id for f in result.fields], ["description"])

    def test_unknown_field_names_in_only_are_ignored(self):
        self.baseline()
        self.assertEqual(self.check(issue(), only=["nope"]).fields, [])


class NotTrackedYet(SnapshotCase):
    def test_no_baseline_at_all_is_not_drift(self):
        result = self.check(issue())
        self.assertFalse(result.has_baseline)
        self.assertFalse(result.drifted)
        self.assertTrue(all(f.status == NOT_TRACKED for f in result.fields))

    def test_a_field_added_to_the_config_later_has_no_record_so_it_is_not_drift(self):
        self.baseline()  # recorded with the three custom fields in IDS
        wider = {**IDS, "implementation_prompt": "customfield_10047"}
        current = issue(customfield_10047=field_to_adf("You are", "markdown"))
        result = snapshots.check(self.store, current, wider)
        self.assertFalse(result.drifted)
        self.assertEqual(result.get("customfield_10047").status, NOT_TRACKED)
        self.assertEqual(result.get("summary").status, SAME)

    def test_a_field_removed_from_the_config_is_simply_not_compared(self):
        self.baseline()
        narrower = {"phase": PHASE}
        result = snapshots.check(self.store, issue(**{AC: field_to_adf("changed entirely", "gherkin")}), narrower)
        self.assertFalse(result.drifted)
        self.assertNotIn(AC, [f.field_id for f in result.fields])


class TheOverwriteGuard(SnapshotCase):
    def test_nothing_changed_nothing_blocked_nothing_recorded(self):
        self.baseline()
        g = guard(self.store, issue(), IDS, only=["description"])
        self.assertFalse(g.blocked)
        self.assertIsNone(g.observed)
        self.assertEqual(len(self.store.snapshot_history("10051")), 1)

    def test_no_baseline_blocks_nothing_and_records_nothing(self):
        g = guard(self.store, issue(), IDS)
        self.assertFalse(g.blocked)
        self.assertEqual(self.store.snapshot_history("10051"), [])

    def test_a_change_blocks_and_first_records_what_jira_holds_as_observed(self):
        created = self.baseline()
        edited = issue(description=field_to_adf("a person rewrote the description", "text"))
        g = guard(self.store, edited, IDS, only=["description"])
        self.assertTrue(g.blocked)
        self.assertEqual([c.field_id for c in g.comparison.changes], ["description"])
        self.assertEqual(g.observed.event, "observed")
        history = self.store.snapshot_history("10051")
        self.assertEqual([s.event for s in history], ["created", "observed"])
        self.assertEqual(history[0].uid, created.uid)  # the original record is untouched
        self.assertEqual(g.observed.fields["description"].value, edited["fields"]["description"])  # the person's edit is on record

    def test_the_observed_snapshot_holds_every_managed_field_not_just_the_one_that_changed(self):
        self.baseline()
        g = guard(self.store, issue(summary="changed"), IDS, only=["summary"])
        self.assertEqual(set(g.observed.fields), set(managed_values(issue(), IDS)))

    def test_after_the_write_a_new_updated_snapshot_becomes_the_baseline(self):
        self.baseline()
        edited = issue(description=field_to_adf("a person rewrote the description", "text"))
        guard(self.store, edited, IDS, only=["description"])  # blocked; the person's edit is observed
        ours = issue(description=field_to_adf("our fix-up text", "text"))  # what Jira holds after our PUT
        snapshots.record(self.store, ours, IDS, "updated")
        history = self.store.snapshot_history("10051")
        self.assertEqual([s.event for s in history], ["created", "observed", "updated"])
        self.assertFalse(snapshots.check(self.store, ours, IDS).drifted)  # and Jira now matches the new baseline

    def test_a_retry_after_a_blocked_attempt_is_blocked_again_not_waved_through(self):
        """The observed snapshot records a person's edit; it must never become the baseline for the next write."""
        self.baseline()
        edited = issue(description=field_to_adf("a person rewrote the description", "text"))
        first = guard(self.store, edited, IDS, only=["description"])
        second = guard(self.store, edited, IDS, only=["description"])  # the user pressed the button again
        self.assertTrue(first.blocked)
        self.assertTrue(second.blocked)
        self.assertEqual([c.field_id for c in second.comparison.changes], ["description"])

    def test_the_same_observation_is_not_recorded_twice(self):
        self.baseline()
        edited = issue(description=field_to_adf("a person rewrote the description", "text"))
        a = guard(self.store, edited, IDS, only=["description"])
        b = guard(self.store, edited, IDS, only=["description"])
        self.assertEqual(a.observed.uid, b.observed.uid)
        self.assertEqual([s.event for s in self.store.snapshot_history("10051")], ["created", "observed"])

    def test_a_further_edit_is_a_new_observation(self):
        self.baseline()
        guard(self.store, issue(summary="first edit"), IDS, only=["summary"])
        guard(self.store, issue(summary="second edit"), IDS, only=["summary"])
        self.assertEqual([s.event for s in self.store.snapshot_history("10051")], ["created", "observed", "observed"])

    def test_the_baseline_is_our_last_write_even_when_observations_are_newer(self):
        created = self.baseline()
        guard(self.store, issue(summary="a person's edit"), IDS, only=["summary"])
        result = self.check(issue(summary="a person's edit"))
        self.assertEqual(result.baseline.uid, created.uid)
        self.assertEqual([c.field_id for c in result.changes], ["summary"])  # still different from what we wrote

    def test_only_observations_means_no_baseline(self):
        snapshots.record(self.store, issue(), IDS, "observed")
        self.assertFalse(self.check(issue()).has_baseline)

    def test_a_change_outside_the_fields_we_overwrite_does_not_block(self):
        self.baseline()
        g = guard(self.store, issue(**{PHASE: "Phase 2"}), IDS, only=["description"])
        self.assertFalse(g.blocked)
        self.assertEqual(len(self.store.snapshot_history("10051")), 1)


class RecordAndCompareAreIndependentOfTheStore(unittest.TestCase):
    def test_compare_works_on_any_baseline(self):
        self.assertFalse(compare(None, {"summary": "x"}).has_baseline)

    def test_record_uses_the_issue_id_and_key_from_the_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "w.db")
            snap = snapshots.record(store, issue(), IDS, "created")
        self.assertEqual((snap.issue_id, snap.issue_key, snap.event), ("10051", "TRASH-12", "created"))


if __name__ == "__main__":
    unittest.main()
