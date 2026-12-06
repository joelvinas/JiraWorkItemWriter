"""The SQLite store: issue map, pending references and links, and snapshots. Temp files only."""

import hashlib
import re
import sqlite3
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.core import keys  # noqa: E402
from jwi.core.store import (  # noqa: E402
    SCHEMA_VERSION,
    AlreadyRegistered,
    Store,
    StoreError,
    canonical_json,
    value_hash,
)

T0 = datetime(2026, 10, 4, 12, 0, 0, tzinfo=timezone.utc)


class Clock:
    """A clock the test controls."""

    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **kw):
        self.now += timedelta(**kw)


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "workitems.db"
        self.clock = Clock()
        self.store = Store(self.path, clock=self.clock)

    def sql(self, query, *args):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(query, args)]
        finally:
            conn.close()

    def register(self, n=1, key=None, jid=None, kind="Epic"):
        canonical = f"epic:{n}" if kind == "Epic" else f"story:3:{n}"
        return self.store.register_issue(canonical, f"@@Epic-{n:02d}@@", kind, "TRASH",
                                         key or f"TRASH-{n + 11}", jid or 10050 + n)


class Setup(StoreCase):
    def test_the_file_and_its_folder_are_created_with_the_schema(self):
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.store.schema_version, SCHEMA_VERSION)
        tables = {r["name"] for r in self.sql("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")}
        self.assertEqual(tables, {"issue_map", "pending_ref", "pending_link", "snapshot", "snapshot_field",
                                  "adopted_field", "declined_match"})

    def test_the_snapshot_tables_have_the_agreed_columns(self):
        cols = lambda t: [r["name"] for r in self.sql(f"PRAGMA table_info({t})")]  # noqa: E731
        self.assertEqual(cols("snapshot"), ["uid", "issue_id", "issue_key", "entry_date", "event"])
        self.assertEqual(cols("snapshot_field"), ["uid", "field_id", "field_value", "value_hash"])

    def test_opening_it_again_keeps_everything(self):
        self.register()
        again = Store(self.path)
        self.assertEqual(again.key_map(), {"epic:1": "TRASH-12"})
        self.assertEqual(again.schema_version, SCHEMA_VERSION)

    def test_a_database_from_a_newer_version_is_refused_clearly(self):
        conn = sqlite3.connect(self.path)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        conn.close()
        with self.assertRaises(StoreError) as cm:
            Store(self.path)
        self.assertIn("newer version", str(cm.exception))

    def test_counts(self):
        self.register()
        self.assertEqual(self.store.counts()["issue_map"], 1)


class WhenTheFileIsDeleted(StoreCase):
    """Deleting workitems.db is safe: the app builds a fresh one. What was in it is gone."""

    EMPTY = {"issue_map": 0, "pending_ref": 0, "pending_link": 0, "snapshot": 0, "snapshot_field": 0}

    def populate(self):
        self.register(1)
        self.store.add_pending_ref("epic:1", "epic:7")
        self.store.record_snapshot(10051, "TRASH-12", "created", {"summary": "x"})

    def test_deleted_before_the_app_starts(self):
        self.populate()
        self.path.unlink()
        fresh = Store(self.path)
        self.assertTrue(self.path.is_file())
        self.assertEqual((fresh.schema_version, fresh.counts()), (SCHEMA_VERSION, self.EMPTY))

    def test_deleted_while_the_app_is_running(self):
        """The same Store object, used again after the file disappears: no 'no such table'."""
        self.populate()
        self.path.unlink()
        self.assertEqual(self.store.key_map(), {})  # a read
        self.assertEqual(self.store.counts(), self.EMPTY)
        self.assertTrue(self.path.is_file())
        self.register(2)  # and writes work, into the fresh database
        self.assertEqual(self.store.key_map(), {"epic:2": "TRASH-13"})

    def test_a_write_straight_after_deletion_works(self):
        self.populate()
        self.path.unlink()
        self.assertTrue(self.store.add_pending_ref("epic:3", "epic:4"))
        self.assertEqual(self.store.pending_refs(), [("epic:3", "epic:4")])

    def test_deleted_with_its_folder(self):
        self.populate()
        self.path.unlink()
        self.path.parent.rmdir()
        self.assertEqual(self.store.key_map(), {})
        self.assertTrue(self.path.is_file())

    def test_an_empty_file_left_behind_is_rebuilt(self):
        self.path.unlink()
        self.path.write_bytes(b"")
        self.assertEqual(Store(self.path).counts(), self.EMPTY)
        self.path.write_bytes(b"")  # emptied while running
        self.assertEqual(self.store.counts(), self.EMPTY)

    def test_the_old_data_is_gone_not_resurrected(self):
        self.populate()
        self.path.unlink()
        fresh = Store(self.path)
        self.assertIsNone(fresh.issue("epic:1"))
        self.assertIsNone(fresh.latest_snapshot(10051))
        self.assertEqual(fresh.pending_refs(), [])

    def test_the_fresh_database_enforces_the_same_rules(self):
        self.populate()
        self.path.unlink()
        self.register(1)
        with self.assertRaises(AlreadyRegistered):
            self.register(1, key="TRASH-50", jid=99999)  # duplicate protection is back from the first write


