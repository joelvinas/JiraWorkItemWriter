"""Matching Epics in a file with Epics Jira already has, and deciding what to do with them. No network."""

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jwi.flows import reconcile  # noqa: E402
from jwi.core.adf import adf_to_text, field_to_adf, find_nodes  # noqa: E402
from jwi.flows.reconcile import DIFFERENT, FORMATTING, REFERENCES, SAME, adopt_matches, classify, decline, merge  # noqa: E402
from jwi.core.store import Ops, StoreError  # noqa: E402
from test_epic_flow import FlowCase, epic_dict, file_of  # noqa: E402


def bold_first_words(text, words=2):
    """The same text, with the first words in bold: what a person tidying the formatting would leave."""
    doc = field_to_adf(text, "text")
    first = doc["content"][0]["content"][0]
    head, _, rest = first["text"].partition(" ")
    first["text"] = first["text"]
    parts = first["text"].split(" ")
    doc["content"][0]["content"][:1] = [
        {"type": "text", "text": " ".join(parts[:words]), "marks": [{"type": "strong"}]},
        {"type": "text", "text": " " + " ".join(parts[words:])},
    ]
    return doc


E1 = "Needs @@Epic-02@@ and @@Epic-05@@ to be ready."
E2 = "Builds on @@Epic-01@@."
E3 = "Uses @@Epic-04@@ and @@Epic-06@@."
E4 = "Last one; see @@Epic-03@@."
E5 = "Mentions @@Epic-01@@."
E6 = "Mentions @@Epic-03@@ and @@Epic-05@@."


class Scenario(FlowCase):
    """The run that happened before the database was lost: Epics 1 to 4 became TRASH-1 to TRASH-4."""

    def setUp(self):
        super().setUp()
        self.old = file_of(epic_dict(1, E1), epic_dict(2, E2), epic_dict(3, E3), epic_dict(4, E4))
        for n in (1, 2, 3, 4):
            self.create(self.old, n)
        self.assertEqual([self.store.issue(f"epic:{n}").jira_key for n in (1, 2, 3, 4)], ["TRASH-1", "TRASH-2", "TRASH-3", "TRASH-4"])
        self.dbpath.unlink()  # the database is lost
        self.restart()
        self.phase = self.site.field_id("Phase")
        self.site.fake.requests.clear()

    def person_edits(self):
        """Someone changes a custom field on Epic 3, and tidies the formatting of Epic 1's description."""
        self.site.person_edits("TRASH-3", who="Joel Vinas", **{self.phase: "Phase 1b"})
        self.site.person_edits("TRASH-1", who="Joel Vinas", description=bold_first_words(adf_to_text(self.site.issues["TRASH-1"]["fields"]["description"])))
        self.site.fake.requests.clear()

    def new_file(self):
        return file_of(epic_dict(1, E1), epic_dict(2, E2), epic_dict(3, E3), epic_dict(4, E4), epic_dict(5, E5), epic_dict(6, E6))

    def by(self, rec):
        return {m.epic: m for m in rec.matches}

    def statuses(self, match):
        return {f.name: f.status for f in match.fields}

    def methods(self):
        return {r["method"] for r in self.site.fake.requests}


