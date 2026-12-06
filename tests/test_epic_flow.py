"""Creating Epics and keeping their references right, against the stateful fake Jira. No network."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jwi.flows import snapshots  # noqa: E402
from jwi.core.adf import adf_to_text, field_to_adf  # noqa: E402
from jwi.flows.epic_flow import EpicFlow, check_gate, find_issues, label_for, show  # noqa: E402
from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import WRITER_EMAIL, complete_site, the_users_site  # noqa: E402
from jwi.fields.field_discovery import cache_from, discover  # noqa: E402
from jwi.access.fieldmap import FieldMapError  # noqa: E402
from jwi.flows.intake import parse_epics  # noqa: E402
from jwi.access.jira_client import JiraClient  # noqa: E402
from jwi.access.jira_payload import load_field_map  # noqa: E402
from jwi.core.settings import Credentials  # noqa: E402
from jwi.core.store import Store  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

FIELD_MAP = load_field_map(ROOT / "field_map.json")


def epic_dict(n, description="Text.", **over):
    data = {"key": f"@@Epic-{n:02d}@@", "summary": f"Epic {n} title", "description": description, "phase": "Phase 1",
            "document_section_reference": f"§{n}", "relative_complexity_note": "Note."}
    data.update(over)
    return {k: v for k, v in data.items() if v is not None}


def file_of(*epics):
    return parse_epics(yaml.safe_dump({"epics": list(epics)}, allow_unicode=True, sort_keys=False))


class FlowCase(unittest.TestCase):
    def setUp(self):
        self.site = complete_site()
        self.site.__enter__()
        self.addCleanup(self.site.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dbpath = Path(tmp.name) / "workitems.db"
        self.config = trash_config()
        self.client = JiraClient(Credentials("writer", WRITER_EMAIL, "tok", CLOUD_ID), gateway=self.site.gateway, sleep=lambda s: None)
        self.addCleanup(self.client.close)
        self.cache = cache_from(discover(self.client, self.config))
        self.store = Store(self.dbpath)
        self.flow = EpicFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, "TRASH")
        self.site.fake.requests.clear()

    # ---- helpers
    def epic(self, file, n):
        return next(e for e in file.epics if e.canonical == f"epic:{n}")

    def create(self, file, n, **kw):
        return self.flow.create(self.epic(file, n), file, **kw)

    def text(self, key, field="description"):
        return adf_to_text(self.site.issues[key]["fields"][field])

    def puts(self):
        return [r for r in self.site.fake.requests if r["method"] == "PUT"]

    def posts(self):
        return [r for r in self.site.fake.requests if r["method"] == "POST" and r["rest"] == "3/issue"]

    def events(self, key):
        return [s.event for s in self.store.snapshot_history(self.site.issues[key]["id"])]

    def restart(self):
        """A new run of the app: same database file, nothing in memory."""
        self.store = Store(self.dbpath)
        self.flow = EpicFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, "TRASH")


class TheGate(FlowCase):
    def test_a_complete_site_passes(self):
        gate = check_gate(self.client, self.config, "TRASH")
        self.assertTrue(gate.ok, gate.reasons)
        self.assertEqual(gate.reasons, [])

    def test_the_gate_is_live_and_only_reads(self):
        check_gate(self.client, self.config, "TRASH")
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})

    def test_a_missing_field_blocks_and_says_which(self):
        site = the_users_site()  # six of the seven fields do not exist
        with site:
            client = JiraClient(Credentials("writer", WRITER_EMAIL, "tok", CLOUD_ID), gateway=site.gateway, sleep=lambda s: None)
            gate = check_gate(client, self.config, "TRASH")
            client.close()
        self.assertFalse(gate.ok)
        self.assertTrue(any("'Phase' does not exist" in r for r in gate.reasons))

    def test_only_this_issue_types_fields_count(self):
        """A problem with a Story-only field must not stop Epics."""
        story_field = self.site.field_id("Acceptance Criteria")
        self.site.screens[19]["fields"].discard(story_field)  # Story can no longer be created with it
        self.assertFalse(check_gate(self.client, self.config, "TRASH", "Story").ok)
        self.assertTrue(check_gate(self.client, self.config, "TRASH", "Epic").ok)

    def test_a_field_jira_will_not_accept_blocks(self):
        self.site.screens[21]["fields"].discard(self.site.field_id("Phase"))
        gate = check_gate(self.client, self.config, "TRASH")
        self.assertFalse(gate.ok)
        self.assertTrue(any("'Phase' is not creatable" in r for r in gate.reasons))

    def test_extra_required_fields_block_with_their_names(self):
        self.site.extra_required["10000"] = ["customfield_20000"]
        gate = check_gate(self.client, self.config, "TRASH")
        self.assertFalse(gate.ok)
        self.assertTrue(any("customfield_20000" in r and "requires" in r for r in gate.reasons))

    def test_an_unknown_project_blocks(self):
        gate = check_gate(self.client, self.config, "NOPE")
        self.assertFalse(gate.ok)

    def test_a_field_of_the_wrong_type_is_named(self):
        self.site.fields = [f for f in self.site.fields if f["name"] != "Phase"]
        self.site.add_field("Phase", "com.atlassian.jira.plugin.system.customfieldtypes:textarea", on_screens=(21,))
        gate = check_gate(self.client, self.config, "TRASH")
        self.assertTrue(any("different type" in r or "wrong type" in r or "type mismatch" in r.lower() or "cannot be used" in r for r in gate.reasons), gate.reasons)


class Preparing(FlowCase):
    def test_a_ready_epic_has_the_request_that_would_be_sent(self):
        file = file_of(epic_dict(1, "A plain description."))
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual((prep.status, prep.problems), ("ready", []))
        body = prep.body["fields"]
        self.assertEqual(body["project"], {"key": "TRASH"})
        self.assertEqual(body["issuetype"], {"id": "10000"})  # by id, as resolved by the field check
        self.assertEqual(body["summary"], "Epic 1 title")
        self.assertEqual(body["description"]["type"], "doc")
        self.assertEqual(body[self.site.field_id("Phase")], "Phase 1")  # a one-line field is a plain string
        self.assertEqual(body[self.site.field_id("Relative Complexity Note")]["type"], "doc")

    def test_preparing_changes_nothing(self):
        file = file_of(epic_dict(1))
        self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})
        self.assertEqual(self.store.counts()["issue_map"], 0)

    def test_the_readable_summary_lists_every_field(self):
        file = file_of(epic_dict(1))
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual([r["yaml_key"] for r in prep.report],
                         ["summary", "description", "phase", "document_section_reference", "relative_complexity_note"])

    def test_references_to_epics_that_do_not_exist_are_pending_and_stay_as_written(self):
        file = file_of(epic_dict(1, "See @@Epic-02@@ and @@Epic-03@@."), epic_dict(2), epic_dict(3))
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual(prep.pending, ["epic:2", "epic:3"])
        self.assertEqual(adf_to_text(prep.body["fields"]["description"]), "See @@Epic-02@@ and @@Epic-03@@.")

    def test_known_keys_are_swapped_in_and_only_unknown_ones_stay_pending(self):
        file = file_of(epic_dict(1), epic_dict(2, "See @@Epic-01@@ and @@Epic-03@@."), epic_dict(3))
        self.create(file, 1)
        prep = self.flow.prepare(self.epic(file, 2), file)
        self.assertEqual(prep.pending, ["epic:3"])
        self.assertEqual(adf_to_text(prep.body["fields"]["description"]), "See TRASH-1 and @@Epic-03@@.")

    def test_it_reports_which_earlier_epics_will_be_updated(self):
        file = file_of(epic_dict(1, "See @@Epic-02@@."), epic_dict(2))
        self.create(file, 1)
        prep = self.flow.prepare(self.epic(file, 2), file)
        self.assertEqual(prep.fixups, [{"source": "epic:1", "label": "@@Epic-01@@", "jira_key": "TRASH-1"}])

    def test_an_epic_already_created_is_not_ready(self):
        file = file_of(epic_dict(1))
        self.create(file, 1)
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual((prep.status, prep.jira_key), ("created", "TRASH-1"))
        self.assertIn("already created as TRASH-1", prep.problems[0])
        self.assertIsNone(prep.body)

    def test_an_exported_epic_that_carries_a_jira_key_is_not_created_again(self):
        file = parse_epics("key: TRASH-12\nproposed_key: '@@Epic-01@@'\njira_id: '10051'\nsummary: x\ndescription: y\n"
                           "phase: p\ndocument_section_reference: s\nrelative_complexity_note: n\n")
        prep = self.flow.prepare(file.epics[0], file)
        self.assertEqual((prep.status, prep.jira_key), ("has_key", "TRASH-12"))
        self.assertIn("not created again", prep.problems[0])

    def test_a_summary_jira_would_refuse_is_a_problem_not_a_crash(self):
        file = file_of(epic_dict(1, summary="x" * 300))
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertEqual(prep.status, "blocked")
        self.assertIn("300 characters", prep.problems[0])

    def test_the_warnings_from_reading_the_file_come_along(self):
        file = file_of(epic_dict(1, relative_complexity_note=None))
        prep = self.flow.prepare(self.epic(file, 1), file)
        self.assertTrue(any("relative_complexity_note is missing" in w for w in prep.warnings))

    def test_a_flow_cannot_be_built_when_the_field_map_cannot(self):
        no_epic = {"fields": self.cache["fields"], "projects": {"TRASH": {"id": "10003", "issue_types": {}}}}
        with self.assertRaises(FieldMapError) as cm:
            EpicFlow(self.client, self.store, self.config, no_epic, FIELD_MAP, "TRASH")
        self.assertIn("TRASH / Epic is not in field_ids.json", str(cm.exception))
        no_ids = {"fields": self.cache["fields"], "projects": {"TRASH": {"issue_types": {"Epic": {"id": "10000", "fields": {}}}}}}
        with self.assertRaises(FieldMapError) as cm:
            EpicFlow(self.client, self.store, self.config, no_ids, FIELD_MAP, "TRASH")
        self.assertIn("no id for", str(cm.exception))


class CreatingOne(FlowCase):
    def test_the_epic_is_created_registered_and_baselined(self):
        file = file_of(epic_dict(1, "A plain description."))
        result = self.create(file, 1)
        self.assertEqual((result.status, result.jira_key, result.label), ("created", "TRASH-1", '@@Epic-01@@ "Epic 1 title"'))
        self.assertEqual(result.jira_id, self.site.issues["TRASH-1"]["id"])
        rec = self.store.issue("epic:1")
        self.assertEqual((rec.jira_key, rec.issue_type, rec.project, rec.proposed), ("TRASH-1", "Epic", "TRASH", "@@Epic-01@@"))
        self.assertEqual(self.events("TRASH-1"), ["created"])
        self.assertEqual(self.text("TRASH-1"), "A plain description.")

    def test_exactly_one_post_is_made(self):
        file = file_of(epic_dict(1))
        self.create(file, 1)
        self.assertEqual(len(self.posts()), 1)

    def test_the_baseline_is_what_jira_returned_so_a_second_read_shows_no_drift(self):
        file = file_of(epic_dict(1))
        self.create(file, 1)
        issue = self.client.get("/issue/TRASH-1", fields=self.flow.read_fields)
        self.assertFalse(snapshots.check(self.store, issue, self.flow.custom_ids).drifted)

    def test_only_the_writer_account_is_used(self):
        file = file_of(epic_dict(1))
        self.create(file, 1)
        self.assertEqual({r["auth"] for r in self.site.fake.requests}, {self.site.fake.requests[0]["auth"]})

    def test_a_second_attempt_does_not_create_a_second_epic(self):
        file = file_of(epic_dict(1))
        self.create(file, 1)
        again = self.create(file, 1)
        self.assertEqual(again.status, "created")  # reported as already created
        self.assertEqual(len(self.site.issues), 1)
        self.assertEqual(len(self.posts()), 1)

    def test_pending_references_are_recorded_for_the_epic_that_mentions_them(self):
        file = file_of(epic_dict(1, "See @@Epic-02@@ and PROJ-Epic-03."), epic_dict(2), epic_dict(3))
        result = self.create(file, 1)
        self.assertEqual(result.pending, ["epic:2", "epic:3"])
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:2", "epic:3"])
        self.assertEqual(self.text("TRASH-1"), "See @@Epic-02@@ and PROJ-Epic-03.")  # stays as written until they exist

    def test_status_of_shows_where_each_epic_stands(self):
        file = file_of(epic_dict(1, "See @@Epic-02@@."), epic_dict(2))
        self.assertEqual(self.flow.status_of(self.epic(file, 1), file)["state"], "not_pushed")
        self.create(file, 1)
        status = self.flow.status_of(self.epic(file, 1), file)
        self.assertEqual((status["state"], status["jira_key"], status["waiting_on"]), ("created", "TRASH-1", ["@@Epic-02@@"]))
        self.create(file, 2)
        self.assertEqual(self.flow.status_of(self.epic(file, 1), file)["waiting_on"], [])


class ResolvingReferences(FlowCase):
    """The reason this module exists: later Epics fix up the earlier ones that pointed at them."""

    def three_epics(self):
        return file_of(
            epic_dict(1, "Needs @@Epic-02@@ first, then @@Epic-03@@."),
            epic_dict(2, "Builds on @@Epic-01@@ and is read by @@Epic-03@@."),
            epic_dict(3, "Final epic; refers back to @@Epic-01@@ and @@Epic-02@@."))

    def test_creating_the_next_epic_fixes_up_the_earlier_one(self):
        file = self.three_epics()
        self.create(file, 1)
        result = self.create(file, 2)
        self.assertEqual(result.jira_key, "TRASH-2")
        (fix,) = result.fixups
        self.assertEqual((fix.source, fix.jira_key, fix.status, fix.fields), ("epic:1", "TRASH-1", "updated", ["description"]))
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first, then @@Epic-03@@.")  # Epic 3 is still unknown
        self.assertEqual(self.text("TRASH-2"), "Builds on TRASH-1 and is read by @@Epic-03@@.")  # Epic 1 was known when it was made

    def test_the_whole_sequence_ends_with_real_keys_everywhere(self):
        file = self.three_epics()
        for n in (1, 2, 3):
            self.create(file, n)
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first, then TRASH-3.")
        self.assertEqual(self.text("TRASH-2"), "Builds on TRASH-1 and is read by TRASH-3.")
        self.assertEqual(self.text("TRASH-3"), "Final epic; refers back to TRASH-1 and TRASH-2.")
        self.assertEqual(self.store.pending_refs(), [])
        for key in ("@@Epic-0",):
            self.assertFalse(any(key in self.text(k) for k in ("TRASH-1", "TRASH-2", "TRASH-3")))

    def test_each_update_writes_only_the_fields_that_changed(self):
        file = self.three_epics()
        self.create(file, 1)
        self.create(file, 2)
        (put,) = self.puts()
        self.assertEqual(list(put["body"]["fields"]), ["description"])  # not summary, phase, or the note

    def test_every_write_leaves_a_snapshot_and_the_baseline_moves_forward(self):
        file = self.three_epics()
        for n in (1, 2, 3):
            self.create(file, n)
        self.assertEqual(self.events("TRASH-1"), ["created", "updated", "updated"])  # one update per later epic
        self.assertEqual(self.events("TRASH-2"), ["created", "updated"])
        self.assertEqual(self.events("TRASH-3"), ["created"])
        issue = self.client.get("/issue/TRASH-1", fields=self.flow.read_fields)
        self.assertFalse(snapshots.check(self.store, issue, self.flow.custom_ids).drifted)

    def test_creating_in_any_order_works(self):
        file = self.three_epics()
        for n in (3, 1, 2):
            self.create(file, n)
        key = {n: self.store.issue(f"epic:{n}").jira_key for n in (1, 2, 3)}
        self.assertEqual(key, {3: "TRASH-1", 1: "TRASH-2", 2: "TRASH-3"})  # real keys follow creation order, not numbering
        self.assertEqual(self.text(key[1]), f"Needs {key[2]} first, then {key[3]}.")
        self.assertEqual(self.text(key[2]), f"Builds on {key[1]} and is read by {key[3]}.")
        self.assertEqual(self.text(key[3]), f"Final epic; refers back to {key[1]} and {key[2]}.")
        self.assertEqual(self.store.pending_refs(), [])

    def test_a_reference_to_an_epic_that_never_gets_created_stays_pending_without_harm(self):
        file = file_of(epic_dict(1, "See @@Epic-09@@."))
        result = self.create(file, 1)
        self.assertEqual(result.status, "created")
        self.assertEqual(self.store.pending_refs(), [("epic:1", "epic:9")])
        self.assertEqual(self.puts(), [])

    def test_an_epic_that_mentions_itself_is_updated_once_it_exists(self):
        file = file_of(epic_dict(1, "This is @@Epic-01@@."))
        result = self.create(file, 1)
        self.assertEqual([f.status for f in result.fixups], ["updated"])
        self.assertEqual(self.text("TRASH-1"), "This is TRASH-1.")

    def test_references_recorded_in_an_earlier_run_are_resolved_in_a_later_one(self):
        file = self.three_epics()
        self.create(file, 1)
        self.restart()  # the app was closed and reopened
        self.create(file, 2)
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first, then @@Epic-03@@.")

    def test_an_update_that_changes_no_text_just_clears_the_pending_reference(self):
        file = file_of(epic_dict(1, "Plain text, no mention."), epic_dict(2))
        self.create(file, 1)
        self.store.add_pending_ref("epic:1", "epic:2")  # recorded, though the text does not actually mention it
        result = self.create(file, 2)
        self.assertEqual([f.status for f in result.fixups], ["nothing"])
        self.assertEqual(self.puts(), [])
        self.assertEqual(self.store.pending_refs(), [])

    def test_an_epic_waiting_for_an_update_whose_text_is_not_in_the_file_is_reported(self):
        full = self.three_epics()
        self.create(full, 1)
        partial = file_of(epic_dict(2, "Builds on @@Epic-01@@ and is read by @@Epic-03@@."))
        result = self.create(partial, 2)
        self.assertEqual([f.status for f in result.fixups], ["not_in_file"])
        self.assertIn("Load the file", result.fixups[0].message)
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:2", "epic:3"])  # still waiting


class WhenAPersonEditsInJira(FlowCase):
    def setUp(self):
        super().setUp()
        self.file = file_of(epic_dict(1, "Needs @@Epic-02@@ first."), epic_dict(2))
        self.create(self.file, 1)

    def test_a_persons_edit_to_the_text_about_to_be_rewritten_blocks_the_update(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this, and added a thought.", "text"))
        result = self.create(self.file, 2)
        self.assertEqual(result.status, "created")  # the new Epic itself is fine
        (fix,) = result.fixups
        self.assertEqual((fix.status, fix.jira_key), ("blocked", "TRASH-1"))
        self.assertEqual(self.puts(), [])  # nothing was overwritten
        self.assertEqual(self.text("TRASH-1"), "A person rewrote this, and added a thought.")

    def test_the_blocked_update_shows_what_was_recorded_what_is_there_now_and_what_we_would_write(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        (change,) = self.create(self.file, 2).fixups[0].changes
        self.assertEqual(change, {"field": "description", "recorded": "Needs @@Epic-02@@ first.",
                                  "in_jira_now": "A person rewrote this.", "ours": "Needs TRASH-2 first."})

    def test_the_persons_edit_is_kept_on_record_as_observed(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.create(self.file, 2)
        self.assertEqual(self.events("TRASH-1"), ["created", "observed"])

    def test_the_reference_stays_pending_so_it_can_be_retried(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.create(self.file, 2)
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:2"])

    def test_a_retry_is_blocked_again_not_waved_through(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.create(self.file, 2)
        retry = self.flow.update_references(self.file)
        self.assertEqual([f.status for f in retry], ["blocked"])
        self.assertEqual(self.puts(), [])
        self.assertEqual(self.events("TRASH-1"), ["created", "observed"])  # and the same observation is not recorded twice

    def test_forcing_it_overwrites_and_resolves_and_keeps_the_history(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.create(self.file, 2)
        forced = self.flow.update_references(self.file, force=True)
        self.assertEqual([f.status for f in forced], ["updated"])
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first.")
        self.assertEqual(self.store.pending_refs(), [])
        self.assertEqual(self.events("TRASH-1"), ["created", "observed", "updated"])

    def test_the_operator_can_update_just_one_epic(self):
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.create(self.file, 2)
        self.assertEqual(self.flow.update_references(self.file, only_sources=["epic:9"]), [])
        self.assertEqual([f.status for f in self.flow.update_references(self.file, only_sources=["epic:1"], force=True)], ["updated"])

    def test_a_persons_edit_to_a_different_field_does_not_block(self):
        self.site.person_edits("TRASH-1", **{self.site.field_id("Phase"): "Phase 9"})
        result = self.create(self.file, 2)
        self.assertEqual([f.status for f in result.fixups], ["updated"])
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first.")
        self.assertEqual(self.site.issues["TRASH-1"]["fields"][self.site.field_id("Phase")], "Phase 9")  # theirs is untouched
        self.assertEqual(list(self.puts()[0]["body"]["fields"]), ["description"])

    def test_comments_and_labels_never_block(self):
        self.site.person_comments("TRASH-1", "looks good")
        self.client.put("/issue/TRASH-1", {"update": {"labels": [{"add": "reviewed"}]}})
        self.site.fake.requests.clear()
        result = self.create(self.file, 2)
        self.assertEqual([f.status for f in result.fixups], ["updated"])

    def test_with_no_record_of_our_last_write_it_asks_before_writing(self):
        self.store.counts()
        self.site.fail_issue_reads = False
        # Simulate a lost baseline: a database that has the issue registered but no snapshot of it.
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "other.db")
            store.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-1", self.site.issues["TRASH-1"]["id"])
            store.add_pending_ref("epic:1", "epic:2")
            flow = EpicFlow(self.client, store, self.config, self.cache, FIELD_MAP, "TRASH")
            flow.create(self.epic(self.file, 2), self.file)
            self.assertEqual(self.puts(), [])
            (result,) = flow.update_references(self.file)
            self.assertEqual(result.status, "no_baseline")
            self.assertIn("no record of what was last written", result.message)
            self.assertEqual([f.status for f in flow.update_references(self.file, force=True)], ["updated"])


class Duplicates(FlowCase):
    def existing(self, summary):
        made = self.client.post("/issue", {"fields": {"project": {"key": "TRASH"}, "issuetype": {"id": "10000"}, "summary": summary,
                                                      "description": field_to_adf("elsewhere", "text")}})
        self.site.fake.requests.clear()
        return made["key"]

    def test_an_epic_with_the_same_summary_stops_the_create(self):
        key = self.existing("Epic 1 title")
        file = file_of(epic_dict(1))
        result = self.create(file, 1)
        self.assertEqual(result.status, "duplicate")
        self.assertEqual([d["key"] for d in result.duplicates], [key])
        self.assertEqual(self.posts(), [])  # nothing was created
        self.assertEqual(self.store.counts()["issue_map"], 0)

    def test_the_operator_can_insist(self):
        self.existing("Epic 1 title")
        file = file_of(epic_dict(1))
        result = self.create(file, 1, allow_duplicate=True)
        self.assertEqual(result.status, "created")
        self.assertEqual(len(self.posts()), 1)

    def test_whitespace_differences_do_not_hide_a_duplicate(self):
        self.existing("  Epic   1\ntitle ")
        file = file_of(epic_dict(1))
        self.assertEqual(self.create(file, 1).status, "duplicate")

    def test_a_different_summary_is_not_a_duplicate(self):
        self.existing("Something else entirely")
        file = file_of(epic_dict(1))
        self.assertEqual(self.create(file, 1).status, "created")

    def test_the_case_of_the_summary_matters(self):
        self.existing("epic 1 title")
        file = file_of(epic_dict(1))
        self.assertEqual(self.create(file, 1).status, "created")

    def test_other_issue_types_are_not_duplicates(self):
        self.client.post("/issue", {"fields": {"project": {"key": "TRASH"}, "issuetype": {"id": "10017"}, "summary": "Epic 1 title"}})
        file = file_of(epic_dict(1))
        self.assertEqual(self.create(file, 1).status, "created")

    def test_an_epic_we_registered_is_not_a_duplicate_of_itself(self):
        file = file_of(epic_dict(1), epic_dict(2, summary="Epic 1 title"))  # two proposed Epics, same summary
        self.create(file, 1)
        prep = self.flow.prepare(self.epic(file, 2), file)
        self.assertEqual(prep.duplicates, [])  # TRASH-1 is ours, known, and not a stray

    def test_a_lost_database_does_not_turn_into_a_duplicate(self):
        """Delete workitems.db after creating an Epic: creating it again must stop and show the existing one."""
        file = file_of(epic_dict(1))
        self.create(file, 1)
        self.dbpath.unlink()  # the database is gone; the app builds a fresh one
        again = self.create(file, 1)
        self.assertEqual(again.status, "duplicate")
        self.assertEqual([d["key"] for d in again.duplicates], ["TRASH-1"])
        self.assertEqual(len(self.site.issues), 1)

    def test_every_epic_of_the_project_is_found_across_pages(self):
        for n in range(1, 131):
            self.site.issues[f"TRASH-{n}"] = {"id": str(10100 + n), "key": f"TRASH-{n}", "comments": [], "labels": [], "version": 1,
                                              "fields": {"summary": f"Epic {n}", "issuetype": {"id": "10000"}}}
        found = find_issues(self.client, "TRASH", "10000")
        self.assertEqual(len(found), 130)
        self.assertEqual(len({i["key"] for i in found}), 130)


class WhenCreatingFails(FlowCase):
    def test_a_400_from_jira_creates_nothing_and_says_why(self):
        self.site.fail_next_create = (400, {"errorMessages": [], "errors": {"description": "Something is wrong."}})
        file = file_of(epic_dict(1))
        result = self.create(file, 1)
        self.assertEqual((result.status, result.maybe_created), ("failed", False))
        self.assertIn("400", result.message)
        self.assertIn("description: Something is wrong.", result.message)
        self.assertEqual(self.store.counts()["issue_map"], 0)

    def test_a_500_is_not_retried_and_may_have_created_the_epic(self):
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        file = file_of(epic_dict(1))
        result = self.create(file, 1)
        self.assertEqual((result.status, result.maybe_created), ("failed", True))
        self.assertEqual(len(self.posts()), 1)  # one attempt: a retry could have made a duplicate
        self.assertEqual(self.store.counts()["issue_map"], 0)

    def test_after_a_500_that_did_create_the_epic_the_next_attempt_finds_it(self):
        file = file_of(epic_dict(1))
        original_post = self.client.post

        def post_then_lose_the_answer(path, body, api=3):
            original_post(path, body, api=api)  # Jira really made it...
            raise requests.ConnectionError("the answer never arrived")  # ...but we never heard

        with mock.patch.object(self.client, "post", side_effect=post_then_lose_the_answer):
            lost = self.create(file, 1)
        self.assertEqual((lost.status, lost.maybe_created), ("failed", True))
        self.assertEqual(self.store.counts()["issue_map"], 0)  # we do not know about it
        again = self.create(file, 1)
        self.assertEqual(again.status, "duplicate")  # but Jira does
        self.assertEqual([d["key"] for d in again.duplicates], ["TRASH-1"])

    def test_a_network_failure_on_the_post_is_ambiguous(self):
        file = file_of(epic_dict(1))
        with mock.patch.object(self.client, "post", side_effect=requests.ConnectionError()):
            result = self.create(file, 1)
        self.assertEqual((result.status, result.maybe_created), ("failed", True))
        self.assertIn("ConnectionError", result.message)

    def test_an_unreachable_jira_during_the_duplicate_check_raises_before_anything_is_sent(self):
        file = file_of(epic_dict(1))
        with mock.patch("jwi.flows.epic_flow.find_issues", side_effect=requests.ConnectionError()):
            with self.assertRaises(requests.ConnectionError):
                self.create(file, 1)
        self.assertEqual(self.posts(), [])

    def test_an_epic_created_but_not_readable_back_still_works_and_later_updates_ask_first(self):
        file = file_of(epic_dict(1, "Needs @@Epic-02@@."), epic_dict(2))
        self.site.fail_issue_reads = True
        result = self.create(file, 1)
        self.site.fail_issue_reads = False
        self.assertEqual(result.status, "created")
        self.assertTrue(any("baseline could not be recorded" in w for w in result.warnings))
        self.assertEqual(self.events("TRASH-1"), [])
        later = self.create(file, 2)
        self.assertEqual([f.status for f in later.fixups], ["no_baseline"])
        self.assertEqual(self.puts(), [])

    def test_a_failed_update_leaves_the_reference_pending_and_a_retry_works(self):
        file = file_of(epic_dict(1, "Needs @@Epic-02@@."), epic_dict(2))
        self.create(file, 1)
        self.site.fail_next_put = (500, {"errorMessages": ["Internal error"]})
        result = self.create(file, 2)
        self.assertEqual(result.status, "created")
        self.assertEqual([f.status for f in result.fixups], ["failed"])
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:2"])
        retry = self.flow.update_references(file)
        self.assertEqual([f.status for f in retry], ["updated"])
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2.")

    def test_an_update_whose_read_fails_is_reported_not_raised(self):
        file = file_of(epic_dict(1, "Needs @@Epic-02@@."), epic_dict(2))
        self.create(file, 1)
        self.site.fail_issue_reads = True
        result = self.create(file, 2)
        self.assertEqual([f.status for f in result.fixups], ["failed"])
        self.assertIn("Could not read TRASH-1", result.fixups[0].message)


class SmallThings(unittest.TestCase):
    def test_show_values(self):
        self.assertEqual(show(None), "(empty)")
        self.assertEqual(show("abc"), "abc")
        self.assertEqual(show(field_to_adf("Hello\n\nWorld", "text")), "Hello\n\nWorld")
        self.assertTrue(show("x" * 1000).endswith("…"))
        self.assertEqual(len(show("x" * 1000)), 300)

    def test_label_for_uses_the_files_spelling_or_the_current_format(self):
        file = file_of(epic_dict(1))
        self.assertEqual(label_for("epic:1", file), "@@Epic-01@@")
        self.assertEqual(label_for("epic:7", file), "@@Epic-07@@")
        self.assertEqual(label_for("epic:7"), "@@Epic-07@@")
        self.assertEqual(label_for("story:3:1"), "@@Story-03-01@@")


if __name__ == "__main__":
    unittest.main()