class IssueMap(StoreCase):
    def test_register_and_read_back(self):
        rec = self.register(1)
        self.assertEqual((rec.canonical, rec.proposed, rec.issue_type, rec.project, rec.jira_key, rec.jira_id),
                         ("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-12", "10051"))
        self.assertEqual(rec.created_at, "2026-10-04T12:00:00.000000+00:00")
        self.assertTrue(uuid.UUID(rec.upload_id))  # a GUID, as README v5 asks for the upload id
        self.assertEqual(self.store.issue("epic:1"), rec)
        self.assertEqual(self.store.issue_by_key("TRASH-12"), rec)
        self.assertIsNone(self.store.issue("epic:9"))
        self.assertIsNone(self.store.issue_by_key("TRASH-99"))

    def test_the_id_is_kept_as_text_whatever_it_was_given_as(self):
        self.assertEqual(self.register(1, jid=10051).jira_id, "10051")

    def test_key_map_is_ready_for_render(self):
        self.register(1)
        self.register(2)
        self.assertEqual(self.store.key_map(), {"epic:1": "TRASH-12", "epic:2": "TRASH-13"})
        self.assertEqual(keys.render("see @@Epic-02@@ and PROJ-Epic-01 and @@Epic-09@@", self.store.key_map()),
                         "see TRASH-13 and TRASH-12 and @@Epic-09@@")

    def test_registering_the_same_pair_again_changes_nothing(self):
        first = self.register(1)
        self.clock.advance(hours=1)
        again = self.register(1)
        self.assertEqual(again, first)  # same upload id and created_at: nothing was rewritten
        self.assertEqual(len(self.store.issues()), 1)

    def test_a_proposed_key_cannot_be_registered_as_a_second_issue(self):
        """This is how a duplicate create would show up."""
        self.register(1)
        with self.assertRaises(AlreadyRegistered) as cm:
            self.register(1, key="TRASH-50", jid=99999)
        self.assertIn("already registered as TRASH-12", str(cm.exception))
        self.assertEqual(self.store.key_map(), {"epic:1": "TRASH-12"})

    def test_a_jira_issue_cannot_belong_to_two_proposed_keys(self):
        self.register(1)
        with self.assertRaises(StoreError) as cm:
            self.register(2, key="TRASH-12", jid=77777)
        self.assertIn("different proposed key", str(cm.exception))
        with self.assertRaises(StoreError):
            self.register(3, key="TRASH-99", jid=10051)  # the id is taken too

    def test_spellings_of_a_key_are_one_row(self):
        for spelling in ("@@Epic-03@@", "PROJ-Epic-03", "@@Epic-3@@"):
            token = keys.parse_key(spelling)
            self.store.register_issue(token.canonical, token.text, "Epic", "TRASH", "TRASH-14", 10053)
        self.assertEqual(len(self.store.issues()), 1)
        self.assertEqual(self.store.issue(keys.parse_key("PROJ-Epic-03").canonical).jira_key, "TRASH-14")

    def test_issues_are_listed_in_creation_order(self):
        self.register(2)
        self.clock.advance(seconds=1)
        self.register(1)
        self.assertEqual([i.canonical for i in self.store.issues()], ["epic:2", "epic:1"])

    def test_survives_a_restart(self):
        self.register(1)
        self.assertEqual(Store(self.path).issue("epic:1").jira_key, "TRASH-12")