class ClassifyingAField(unittest.TestCase):
    def test_identical_values_are_the_same(self):
        self.assertEqual(classify("Phase 1", "Phase 1", "TRASH"), SAME)
        self.assertEqual(classify(None, None, "TRASH"), SAME)
        self.assertEqual(classify(field_to_adf("a\n\nb", "text"), field_to_adf("a\n\nb", "text"), "TRASH"), SAME)

    def test_the_same_words_with_different_formatting_is_formatting_only(self):
        self.assertEqual(classify(field_to_adf("Hello brave world", "text"), bold_first_words("Hello brave world"), "TRASH"), FORMATTING)

    def test_a_code_block_versus_paragraphs_with_the_same_words_is_formatting_only(self):
        self.assertEqual(classify(field_to_adf("one line", "gherkin"), field_to_adf("one line", "text"), "TRASH"), FORMATTING)

    def test_a_mention_pointing_at_a_different_issue_is_references_only(self):
        ours = field_to_adf("Needs @@Epic-02@@ first.", "text")
        self.assertEqual(classify(ours, field_to_adf("Needs TRASH-22 first.", "text"), "TRASH"), REFERENCES)
        self.assertEqual(classify(field_to_adf("Needs TRASH-5 first.", "text"), field_to_adf("Needs TRASH-22 first.", "text"), "TRASH"), REFERENCES)

    def test_different_words_are_different(self):
        self.assertEqual(classify(field_to_adf("Needs TRASH-2.", "text"), field_to_adf("Needs nothing.", "text"), "TRASH"), DIFFERENT)
        self.assertEqual(classify("Phase 1", "Phase 1b", "TRASH"), DIFFERENT)

    def test_text_that_only_looks_like_a_key_is_not_masked(self):
        """UTF-8 versus UTF-16 is a real difference; only keys of this project and proposed keys are abstracted."""
        self.assertEqual(classify(field_to_adf("Save as UTF-8.", "text"), field_to_adf("Save as UTF-16.", "text"), "TRASH"), DIFFERENT)
        self.assertEqual(classify(field_to_adf("See OTHER-5.", "text"), field_to_adf("See OTHER-6.", "text"), "TRASH"), DIFFERENT)

    def test_empty_versus_filled_is_different(self):
        self.assertEqual(classify(None, "Phase 1", "TRASH"), DIFFERENT)
        self.assertEqual(classify(field_to_adf("x", "text"), None, "TRASH"), DIFFERENT)

    def test_plain_strings_can_differ_only_by_a_mention(self):
        self.assertEqual(classify("see @@Epic-02@@", "see TRASH-9", "TRASH"), REFERENCES)