class PendingRefs(StoreCase):
    def test_both_directions_are_answerable(self):
        """Epic 1's text mentions Epic 7 and Epic 17, which do not exist yet."""
        self.assertTrue(self.store.add_pending_ref("epic:1", "epic:7"))
        self.assertTrue(self.store.add_pending_ref("epic:1", "epic:17"))
        self.assertTrue(self.store.add_pending_ref("epic:2", "epic:7"))
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:17", "epic:7"])
        self.assertEqual(self.store.pending_sources_for("epic:7"), ["epic:1", "epic:2"])  # who to update when Epic 7 is created
        self.assertEqual(self.store.pending_sources_for("epic:17"), ["epic:1"])
        self.assertEqual(self.store.pending_sources_for("epic:99"), [])

    def test_recording_twice_is_harmless(self):
        self.assertTrue(self.store.add_pending_ref("epic:1", "epic:7"))
        self.assertFalse(self.store.add_pending_ref("epic:1", "epic:7"))
        self.assertEqual(self.store.pending_refs(), [("epic:1", "epic:7")])

    def test_resolving_removes_it_from_the_pending_lists_but_keeps_the_record(self):
        self.store.add_pending_ref("epic:1", "epic:7")
        self.assertTrue(self.store.resolve_pending_ref("epic:1", "epic:7"))
        self.assertEqual(self.store.pending_refs(), [])
        self.assertEqual(self.store.pending_sources_for("epic:7"), [])
        row = self.sql("SELECT status, resolved_at FROM pending_ref")[0]
        self.assertEqual((row["status"], row["resolved_at"]), ("resolved", "2026-10-04T12:00:00.000000+00:00"))
        self.assertFalse(self.store.resolve_pending_ref("epic:1", "epic:7"))  # already done
        self.assertFalse(self.store.add_pending_ref("epic:1", "epic:7"))  # and not reopened by recording it again

    def test_one_resolved_does_not_touch_the_others(self):
        self.store.add_pending_ref("epic:1", "epic:7")
        self.store.add_pending_ref("epic:1", "epic:17")
        self.store.resolve_pending_ref("epic:1", "epic:7")
        self.assertEqual(self.store.pending_targets_of("epic:1"), ["epic:17"])

    def test_survives_a_restart(self):
        self.store.add_pending_ref("epic:1", "epic:7")
        self.assertEqual(Store(self.path).pending_refs(), [("epic:1", "epic:7")])


class PendingLinks(StoreCase):
    def test_a_link_waits_until_both_ends_exist(self):
        link = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        self.assertEqual(self.store.ready_links(), [])
        self.assertEqual([w["id"] for w in self.store.waiting_links()], [link])
        self.register(1, key="TRASH-21", jid=1, kind="Story")  # story:3:1
        self.assertEqual(self.store.ready_links(), [])  # one end is not enough
        self.store.register_issue("story:3:2", "@@Story-03-02@@", "Story", "TRASH", "TRASH-22", 2)
        (ready,) = self.store.ready_links()
        self.assertEqual((ready.id, ready.link_type, ready.inward_key, ready.outward_key), (link, "Blocks", "TRASH-22", "TRASH-21"))
        self.assertEqual(self.store.waiting_links(), [])

    def test_recording_the_same_link_twice_returns_the_first(self):
        a = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        b = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        self.assertEqual(a, b)
        self.assertEqual(len(self.store.links()), 1)
        self.assertNotEqual(a, self.store.add_pending_link("Relates", "story:3:2", "story:3:1"))

    def test_created_and_failed_links_are_no_longer_ready(self):
        self.register(1, key="TRASH-21", jid=1, kind="Story")
        self.store.register_issue("story:3:2", "@@Story-03-02@@", "Story", "TRASH", "TRASH-22", 2)
        ok = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        bad = self.store.add_pending_link("Relates", "story:3:2", "story:3:1")
        self.store.mark_link(ok, "created")
        self.store.mark_link(bad, "failed", "400 link type not found")
        self.assertEqual(self.store.ready_links(), [])
        self.assertEqual([l["status"] for l in self.store.links()], ["created", "failed"])
        self.assertEqual(self.store.links("failed")[0]["message"], "400 link type not found")
        self.assertIsNotNone(self.store.links("created")[0]["done_at"])

    def test_a_failed_link_can_be_put_back_to_pending(self):
        self.register(1, key="TRASH-21", jid=1, kind="Story")
        self.store.register_issue("story:3:2", "@@Story-03-02@@", "Story", "TRASH", "TRASH-22", 2)
        link = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        self.store.mark_link(link, "failed", "boom")
        self.store.mark_link(link, "pending")
        self.assertEqual(len(self.store.ready_links()), 1)
        self.assertIsNone(self.store.links()[0]["done_at"])

    def test_bad_status_and_unknown_id_are_refused(self):
        link = self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        with self.assertRaises(StoreError):
            self.store.mark_link(link, "done")
        with self.assertRaises(StoreError):
            self.store.mark_link(999, "created")

    def test_survives_a_restart(self):
        self.store.add_pending_link("Blocks", "story:3:2", "story:3:1")
        self.assertEqual(len(Store(self.path).links("pending")), 1)


class Snapshots(StoreCase):
    FIELDS = {"summary": "Platform Foundation", "description": {"version": 1, "type": "doc", "content": []},
              "parent": None, "customfield_10050": "Phase 1"}

    def snap(self, event="created", **over):
        return self.store.record_snapshot(10051, "TRASH-12", event, {**self.FIELDS, **over})

    def test_one_parent_record_and_one_child_per_managed_field(self):
        s = self.snap()
        self.assertEqual(self.sql("SELECT issue_id, issue_key, event FROM snapshot"), [{"issue_id": "10051", "issue_key": "TRASH-12", "event": "created"}])
        self.assertEqual({r["field_id"] for r in self.sql("SELECT field_id FROM snapshot_field")}, set(self.FIELDS))
        self.assertEqual(set(s.fields), set(self.FIELDS))

    def test_the_uid_is_a_guid_and_the_date_is_utc_with_microseconds(self):
        s = self.snap()
        self.assertEqual(str(uuid.UUID(s.uid)), s.uid)
        self.assertRegex(s.entry_date, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00$")

    def test_values_are_stored_exactly_as_canonical_json_with_their_sha256(self):
        s = self.snap()
        for field_id, value in self.FIELDS.items():
            text = canonical_json(value)
            self.assertEqual(s.fields[field_id].value_text, text)
            self.assertEqual(s.fields[field_id].value_hash, hashlib.sha256(text.encode("utf-8")).hexdigest())
            self.assertEqual(s.fields[field_id].value, value)  # and it reads back as what it was

    def test_an_empty_field_is_recorded_as_null_not_skipped(self):
        s = self.snap()
        self.assertEqual(s.fields["parent"].value_text, "null")
        self.assertIsNone(s.fields["parent"].value)

    def test_the_hash_does_not_depend_on_key_order(self):
        a = canonical_json({"b": 1, "a": {"y": 2, "x": 3}})
        b = canonical_json({"a": {"x": 3, "y": 2}, "b": 1})
        self.assertEqual((a, value_hash(a)), (b, value_hash(b)))

    def test_text_is_kept_as_it_is_not_escaped(self):
        text = canonical_json("Äpfel § 4 — “quoted” {noformat}")
        self.assertIn("Äpfel", text)
        self.assertEqual(self.snap(summary="Äpfel § 4").fields["summary"].value, "Äpfel § 4")

    def test_every_write_adds_a_snapshot_and_none_is_replaced(self):
        first = self.snap("created")
        self.clock.advance(minutes=5)
        second = self.snap("updated", summary="Reworded")
        history = self.store.snapshot_history(10051)
        self.assertEqual([s.uid for s in history], [first.uid, second.uid])
        self.assertEqual([s.event for s in history], ["created", "updated"])
        self.assertEqual(history[0].fields["summary"].value, "Platform Foundation")  # the first is untouched
        self.assertEqual(history[1].fields["summary"].value, "Reworded")

    def test_the_latest_snapshot_is_the_baseline_whatever_its_event(self):
        self.snap("created")
        self.clock.advance(minutes=1)
        observed = self.snap("observed", summary="Someone's edit")
        self.assertEqual(self.store.latest_snapshot(10051).uid, observed.uid)
        self.assertIsNone(self.store.latest_snapshot(99999))

    def test_issues_do_not_mix(self):
        self.snap()
        self.store.record_snapshot(10052, "TRASH-13", "created", {"summary": "Other"})
        self.assertEqual(len(self.store.snapshot_history(10051)), 1)
        self.assertEqual(self.store.latest_snapshot(10052).issue_key, "TRASH-13")

    def test_two_writes_in_the_same_instant_are_still_ordered(self):
        a = self.snap()
        b = self.snap(summary="again")  # the clock has not moved
        self.assertLess(a.entry_date, b.entry_date)
        self.assertEqual(self.store.latest_snapshot(10051).uid, b.uid)

    def test_a_clock_that_goes_backwards_cannot_reorder_the_history(self):
        a = self.snap()
        self.clock.advance(hours=-3)
        b = self.snap(summary="later in truth")
        self.assertLess(a.entry_date, b.entry_date)
        self.assertEqual(self.store.latest_snapshot(10051).uid, b.uid)

    def test_issue_id_and_entry_date_are_unique(self):
        s = self.snap()
        conn = sqlite3.connect(self.path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO snapshot (uid, issue_id, issue_key, entry_date, event) VALUES (?, ?, ?, ?, ?)",
                             (str(uuid.uuid4()), "10051", "TRASH-12", s.entry_date, "updated"))
        finally:
            conn.close()

    def test_a_field_row_cannot_exist_without_its_snapshot(self):
        conn = sqlite3.connect(self.path)
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO snapshot_field (uid, field_id, field_value, value_hash) VALUES ('nope', 'summary', '1', 'x')")
        finally:
            conn.close()

    def test_the_event_must_be_one_of_the_four(self):
        for event in ("created", "updated", "observed", "adopted"):
            self.snap(event)
            self.clock.advance(seconds=1)
        with self.assertRaises(StoreError) as cm:
            self.snap("edited")
        self.assertIn("created, updated, observed, adopted", str(cm.exception))
        self.assertEqual(len(self.store.snapshot_history(10051)), 4)  # the refused one left nothing behind

    def test_an_adopted_snapshot_is_a_baseline_and_an_observed_one_is_not(self):
        from jwi.core.store import BASELINE_EVENTS
        self.assertEqual(BASELINE_EVENTS, ("created", "updated", "adopted"))
        adopted = self.snap("adopted")
        self.clock.advance(seconds=1)
        self.snap("observed", summary="a person's edit")
        self.assertEqual(self.store.latest_snapshot(10051, events=BASELINE_EVENTS).uid, adopted.uid)
        self.assertEqual(self.store.latest_snapshot(10051).event, "observed")

    def test_survives_a_restart(self):
        s = self.snap()
        back = Store(self.path).latest_snapshot(10051)
        self.assertEqual((back.uid, back.entry_date, back.event), (s.uid, s.entry_date, "created"))
        self.assertEqual(back.fields["customfield_10050"].value, "Phase 1")


class AdoptionNotes(StoreCase):
    def test_a_field_policy_is_recorded_and_read_back_per_issue(self):
        self.store.set_field_policy(10051, "description", "formatting")
        self.store.set_field_policy(10051, "customfield_10050", "diverged")
        self.store.set_field_policy(10052, "description", "diverged")
        self.assertEqual(self.store.field_policies(10051), {"description": "formatting", "customfield_10050": "diverged"})
        self.assertEqual(self.store.field_policies("10052"), {"description": "diverged"})
        self.assertEqual(self.store.field_policies(99999), {})

    def test_a_policy_can_be_replaced_and_cleared(self):
        self.store.set_field_policy(10051, "description", "formatting")
        self.store.set_field_policy(10051, "description", "diverged")
        self.assertEqual(self.store.field_policies(10051), {"description": "diverged"})
        self.store.clear_field_policy(10051, "description")
        self.assertEqual(self.store.field_policies(10051), {})

    def test_only_the_two_policies_exist(self):
        with self.assertRaises(StoreError) as cm:
            self.store.set_field_policy(10051, "description", "ignore")
        self.assertIn("formatting, diverged", str(cm.exception))

    def test_declined_matches_are_remembered_per_epic_and_issue(self):
        self.assertTrue(self.store.decline_match("epic:3", 10053, "TRASH-23"))
        self.assertFalse(self.store.decline_match("epic:3", 10053, "TRASH-23"))  # already on record
        self.store.decline_match("epic:3", 10099, "TRASH-30")
        self.store.decline_match("epic:4", 10053, "TRASH-23")
        self.assertEqual(self.store.declined_issue_ids("epic:3"), {"10053", "10099"})
        self.assertEqual(self.store.declined_issue_ids("epic:4"), {"10053"})
        self.assertEqual(self.store.declined_issue_ids("epic:9"), set())

    def test_there_is_no_way_to_undo_a_decline_through_the_store(self):
        self.assertFalse(any("undecline" in n or "remove_decline" in n or "forget" in n for n in dir(self.store.__class__)
                             + [m for m in dir(__import__("jwi.core.store", fromlist=["Ops"]).Ops)]))

    def test_both_survive_a_restart(self):
        self.store.set_field_policy(10051, "description", "formatting")
        self.store.decline_match("epic:3", 10053, "TRASH-23")
        again = Store(self.path)
        self.assertEqual(again.field_policies(10051), {"description": "formatting"})
        self.assertEqual(again.declined_issue_ids("epic:3"), {"10053"})


class Transactions(StoreCase):
    def test_a_group_of_operations_happens_all_or_nothing(self):
        with self.assertRaises(RuntimeError):
            with self.store.tx() as t:
                t.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-12", 10051)
                t.record_snapshot(10051, "TRASH-12", "created", {"summary": "x"})
                raise RuntimeError("boom")
        self.assertEqual(self.store.counts(), {"issue_map": 0, "pending_ref": 0, "pending_link": 0, "snapshot": 0, "snapshot_field": 0})

    def test_a_group_that_succeeds_is_kept(self):
        with self.store.tx() as t:
            t.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-12", 10051)
            t.record_snapshot(10051, "TRASH-12", "created", {"summary": "x"})
            t.add_pending_ref("epic:2", "epic:1")
        self.assertEqual(self.store.counts()["issue_map"], 1)
        self.assertEqual(self.store.counts()["snapshot_field"], 1)

    def test_a_refused_snapshot_leaves_no_half_written_record(self):
        with self.assertRaises(StoreError):
            self.store.record_snapshot(10051, "TRASH-12", "bogus", {"summary": "x"})
        self.assertEqual(self.store.counts()["snapshot"], 0)

    def test_two_stores_on_one_file_see_each_others_writes(self):
        other = Store(self.path)
        self.store.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "TRASH-12", 10051)
        other.add_pending_ref("epic:2", "epic:1")
        self.assertEqual(other.issue("epic:1").jira_key, "TRASH-12")
        self.assertEqual(self.store.pending_sources_for("epic:1"), ["epic:2"])

    def test_unknown_attributes_are_not_operations(self):
        with self.assertRaises(AttributeError):
            self.store.drop_everything()
        with self.assertRaises(AttributeError):
            self.store._connect_private_thing


class WhereTheFileLives(unittest.TestCase):
    def test_the_database_is_git_ignored_and_the_existing_rules_survived(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for rule in ("workitems.db", "workitems.db-journal", ".vs/*", ".venv/", "*.pyc", ".env.*", "config.json"):
            self.assertIn(rule, lines)  # each on a line of its own
        self.assertFalse([ln for ln in lines if ln.startswith(".vs/*") and ln != ".vs/*"])  # nothing glued on

    def test_git_really_ignores_it(self):
        import subprocess
        result = subprocess.run(["git", "check-ignore", "-q", "workitems.db"], cwd=ROOT)
        self.assertEqual(result.returncode, 0)

    def test_the_default_location_is_beside_the_app(self):
        from jwi.core.settings import Settings
        self.assertEqual(Settings(ROOT).database_path, ROOT / "workitems.db")


if __name__ == "__main__":
    unittest.main()