class ComparingTheScenario(Scenario):
    def test_each_epic_is_matched_to_the_jira_epic_with_its_summary(self):
        self.person_edits()
        rec = reconcile.reconcile(self.flow, self.new_file())
        by = self.by(rec)
        self.assertEqual({c: m.status for c, m in by.items()},
                         {"epic:1": "match", "epic:2": "match", "epic:3": "differs", "epic:4": "match", "epic:5": "no_match", "epic:6": "no_match"})
        self.assertEqual(rec.tentative, {"epic:1": "TRASH-1", "epic:2": "TRASH-2", "epic:3": "TRASH-3", "epic:4": "TRASH-4"})
        self.assertEqual([c.key for c in by["epic:3"].candidates], ["TRASH-3"])

    def test_references_to_other_epics_are_compared_through_the_tentative_keys(self):
        """Jira says TRASH-2 where the file says @@Epic-02@@: that must not make Epic 1 look different."""
        rec = reconcile.reconcile(self.flow, self.new_file())  # no person has edited anything yet
        by = self.by(rec)
        self.assertEqual({c: m.status for c, m in by.items() if m.status != "no_match"},
                         {"epic:1": "match", "epic:2": "match", "epic:3": "match", "epic:4": "match"})
        self.assertTrue(all(set(self.statuses(by[c]).values()) == {SAME} for c in ("epic:1", "epic:2", "epic:3", "epic:4")))

    def test_epic_one_is_a_match_with_formatting_only_changed(self):
        self.person_edits()
        self.assertEqual(self.statuses(self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:1"])["description"], FORMATTING)

    def test_epic_three_differs_in_exactly_the_field_a_person_changed(self):
        self.person_edits()
        match = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:3"]
        self.assertEqual({n: s for n, s in self.statuses(match).items() if s != SAME}, {"Phase": DIFFERENT})
        phase = next(f for f in match.fields if f.name == "Phase")
        self.assertEqual((phase.ours, phase.jira), ("Phase 1", "Phase 1b"))

    def test_the_fields_that_mirror_the_file_are_shown_with_their_values(self):
        self.person_edits()
        match = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:3"]
        description = next(f for f in match.fields if f.name == "description")
        self.assertEqual((description.status, description.ours, description.jira), (SAME, "Uses TRASH-4 and @@Epic-06@@.", "Uses TRASH-4 and @@Epic-06@@."))

    def test_the_evidence_says_who_made_it_and_who_changed_what(self):
        self.person_edits()
        (cand,) = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:3"].candidates
        self.assertEqual((cand.key, cand.creator, cand.creator_is_app), ("TRASH-3", "Story-Writer-Bot", True))
        self.assertTrue(cand.created and cand.updated and cand.updated > cand.created)
        (change,) = [c for c in cand.changes if c["field"] == "Phase"]
        self.assertEqual((change["who"], change["by_app"], change["from"], change["to"]), ("Joel Vinas", False, "Phase 1", "Phase 1b"))

    def test_the_history_only_lists_the_fields_this_app_manages(self):
        self.person_edits()
        self.site.person_edits("TRASH-3", who="Joel Vinas", labels="x")  # a field outside the managed set
        (cand,) = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:3"].candidates
        self.assertEqual({c["field"] for c in cand.changes}, {"Phase", "description"})  # never labels
        by_person = [(c["field"], c["who"]) for c in cand.changes if not c["by_app"]]
        self.assertEqual(by_person, [("Phase", "Joel Vinas")])
        # the description changes in the list are this app's own, from when Epic 4 was created after it
        self.assertTrue(all(c["by_app"] for c in cand.changes if c["field"] == "description"))

    def test_a_match_carries_creator_and_dates_too(self):
        (cand,) = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:2"].candidates
        self.assertEqual((cand.creator, cand.creator_is_app), ("Story-Writer-Bot", True))
        self.assertTrue(cand.created)

    def test_a_jira_epic_made_by_someone_else_is_not_called_ours(self):
        self.site.issues["TRASH-2"]["creator"] = {"accountId": "acc-someone", "displayName": "Someone Else"}
        (cand,) = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:2"].candidates
        self.assertEqual((cand.creator, cand.creator_is_app), ("Someone Else", False))

    def test_reconciling_only_reads_and_records_nothing(self):
        self.person_edits()
        reconcile.reconcile(self.flow, self.new_file())
        self.assertEqual(self.methods(), {"GET"})
        self.assertEqual(self.store.counts()["issue_map"], 0)
        self.assertEqual(self.store.counts()["snapshot"], 0)

    def test_epics_the_database_already_knows_are_not_compared(self):
        self.person_edits()
        file = self.new_file()
        self.flow.store.register_issue("epic:2", "@@Epic-02@@", "Epic", "TRASH", "TRASH-2", self.site.issues["TRASH-2"]["id"])
        by = self.by(reconcile.reconcile(self.flow, file))
        self.assertEqual((by["epic:2"].status, by["epic:2"].jira_key), ("registered", "TRASH-2"))

    def test_the_unregistered_epics_are_listed_for_choosing_by_hand(self):
        rec = reconcile.reconcile(self.flow, self.new_file())
        self.assertEqual([e["key"] for e in rec.unregistered], ["TRASH-1", "TRASH-2", "TRASH-3", "TRASH-4"])


class AdoptingTheMatches(Scenario):
    def setUp(self):
        super().setUp()
        self.person_edits()
        self.file = self.new_file()

    def adopt(self, *numbers):
        return adopt_matches(self.flow, self.file, [f"epic:{n}" for n in numbers])

    def test_the_matching_epics_are_registered_as_they_are(self):
        results = self.adopt(1, 2, 4)
        self.assertEqual([(r.label.split()[0], r.status, r.jira_key) for r in results],
                         [("@@Epic-01@@", "adopted", "TRASH-1"), ("@@Epic-02@@", "adopted", "TRASH-2"), ("@@Epic-04@@", "adopted", "TRASH-4")])
        self.assertEqual(self.store.key_map(), {"epic:1": "TRASH-1", "epic:2": "TRASH-2", "epic:4": "TRASH-4"})

    def test_nothing_is_written_to_jira(self):
        self.adopt(1, 2, 4)
        self.assertEqual(self.methods(), {"GET"})

    def test_each_gets_an_adopted_snapshot_holding_what_jira_holds_now(self):
        self.adopt(1, 2, 4)
        for n in (1, 2, 4):
            history = self.store.snapshot_history(self.site.issues[f"TRASH-{n}"]["id"])
            self.assertEqual([s.event for s in history], ["adopted"])
        snap = self.store.latest_snapshot(self.site.issues["TRASH-1"]["id"])
        self.assertEqual(snap.fields["description"].value, self.site.issues["TRASH-1"]["fields"]["description"])  # the tidied formatting
        self.assertTrue(find_nodes(snap.fields["description"].value, "text")[0].get("marks"))  # including the bold

    def test_the_formatting_only_field_is_noted_so_updates_keep_it(self):
        results = self.adopt(1, 2, 4)
        self.assertEqual(results[0].policies, {"description": "formatting"})
        self.assertEqual(self.store.field_policies(self.site.issues["TRASH-1"]["id"]), {"description": "formatting"})
        self.assertEqual(self.store.field_policies(self.site.issues["TRASH-2"]["id"]), {})

    def test_mentions_of_epics_that_do_not_exist_yet_are_queued(self):
        self.adopt(1, 2, 4)
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:5"])  # Epic 2 is registered in the same batch
        self.assertEqual(self.store.pending_targets_of("epic:4"), ["epic:3"])  # Epic 3 is undecided
        self.assertEqual(self.store.pending_targets_of("epic:2"), [])

    def test_the_differing_epic_is_refused_and_the_rest_still_adopted(self):
        results = {r.epic: r for r in self.adopt(1, 3, 4)}
        self.assertEqual(results["epic:3"].status, "refused")
        self.assertIn("no longer an exact match", results["epic:3"].message)
        self.assertEqual((results["epic:1"].status, results["epic:4"].status), ("adopted", "adopted"))
        self.assertIsNone(self.store.issue("epic:3"))

    def test_epics_with_nothing_in_jira_and_unknown_epics_are_refused(self):
        results = {r.epic: r for r in self.adopt(5, 99)}
        self.assertIn("has no matching Epic in Jira", results["epic:5"].message)
        self.assertEqual(results["epic:99"].status, "refused")
        self.assertEqual(self.store.counts()["issue_map"], 0)

    def test_an_epic_cannot_be_adopted_twice(self):
        self.adopt(2)
        again = self.adopt(2)
        self.assertEqual((again[0].status, "already registered" in again[0].message), ("refused", True))
        self.assertEqual(self.store.counts()["snapshot"], 1)

    def test_the_batch_is_all_or_nothing(self):
        real = Ops.register_issue
        calls = []

        def second_one_fails(ops, *args, **kwargs):
            calls.append(args[0])
            if len(calls) == 2:
                raise StoreError("boom")
            return real(ops, *args, **kwargs)

        with mock.patch.object(Ops, "register_issue", second_one_fails):
            with self.assertRaises(StoreError):
                self.adopt(1, 2, 4)
        self.assertEqual(self.store.counts(), {"issue_map": 0, "pending_ref": 0, "pending_link": 0, "snapshot": 0, "snapshot_field": 0})

    def test_it_is_checked_again_at_adoption_time(self):
        """If someone changes the words between the preview and the click, the Epic is no longer a match."""
        self.site.person_edits("TRASH-2", who="Joel Vinas", description=field_to_adf("Completely different now.", "text"))
        self.assertEqual(self.adopt(2)[0].status, "refused")

    def test_adopted_epics_are_marked_as_adopted_in_the_list(self):
        self.adopt(2)
        status = self.flow.status_of(self.flow_epic(self.file, 2), self.file)
        self.assertEqual((status["state"], status["jira_key"], status["adopted"]), ("created", "TRASH-2", True))

    def flow_epic(self, file, n):
        return next(e for e in file.epics if e.canonical == f"epic:{n}")


class MergingTheOneThatDiffers(Scenario):
    def setUp(self):
        super().setUp()
        self.person_edits()
        self.file = self.new_file()
        adopt_matches(self.flow, self.file, ["epic:1", "epic:2", "epic:4"])
        self.site.fake.requests.clear()

    def test_merging_registers_it_and_notes_which_field_differs(self):
        result = merge(self.flow, self.file, "epic:3", "TRASH-3")
        self.assertEqual((result.status, result.jira_key, result.policies), ("adopted", "TRASH-3", {"Phase": "diverged"}))
        self.assertEqual(self.store.issue("epic:3").jira_key, "TRASH-3")
        self.assertEqual(self.store.field_policies(self.site.issues["TRASH-3"]["id"]), {self.phase: "diverged"})

    def test_the_baseline_holds_the_persons_value_and_nothing_is_written(self):
        merge(self.flow, self.file, "epic:3", "TRASH-3")
        snap = self.store.latest_snapshot(self.site.issues["TRASH-3"]["id"])
        self.assertEqual((snap.event, snap.fields[self.phase].value), ("adopted", "Phase 1b"))
        self.assertEqual(self.methods(), {"GET"})

    def test_a_merge_can_be_to_any_unregistered_epic_even_with_another_summary(self):
        self.site.issues["TRASH-3"]["fields"]["summary"] = "Renamed by someone"
        self.assertEqual(reconcile.reconcile(self.flow, self.file).match_for("epic:3").status, "no_match")
        result = merge(self.flow, self.file, "epic:3", "TRASH-3")
        self.assertEqual((result.status, result.policies), ("adopted", {"summary": "diverged", "Phase": "diverged"}))

    def test_a_merge_with_something_that_is_not_an_available_epic_is_refused(self):
        for key in ("TRASH-1", "TRASH-99", "NOPE-1"):
            self.assertEqual(merge(self.flow, self.file, "epic:3", key).status, "refused", key)  # TRASH-1 is registered
        self.assertEqual(merge(self.flow, self.file, "epic:77", "TRASH-3").status, "refused")
        self.assertIsNone(self.store.issue("epic:3"))

    def test_a_registered_epic_cannot_be_merged(self):
        self.assertIn("already registered", merge(self.flow, self.file, "epic:1", "TRASH-2").message)

    def test_later_updates_leave_the_persons_value_alone_and_still_update_the_references(self):
        merge(self.flow, self.file, "epic:3", "TRASH-3")
        self.create(self.file, 5)
        result = self.create(self.file, 6)  # Epic 3 mentions Epic 6
        (fix,) = [f for f in result.fixups if f.source == "epic:3"]
        self.assertEqual((fix.status, fix.fields), ("updated", ["description"]))
        self.assertIn("Left alone", fix.message)
        self.assertIn("Phase", fix.message)
        self.assertEqual(self.site.issues["TRASH-3"]["fields"][self.phase], "Phase 1b")  # the person's value is untouched
        self.assertEqual(adf_to_text(self.site.issues["TRASH-3"]["fields"]["description"]), "Uses TRASH-4 and TRASH-6.")
        last_put = [r for r in self.site.fake.requests if r["method"] == "PUT"][-1]
        self.assertEqual(list(last_put["body"]["fields"]), ["description"])

    def test_a_person_editing_a_diverged_field_again_never_matters(self):
        merge(self.flow, self.file, "epic:3", "TRASH-3")
        self.site.person_edits("TRASH-3", who="Joel Vinas", **{self.phase: "Phase 9"})
        self.create(self.file, 5)
        self.assertEqual([f.status for f in self.create(self.file, 6).fixups if f.source == "epic:3"], ["updated"])
        self.assertEqual(self.site.issues["TRASH-3"]["fields"][self.phase], "Phase 9")

    def test_a_person_editing_a_field_we_do_write_still_blocks(self):
        merge(self.flow, self.file, "epic:3", "TRASH-3")
        self.create(self.file, 5)
        self.site.person_edits("TRASH-3", who="Joel Vinas", description=field_to_adf("A person rewrote this.", "text"))
        self.assertEqual([f.status for f in self.create(self.file, 6).fixups if f.source == "epic:3"], ["blocked"])


class FormattingIsKept(Scenario):
    def test_a_key_swap_goes_into_jiras_own_text_so_the_tidied_formatting_survives(self):
        self.person_edits()
        file = self.new_file()
        adopt_matches(self.flow, file, ["epic:1", "epic:2", "epic:4"])
        before = self.site.issues["TRASH-1"]["fields"]["description"]
        self.assertTrue(find_nodes(before, "text")[0]["marks"])  # bold, from the person
        merge(self.flow, file, "epic:3", "TRASH-3")
        result = self.create(file, 5)  # Epic 1 mentions Epic 5
        (fix,) = [f for f in result.fixups if f.source == "epic:1"]
        self.assertEqual(fix.status, "updated")
        after = self.site.issues["TRASH-1"]["fields"]["description"]
        self.assertEqual(adf_to_text(after), "Needs TRASH-2 and TRASH-5 to be ready.")
        self.assertEqual(find_nodes(after, "text")[0]["marks"], [{"type": "strong"}])  # still bold: not re-rendered from the file

    def test_without_the_policy_the_file_would_have_been_rewritten_plain(self):
        """The control: an Epic created by this app (no adoption) is re-rendered from the file as before."""
        file = self.new_file()
        for n in (1, 2, 3, 4):
            self.flow.create(next(e for e in file.epics if e.canonical == f"epic:{n}"), file, allow_duplicate=True)
        self.site.person_edits("TRASH-5", who="x")  # unrelated
        self.assertEqual(self.store.field_policies(self.site.issues["TRASH-5"]["id"]), {})


class WhenKeysDisagree(Scenario):
    def test_a_mention_that_points_somewhere_else_is_references_only_and_gets_updated(self):
        """Epic 2 is created new (a new key) while Jira's Epic 1 still says TRASH-2."""
        file = self.new_file()
        epic2 = next(e for e in file.epics if e.canonical == "epic:2")
        made = self.flow.create(epic2, file, allow_duplicate=True)  # the person chose "create new" for Epic 2
        self.assertEqual(made.jira_key, "TRASH-5")
        by = self.by(reconcile.reconcile(self.flow, file))
        self.assertEqual(self.statuses(by["epic:1"])["description"], REFERENCES)
        self.assertEqual(by["epic:1"].status, "match")
        adopt_matches(self.flow, file, ["epic:1"])
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:2", "epic:5"])  # revisited, though Epic 2 exists
        fixups = self.flow.update_references(file, only_sources=["epic:1"])
        self.assertEqual([f.status for f in fixups], ["updated"])
        self.assertEqual(adf_to_text(self.site.issues["TRASH-1"]["fields"]["description"]), "Needs TRASH-5 and @@Epic-05@@ to be ready.")

    def test_after_adoption_the_pending_references_resolve_with_a_no_op_when_nothing_changed(self):
        file = self.new_file()
        adopt_matches(self.flow, file, ["epic:1", "epic:2", "epic:3", "epic:4"])  # nobody edited anything: all four match
        self.assertEqual(self.store.pending_targets_of("epic:4"), [])  # Epic 3 was registered in the same batch
        fixups = self.flow.update_references(file)
        self.assertEqual(fixups, [])  # their only pending mentions are of Epics 5 and 6, which do not exist yet
        self.assertEqual({"epic:1": ["epic:5"], "epic:3": ["epic:6"]}, {s: self.store.pending_targets_of(s) for s in ("epic:1", "epic:3")})


class Ambiguity(Scenario):
    def test_two_jira_epics_with_the_same_summary_are_ambiguous(self):
        self.site.issues["TRASH-9"] = copy.deepcopy(self.site.issues["TRASH-3"])
        self.site.issues["TRASH-9"].update(key="TRASH-9", id="10999")
        match = self.by(reconcile.reconcile(self.flow, self.new_file()))["epic:3"]
        self.assertEqual((match.status, sorted(c.key for c in match.candidates)), ("ambiguous", ["TRASH-3", "TRASH-9"]))
        self.assertTrue(all(c.created for c in match.candidates))

    def test_an_ambiguous_epic_is_not_adopted_in_a_batch_but_can_be_merged_by_choice(self):
        self.site.issues["TRASH-9"] = copy.deepcopy(self.site.issues["TRASH-3"])
        self.site.issues["TRASH-9"].update(key="TRASH-9", id="10999")
        file = self.new_file()
        self.assertEqual(adopt_matches(self.flow, file, ["epic:3"])[0].status, "refused")
        self.assertEqual(merge(self.flow, file, "epic:3", "TRASH-9").status, "adopted")
        self.assertEqual(self.store.issue("epic:3").jira_key, "TRASH-9")

    def test_an_ambiguous_epic_is_not_assumed_when_comparing_the_others(self):
        self.site.issues["TRASH-9"] = copy.deepcopy(self.site.issues["TRASH-3"])
        self.site.issues["TRASH-9"].update(key="TRASH-9", id="10999")
        rec = reconcile.reconcile(self.flow, self.new_file())
        self.assertNotIn("epic:3", rec.tentative)
        self.assertEqual(self.statuses(self.by(rec)["epic:4"])["description"], REFERENCES)  # Jira says TRASH-3; no key is assumed for it

    def test_two_file_epics_with_one_summary_both_become_ambiguous(self):
        file = file_of(epic_dict(1, E1), epic_dict(2, E2, summary="Epic 1 title"))
        by = self.by(reconcile.reconcile(self.flow, file))
        self.assertEqual((by["epic:1"].status, by["epic:2"].status), ("ambiguous", "ambiguous"))


class ExportedFiles(Scenario):
    def test_an_exported_epic_names_its_jira_issue_even_if_the_summary_changed(self):
        self.site.issues["TRASH-2"]["fields"]["summary"] = "Renamed by someone"
        text = ("key: TRASH-2\nproposed_key: '@@Epic-02@@'\njira_id: '%s'\nsummary: Epic 2 title\ndescription: %s\nphase: Phase 1\n"
                "document_section_reference: §2\nrelative_complexity_note: Note.\n" % (self.site.issues["TRASH-2"]["id"], "Builds on @@Epic-01@@."))
        from jwi.flows.intake import parse_epics
        match = self.by(reconcile.reconcile(self.flow, parse_epics(text)))["epic:2"]
        self.assertEqual([c.key for c in match.candidates], ["TRASH-2"])
        self.assertEqual({f.name: f.status for f in match.fields}["summary"], DIFFERENT)
        self.assertEqual(match.status, "differs")


class NeverMatching(Scenario):
    def setUp(self):
        super().setUp()
        self.person_edits()
        self.file = self.new_file()

    def test_it_needs_an_explicit_true_confirmation(self):
        for not_true in (False, None, "true", 1, "yes", 0):
            result = decline(self.flow, self.file, "epic:3", "TRASH-3", not_true)
            self.assertEqual((result.status, "must be confirmed" in result.message), ("refused", True), repr(not_true))
        self.assertEqual(self.store.declined_issue_ids("epic:3"), set())

    def test_confirmed_it_is_recorded_and_the_candidate_is_no_longer_offered(self):
        result = decline(self.flow, self.file, "epic:3", "TRASH-3", True)
        self.assertEqual((result.status, result.jira_key), ("declined", "TRASH-3"))
        self.assertEqual(self.store.declined_issue_ids("epic:3"), {self.site.issues["TRASH-3"]["id"]})
        self.assertEqual(self.by(reconcile.reconcile(self.flow, self.file))["epic:3"].status, "no_match")

    def test_the_create_no_longer_stops_for_that_candidate(self):
        decline(self.flow, self.file, "epic:3", "TRASH-3", True)
        epic3 = next(e for e in self.file.epics if e.canonical == "epic:3")
        prep = self.flow.prepare(epic3, self.file)
        self.assertEqual(prep.duplicates, [])
        self.assertEqual(self.flow.create(epic3, self.file).status, "created")

    def test_it_applies_to_that_epic_and_that_issue_only(self):
        decline(self.flow, self.file, "epic:3", "TRASH-3", True)
        by = self.by(reconcile.reconcile(self.flow, self.file))
        self.assertEqual(by["epic:2"].status, "match")  # other Epics still match their own candidates
        self.assertEqual(self.flow.prepare(next(e for e in self.file.epics if e.canonical == "epic:2"), self.file).duplicates[0]["key"], "TRASH-2")

    def test_it_survives_a_restart(self):
        decline(self.flow, self.file, "epic:3", "TRASH-3", True)
        self.restart()
        self.assertEqual(self.by(reconcile.reconcile(self.flow, self.file))["epic:3"].status, "no_match")

    def test_declining_something_that_is_not_an_epic_of_the_project_is_refused(self):
        for key in ("TRASH-99", "NOPE-1"):
            self.assertEqual(decline(self.flow, self.file, "epic:3", key, True).status, "refused")
        self.assertEqual(decline(self.flow, self.file, "epic:77", "TRASH-3", True).status, "refused")
        self.assertEqual(self.store.declined_issue_ids("epic:3"), set())

    def test_declining_writes_nothing_to_jira(self):
        decline(self.flow, self.file, "epic:3", "TRASH-3", True)
        self.assertEqual(self.methods(), {"GET"})


class TheWholeScenarioEndToEnd(Scenario):
    def test_epics_one_to_four_adopted_three_merged_and_five_and_six_created(self):
        self.person_edits()
        file = self.new_file()
        adopted = adopt_matches(self.flow, file, ["epic:1", "epic:2", "epic:4"])
        self.assertEqual([r.status for r in adopted], ["adopted"] * 3)
        self.assertEqual(merge(self.flow, file, "epic:3", "TRASH-3").status, "adopted")
        # nothing has been written to Jira so far
        self.assertEqual(self.methods(), {"GET"})
        self.assertEqual(self.create(file, 5).jira_key, "TRASH-5")
        self.assertEqual(self.create(file, 6).jira_key, "TRASH-6")
        text = lambda n: adf_to_text(self.site.issues[f"TRASH-{n}"]["fields"]["description"])  # noqa: E731
        self.assertEqual(text(1), "Needs TRASH-2 and TRASH-5 to be ready.")  # the swap, in the person's formatting
        self.assertEqual(text(3), "Uses TRASH-4 and TRASH-6.")
        self.assertEqual(text(5), "Mentions TRASH-1.")
        self.assertEqual(text(6), "Mentions TRASH-3 and TRASH-5.")
        self.assertEqual(self.site.issues["TRASH-3"]["fields"][self.phase], "Phase 1b")  # the person's field value survived
        self.assertTrue(find_nodes(self.site.issues["TRASH-1"]["fields"]["description"], "text")[0]["marks"])  # and the tidy formatting
        # Epic 4 still waits on Epic 3 (adopted before Epic 3 was decided); now that it exists, the no-op clears it
        leftovers = self.flow.update_references(file)
        self.assertEqual([(f.source, f.status) for f in leftovers], [("epic:4", "nothing")])
        self.assertEqual(self.flow.update_references(file), [])
        self.assertEqual(self.store.pending_refs(), [])
        # the history says exactly what happened
        events = lambda n: [s.event for s in self.store.snapshot_history(self.site.issues[f"TRASH-{n}"]["id"])]  # noqa: E731
        self.assertEqual(events(1), ["adopted", "updated"])
        self.assertEqual(events(3), ["adopted", "updated"])
        self.assertEqual(events(2), ["adopted"])
        self.assertEqual(events(5), ["created"])


if __name__ == "__main__":
    unittest.main()
