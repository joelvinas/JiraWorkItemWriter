"""Creating Stories under an Epic, their links, and "deleted in Jira", against the stateful fake Jira in BOTH styles:
TRASH (company-managed) and DROP (team-managed). No network."""

import copy
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jwi.flows import snapshots  # noqa: E402
from jwi.core.adf import adf_to_text  # noqa: E402
from jwi.flows.epic_flow import EpicFlow, gone_message  # noqa: E402
from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import WRITER_EMAIL, complete_site  # noqa: E402
from jwi.fields.field_discovery import cache_from, discover  # noqa: E402
from jwi.flows.intake import IntakeError, parse_epics, parse_story_set  # noqa: E402
from jwi.access.jira_client import JiraClient  # noqa: E402
from jwi.access.jira_payload import load_field_map  # noqa: E402
from jwi.core.settings import Credentials  # noqa: E402
from jwi.core.store import Store, StoreError  # noqa: E402
from jwi.flows.story_flow import STANDARD_WORDS, StoryFlow, check_story_gate, describe_link, link_body, parent_key_of  # noqa: E402
from test_epic_flow import epic_dict  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

FIELD_MAP = load_field_map(ROOT / "field_map.json")
STYLES = ("TRASH", "DROP")


def both_config():
    cfg = copy.deepcopy(trash_config())
    cfg["projects"]["DROP"] = copy.deepcopy(cfg["projects"]["TRASH"])
    return cfg


def story_text(n, epic=3, parent="TRASH-1", summary=None, description="As a user, I want it.", deps=None, **over):
    data = {"key": f"@@Story-{epic:02d}-{n:02d}@@", "parent": parent, "summary": summary or f"Story {n}", "description": description,
            "acceptance_criteria": "Feature: x\n  Scenario: y\n    Given z\n", "implementation_prompt": "You are an engineer.\n",
            "technical_architectural_guardrails": "- one handler\n", "unit_integration_test_specifications": "| # | Case |\n|---|---|\n| 1 | a |\n",
            "dependencies": deps or []}
    data.update(over)
    return yaml.safe_dump({"jira_fields": {k: v for k, v in data.items() if v is not None}}, allow_unicode=True, sort_keys=False)


def dep(link_type, inward, outward):
    return {"link_type": link_type, "inward_issue": inward, "outward_issue": outward}


def sset_of(*texts):
    return parse_story_set([(f"{n}.md", t) for n, t in enumerate(texts, 1)])


class World(unittest.TestCase):
    """A fake Jira with both projects, a throwaway database, a registered Epic (made by the Epic flow) in `PROJECT`."""

    PROJECT = "TRASH"

    def setUp(self):
        self.site = complete_site(team_project=True)
        self.site.__enter__()
        self.addCleanup(self.site.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dbpath = Path(tmp.name) / "workitems.db"
        self.config = both_config()
        self.client = JiraClient(Credentials("writer", WRITER_EMAIL, "tok", CLOUD_ID), gateway=self.site.gateway, sleep=lambda s: None)
        self.addCleanup(self.client.close)
        self.cache = cache_from(discover(self.client, self.config))
        self.store = Store(self.dbpath)
        self.epics = EpicFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, self.PROJECT)
        self.flow = StoryFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, self.PROJECT)
        self.epic_key = self.make_epic()
        self.site.fake.requests.clear()

    def make_epic(self, n=3):
        file = parse_epics(yaml.safe_dump({"epics": [epic_dict(n)]}, allow_unicode=True, sort_keys=False))
        result = self.epics.create(file.epics[0], file)
        self.assertEqual(result.status, "created", result.message)
        return result.jira_key

    def stories(self, *texts):
        return sset_of(*texts)

    def gate(self, sset):
        return check_story_gate(self.client, self.store, self.config, self.PROJECT, sset)

    def text(self, key, field="description"):
        return adf_to_text(self.site.issues[key]["fields"][field])

    def posts(self, prefix):
        return [r for r in self.site.fake.requests if r["method"] == "POST" and r["rest"].startswith(prefix)]


class OnTrash(World):
    PROJECT = "TRASH"


class OnDrop(World):
    PROJECT = "DROP"


# ---------------------------------------------------------------------------------------- the gate
class GateTests:
    def one(self, **kw):
        return self.stories(story_text(1, parent=self.epic_key, **kw))

    def test_a_ready_project_passes_with_the_parents_details(self):
        gate = self.gate(self.one())
        self.assertTrue(gate.ok, gate.reasons)
        self.assertEqual((gate.parent["key"], gate.parent["type"], gate.parent["hierarchy_level"]), (self.epic_key, "Epic", 1))
        self.assertEqual(gate.notes, [])

    def test_the_story_and_epic_type_ids_come_from_this_projects_own_metadata(self):
        gate = self.gate(self.one())
        expected = {"TRASH": ("10017", "10000"), "DROP": ("10053", "10052")}[self.PROJECT]
        projects = gate.result["projects"][self.PROJECT]["issue_types"]
        self.assertEqual((projects["Story"]["id"], projects["Epic"]["id"]), expected)
        self.assertEqual((self.flow.issue_type_id, self.cache["projects"][self.PROJECT]["issue_types"]["Epic"]["id"]), expected)

    def test_a_parent_that_is_not_created_yet_says_to_create_that_epic_first(self):
        gate = self.gate(self.stories(story_text(1, epic=9, parent="@@Epic-09@@")))
        self.assertFalse(gate.ok)
        self.assertIn("has not been created in Jira yet", gate.reasons[0])

    def test_a_proposed_parent_key_is_mapped_through_the_database(self):
        sset = self.stories(story_text(1, parent="@@Epic-03@@"))
        gate = self.gate(sset)
        self.assertTrue(gate.ok, gate.reasons)
        self.assertEqual(gate.parent["key"], self.epic_key)
        self.assertEqual(parent_key_of(sset.stories[0], self.store), (self.epic_key, "epic:3"))

    def test_a_parent_jira_cannot_find_is_not_found_or_not_visible(self):
        gate = self.gate(self.stories(story_text(1, parent=f"{self.PROJECT}-999")))
        self.assertFalse(gate.ok)
        self.assertIn("not found, or is not visible to the writer account", gate.reasons[0])
        self.assertFalse(gate.parent_gone)

    def test_a_registered_parent_that_was_deleted_says_so_with_both_keys(self):
        self.site.delete_issue(self.epic_key)
        gate = self.gate(self.stories(story_text(1, parent="@@Epic-03@@")))
        self.assertFalse(gate.ok)
        self.assertTrue(gate.parent_gone)
        self.assertEqual(gate.parent_canonical, "epic:3")
        self.assertIn(gone_message("@@Epic-03@@", self.epic_key), gate.reasons)
        self.assertIn("registered here as", gate.reasons[0])

    def test_a_parent_that_is_not_an_epic_is_refused(self):
        made = self.flow.create(self.stories(story_text(1, parent=self.epic_key)).stories[0], self.stories(story_text(1, parent=self.epic_key)))
        self.assertEqual(made.status, "created")
        gate = self.gate(self.stories(story_text(2, parent=made.jira_key)))
        self.assertFalse(gate.ok)
        self.assertIn("is a Story, not an Epic", gate.reasons[0])

    def test_a_parent_in_another_project_is_refused(self):
        other = "DROP" if self.PROJECT == "TRASH" else "TRASH"
        gate = self.gate(self.stories(story_text(1, parent=f"{other}-1")))
        self.assertFalse(gate.ok)
        self.assertIn(f"is not in project {self.PROJECT}", gate.reasons[0])

    def test_hierarchy_level_is_a_cross_check_and_is_skipped_when_jira_omits_it(self):
        self.site.omit_hierarchy_level = True
        gate = self.gate(self.one())
        self.assertTrue(gate.ok, gate.reasons)  # the type id decides
        self.assertIn("did not say the parent's hierarchy level", gate.notes[0])

    def test_an_epic_type_with_the_wrong_hierarchy_level_is_refused(self):
        types = self.site.drop_types if self.PROJECT == "DROP" else self.site.types
        next(t for t in types if t["name"] == "Epic")["hierarchyLevel"] = 2
        gate = self.gate(self.one())
        self.assertFalse(gate.ok)
        self.assertIn("hierarchy level 2", gate.reasons[0])

    def test_parent_missing_from_the_story_create_metadata_is_reported(self):
        self.site.parent_unavailable = True
        gate = self.gate(self.one())
        self.assertFalse(gate.ok)
        self.assertTrue(any("does not offer `parent`" in r for r in gate.reasons))

    def test_a_story_field_off_the_layout_stops_the_stories_of_that_project_only(self):
        if self.PROJECT != "DROP":
            self.skipTest("layouts exist only on the team-managed project")
        self.site.drop_layout["10053"].discard(self.site.field_id("Acceptance Criteria"))
        gate = self.gate(self.one())
        self.assertFalse(gate.ok)
        self.assertTrue(any("'Acceptance Criteria' is not on the Story layout" in r for r in gate.reasons))

    def test_an_unknown_link_type_is_refused_with_the_ones_jira_has(self):
        gate = self.gate(self.stories(story_text(1, parent=self.epic_key, deps=[dep("Blokcs", "@@Story-03-01@@", "@@Story-03-02@@")])))
        self.assertFalse(gate.ok)
        self.assertIn("'Blokcs'", gate.reasons[0])
        self.assertIn("Blocks", gate.reasons[0])

    def test_a_depends_dependency_is_refused_before_any_write_because_the_site_has_no_such_type(self):
        # The Mise spec's link table lists "Depends"; the site's types are Blocks, Cloners, Duplicate and Relates.
        sset = self.stories(story_text(1, parent=self.epic_key, deps=[dep("Depends", "@@Story-03-01@@", "@@Story-03-02@@")]),
                            story_text(2, parent=self.epic_key))
        self.assertEqual(sset.stories[0].dependencies[0].link_type, "Depends")  # the file itself is accepted
        gate = self.gate(sset)
        self.assertFalse(gate.ok)
        self.assertIn("'Depends'", gate.reasons[0])
        self.assertIn("does not exist in Jira", gate.reasons[0])
        for real in ("Blocks", "Cloners", "Duplicate", "Relates"):
            self.assertIn(real, gate.reasons[0])
        self.assertEqual([r for r in self.site.fake.requests if r["method"] != "GET"], [])

    def test_a_known_link_type_passes(self):
        gate = self.gate(self.stories(story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")])))
        self.assertTrue(gate.ok, gate.reasons)
        self.assertIn("Blocks", gate.link_types)

    def test_link_types_that_cannot_be_read_are_a_note_not_a_stop(self):
        self.site.fake.rules.insert(0, {"method": "GET", "prefix": "3/issueLinkType", "responses": [(403, {"errorMessages": ["no"]})], "used": 0})
        gate = self.gate(self.stories(story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")])))
        self.assertTrue(gate.ok, gate.reasons)
        self.assertTrue(any("was not checked" in n for n in gate.notes))

    def test_the_gate_only_reads(self):
        self.gate(self.one())
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})


class ParentBeforeSearchTests:
    """An empty search result cannot tell "no duplicates" from "no such parent", so the search must never run first."""

    def searches(self):
        return [r for r in self.site.fake.requests if r["rest"] == "3/search/jql"]

    def break_parent(self, how):
        if how == "deleted":
            self.site.delete_issue(self.epic_key)
        return self.epic_key if how == "deleted" else f"{self.PROJECT}-9999"

    def test_the_flow_itself_never_searches_when_the_parent_is_gone_or_missing(self):
        for how in ("deleted", "missing"):
            parent = self.break_parent(how)
            sset = self.stories(story_text(1, parent=parent))
            self.site.fake.requests.clear()
            prep = self.flow.prepare(sset.stories[0], sset)
            self.assertEqual(prep.status, "blocked", how)
            self.assertEqual(self.searches(), [], how)
            self.assertEqual([r for r in self.site.fake.requests if r["method"] != "GET"], [])
            made = self.flow.create(sset.stories[0], sset)
            self.assertEqual((made.status, self.searches()), ("blocked", []), how)

    def test_the_gate_reads_the_parent_and_only_then_the_flow_searches(self):
        sset = self.stories(story_text(1, parent=self.epic_key))
        self.site.fake.requests.clear()
        self.gate(sset)
        self.flow.prepare(sset.stories[0], sset)
        order = [r["rest"] for r in self.site.fake.requests]
        parent_read = next(i for i, r in enumerate(order) if r == f"3/issue/{self.epic_key}")
        first_search = next(i for i, r in enumerate(order) if r == "3/search/jql")
        self.assertLess(parent_read, first_search)

    def test_a_parent_deleted_in_jira_is_reported_with_both_keys_not_as_no_duplicates(self):
        self.site.delete_issue(self.epic_key)
        sset = self.stories(story_text(1, parent="@@Epic-03@@"))
        prep = self.flow.prepare(sset.stories[0], sset)
        self.assertEqual(prep.status, "blocked")
        self.assertIn("registered here as", prep.problems[0])
        self.assertEqual(prep.duplicates, [])


class ParentBeforeSearchOnTrash(ParentBeforeSearchTests, OnTrash):
    pass


class ParentBeforeSearchOnDrop(ParentBeforeSearchTests, OnDrop):
    pass


class GateOnTrash(GateTests, OnTrash):
    pass


class GateOnDrop(GateTests, OnDrop):
    pass


# ---------------------------------------------------------------------------------------- creating
class CreateTests:
    def setUp(self):
        super().setUp()
        self.sset = self.stories(story_text(1, parent=self.epic_key), story_text(2, parent=self.epic_key))

    def test_a_story_is_created_under_its_epic_with_every_field(self):
        r = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual(r.status, "created", r.message)
        issue = self.site.issues[r.jira_key]
        self.assertEqual(issue["fields"]["parent"], {"key": self.epic_key})
        self.assertEqual(issue["fields"]["project"], {"key": self.PROJECT})
        self.assertEqual(issue["fields"]["issuetype"]["id"], self.flow.issue_type_id)
        self.assertEqual(self.text(r.jira_key, self.site.field_id("Acceptance Criteria")), "Feature: x\n  Scenario: y\n    Given z")
        self.assertEqual(self.text(r.jira_key), "As a user, I want it.")

    def test_it_is_registered_with_a_created_snapshot_that_includes_the_parent(self):
        r = self.flow.create(self.sset.stories[0], self.sset)
        rec = self.store.issue("story:3:1")
        self.assertEqual((rec.jira_key, rec.issue_type, rec.project), (r.jira_key, "Story", self.PROJECT))
        (snap,) = self.store.snapshot_history(rec.jira_id)
        self.assertEqual(snap.event, "created")
        self.assertEqual(snap.fields["parent"].value, self.epic_key)

    def test_the_preview_is_exactly_what_is_sent(self):
        prep = self.flow.prepare(self.sset.stories[0], self.sset)
        r = self.flow.create(self.sset.stories[0], self.sset)
        created = [q for q in self.site.fake.requests if q["method"] == "POST" and q["rest"] == "3/issue"]
        self.assertEqual(created[-1]["body"], prep.body)
        self.assertEqual(prep.body["fields"]["parent"], {"key": self.epic_key})
        self.assertEqual(r.status, "created")

    def test_creating_twice_makes_one_story(self):
        self.flow.create(self.sset.stories[0], self.sset)
        again = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual(again.status, "created")
        self.assertIn("already created", again.message)
        self.assertEqual(len(self.posts("3/issue")), 1)

    def test_a_lost_database_makes_the_next_create_stop_as_a_duplicate_until_insisted_on(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        self.dbpath.unlink()
        stopped = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual((stopped.status, [d["key"] for d in stopped.duplicates]), ("duplicate", [first.jira_key]))
        forced = self.flow.create(self.sset.stories[0], self.sset, allow_duplicate=True)
        self.assertEqual(forced.status, "created")

    def test_the_duplicate_search_is_under_the_parent_with_the_key_quoted(self):
        self.flow.create(self.sset.stories[0], self.sset)
        (search,) = [r for r in self.site.fake.requests if r["rest"] == "3/search/jql"][:1]
        self.assertIn(f'project = "{self.PROJECT}"', search["query"]["jql"])
        self.assertIn(f'parent = "{self.epic_key}"', search["query"]["jql"])

    def test_a_story_with_the_same_summary_under_another_epic_is_not_a_duplicate(self):
        other_epic = self.make_epic(4)
        self.flow.create(self.stories(story_text(1, parent=other_epic)).stories[0], self.stories(story_text(1, parent=other_epic)))
        r = self.flow.create(self.sset.stories[0], self.sset)  # same summary "Story 1", different parent
        self.assertEqual(r.status, "created", r.message)

    def test_a_search_that_cannot_run_blocks_the_create_until_insisted_on(self):
        self.site.fail_search = (403, {"errorMessages": ["The search is not allowed."]})
        r = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual((r.status, r.duplicate_unchecked), ("duplicate_unchecked", True))
        self.assertIn("could not run", r.message)
        self.assertEqual(self.posts("3/issue"), [])
        forced = self.flow.create(self.sset.stories[0], self.sset, allow_duplicate=True)
        self.assertEqual(forced.status, "created")

    def test_jiras_own_refusal_is_shown_as_it_is_and_never_retried(self):
        self.site.reject_parent = (400, {"errorMessages": [], "errors": {"parent": "Parent work item cannot hold this type here."}})
        r = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual((r.status, r.maybe_created), ("failed", False))
        self.assertEqual(r.message, "Jira answered 400: parent: Parent work item cannot hold this type here.")
        self.assertEqual(len(self.posts("3/issue")), 1)
        self.assertIsNone(self.store.issue("story:3:1"))

    def test_an_ambiguous_failure_says_the_story_may_exist_and_is_not_retried(self):
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        r = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual((r.status, r.maybe_created), ("failed", True))
        self.assertEqual(len(self.posts("3/issue")), 1)

    def test_a_missing_parent_blocks_before_anything_is_sent(self):
        sset = self.stories(story_text(1, epic=9, parent="@@Epic-09@@"))
        r = self.flow.create(sset.stories[0], sset)
        self.assertEqual(r.status, "blocked")
        self.assertEqual(self.posts("3/issue"), [])

    def test_a_mention_of_a_sibling_is_pending_then_fixed_up_when_it_exists(self):
        sset = self.stories(story_text(1, parent=self.epic_key, description="Needs @@Story-03-02@@ first."),
                            story_text(2, parent=self.epic_key))
        first = self.flow.create(sset.stories[0], sset)
        self.assertEqual(first.pending, ["story:3:2"])
        self.assertEqual(self.text(first.jira_key), "Needs @@Story-03-02@@ first.")
        second = self.flow.create(sset.stories[1], sset)
        (fix,) = second.fixups
        self.assertEqual((fix.label, fix.jira_key, fix.status, fix.fields), ("@@Story-03-01@@", first.jira_key, "updated", ["description"]))
        self.assertEqual(self.text(first.jira_key), f"Needs {second.jira_key} first.")
        self.assertEqual(self.flow.waiting(sset), [])

    def test_a_persons_edit_blocks_the_update_of_an_earlier_story(self):
        sset = self.stories(story_text(1, parent=self.epic_key, description="Needs @@Story-03-02@@ first."),
                            story_text(2, parent=self.epic_key))
        first = self.flow.create(sset.stories[0], sset)
        self.site.person_edits(first.jira_key, description=self.site.issues[first.jira_key]["fields"]["description"] | {"content": []})
        second = self.flow.create(sset.stories[1], sset)
        (fix,) = second.fixups
        self.assertEqual(fix.status, "blocked")

    def test_only_reads_and_the_one_post_reach_jira(self):
        self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET", "POST"})
        self.assertEqual(len(self.posts("3/issue")), 1)


class CreateOnTrash(CreateTests, OnTrash):
    pass


class CreateOnDrop(CreateTests, OnDrop):
    pass


# ---------------------------------------------------------------------------------------- links
class LinkTests:
    def setUp(self):
        super().setUp()
        d = [dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")]
        self.sset = self.stories(story_text(1, parent=self.epic_key, deps=d), story_text(2, parent=self.epic_key))

    def test_a_link_waits_until_both_ends_exist_then_is_created_once(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        self.assertEqual((first.links, self.posts("3/issueLink")), ([], []))
        report = self.flow.link_report(self.sset)
        self.assertEqual(len(report["waiting"]), 1)
        self.assertIsNone(report["waiting"][0]["outward_key"])
        second = self.flow.create(self.sset.stories[1], self.sset)
        (link,) = second.links
        self.assertEqual((link.status, link.link_type, link.inward, link.outward), ("created", "Blocks", first.jira_key, second.jira_key))
        (post,) = self.posts("3/issueLink")
        # Story 1 "is blocked by" Story 2 (the file's inward_issue is the dependent): Jira's convention puts the DEPENDENCY
        # in inwardIssue and the dependent in outwardIssue (found live, DROP-6 / DROP-7).
        self.assertEqual(post["body"], {"type": {"name": "Blocks"}, "inwardIssue": {"key": second.jira_key}, "outwardIssue": {"key": first.jira_key}})
        self.assertEqual(link.request, post["body"])
        self.assertEqual(self.site.links, [{"type": "Blocks", "inward": second.jira_key, "outward": first.jira_key}])

    def says(self, key):
        """What Jira shows on one issue, in words, as the fake follows Jira's convention."""
        words = {t["name"]: t for t in self.site.link_types}
        out = []
        for entry in self.site._links_of(key):
            side = "inwardIssue" if "inwardIssue" in entry else "outwardIssue"
            wording = words[entry["type"]["name"]]["inward" if side == "inwardIssue" else "outward"]
            out.append(f"{key} {wording} {entry[side]['key']}")
        return out

    def test_jira_shows_the_dependent_as_blocked_by_its_dependency(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        self.assertEqual(self.says(first.jira_key), [f"{first.jira_key} is blocked by {second.jira_key}"])
        self.assertEqual(self.says(second.jira_key), [f"{second.jira_key} blocks {first.jira_key}"])

    def test_the_ends_are_swapped_only_when_the_request_is_built_the_queue_keeps_the_files_meaning(self):
        self.flow.create(self.sset.stories[0], self.sset)
        self.flow.create(self.sset.stories[1], self.sset)
        (row,) = self.store.links()
        self.assertEqual((row["inward"], row["outward"]), ("story:3:1", "story:3:2"))  # the file's meaning

    def test_every_link_type_is_swapped_the_same_way(self):
        for kind in ("Blocks", "Cloners", "Duplicate", "Relates"):
            body = link_body(kind, "DROP-7", "DROP-6")  # DROP-7 is the file's inward_issue, DROP-6 its outward_issue
            self.assertEqual(body, {"type": {"name": kind}, "inwardIssue": {"key": "DROP-6"}, "outwardIssue": {"key": "DROP-7"}})

    def test_the_link_requests_can_be_read_before_anything_is_sent(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        self.flow.create(self.sset.stories[1], self.sset)
        self.store.mark_link(self.store.links()[0]["id"], "pending")  # as if it had been removed in Jira by hand
        self.site.fake.requests.clear()
        (planned,) = self.flow.link_requests()
        self.assertEqual(self.site.fake.requests, [])  # reads only our database
        self.assertEqual(planned["body"]["inwardIssue"]["key"], planned["dependency"])
        self.assertEqual(planned["body"]["outwardIssue"]["key"], planned["dependent"])
        self.assertEqual(planned["text"], f"{first.jira_key} is blocked by {planned['dependency']}")

    def test_a_link_removed_in_jira_by_hand_is_created_again_once_it_is_queued_again(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        self.site.links.clear()  # a person removed it in Jira
        self.assertEqual(self.flow.make_links(), [])  # our record says created, so the app does not try on its own
        self.store.mark_link(self.store.links()[0]["id"], "pending")
        (made,) = self.flow.make_links()
        self.assertEqual(made.status, "created")
        self.assertEqual(self.says(first.jira_key), [f"{first.jira_key} is blocked by {second.jira_key}"])

    def test_a_link_in_plain_words_never_says_inward_or_outward(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        want = f"{first.jira_key} is blocked by {second.jira_key}"
        self.assertEqual(self.flow.link_report(self.sset)["created"][0]["text"], want)
        fresh = self.stories(story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")]),
                             story_text(2, parent=self.epic_key))
        self.dbpath.unlink()
        self.store = Store(self.dbpath)
        self.flow = StoryFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, self.PROJECT)
        planned = self.flow.prepare(fresh.stories[0], fresh, check_duplicates=False)
        self.assertEqual(planned.links, ["@@Story-03-01@@ is blocked by @@Story-03-02@@ (created when both Stories exist)"])
        for text in planned.links + [want]:
            for word in ("inward", "outward", "inwardIssue", "outwardIssue"):
                self.assertNotIn(word, text)

    def test_making_links_again_creates_nothing_more(self):
        self.flow.create(self.sset.stories[0], self.sset)
        self.flow.create(self.sset.stories[1], self.sset)
        self.assertEqual(self.flow.make_links(), [])
        self.assertEqual(len(self.posts("3/issueLink")), 1)

    DIRECTIONAL = ("Blocks", "Cloners", "Duplicate")

    def queue_only(self, kind):
        """Queue the file's link of this type between the two Stories, as the only pending link."""
        for row in self.store.links():
            self.store.mark_link(row["id"], "created")
        link_id = self.store.add_pending_link(kind, "story:3:1", "story:3:2")
        self.store.mark_link(link_id, "pending")
        return link_id

    def test_an_existing_link_the_file_agrees_with_is_recorded_not_duplicated_for_every_type(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        for kind in self.DIRECTIONAL + ("Relates",):
            same = {"type": kind, "inward": second.jira_key, "outward": first.jira_key}  # first "is blocked by" second, as the app makes it
            self.site.links[:] = [same]
            self.queue_only(kind)
            self.site.fake.requests.clear()
            (made,) = self.flow.make_links()
            self.assertEqual(made.status, "exists", kind)
            self.assertEqual(self.posts("3/issueLink"), [], kind)
            self.assertEqual(self.site.links, [same], kind)

    def test_a_link_in_the_reverse_direction_is_a_conflict_for_every_directional_type_nothing_is_created_or_removed(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        for kind in self.DIRECTIONAL:
            reverse = {"type": kind, "inward": first.jira_key, "outward": second.jira_key}  # first already "blocks" second
            self.site.links[:] = [reverse]
            link_id = self.queue_only(kind)
            self.site.fake.requests.clear()
            (made,) = self.flow.make_links()
            self.assertEqual(made.status, "conflict", kind)
            self.assertIn(f"{first.jira_key} already", made.message)
            self.assertIn("this file says the opposite", made.message)
            self.assertIn(f"{first.jira_key} {STANDARD_WORDS[kind][0]} {second.jira_key}", made.message)  # the file's side, in words
            self.assertIn("Nothing was created and nothing was removed.", made.message)
            self.assertEqual(self.posts("3/issueLink"), [], kind)
            self.assertEqual(self.site.links, [reverse], kind)  # not touched
            self.assertEqual([r["status"] for r in self.store.links() if r["id"] == link_id], ["failed"], kind)
            self.assertEqual(self.flow.make_links(), [], kind)  # and not retried by itself

    def test_blocks_conflict_reads_as_the_example_in_words(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        self.site.links[:] = [{"type": "Blocks", "inward": first.jira_key, "outward": second.jira_key}]
        self.queue_only("Blocks")
        (made,) = self.flow.make_links()
        self.assertEqual(made.message, f"{first.jira_key} already blocks {second.jira_key}; this file says the opposite "
                                       f"({first.jira_key} is blocked by {second.jira_key}). Nothing was created and nothing was removed.")

    def test_relates_has_no_direction_a_link_either_way_is_the_link(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        for existing in ({"type": "Relates", "inward": first.jira_key, "outward": second.jira_key},
                         {"type": "Relates", "inward": second.jira_key, "outward": first.jira_key}):
            self.site.links[:] = [existing]
            self.queue_only("Relates")
            self.site.fake.requests.clear()
            (made,) = self.flow.make_links()
            self.assertEqual(made.status, "exists", existing)
            self.assertEqual(self.posts("3/issueLink"), [])

    def test_the_conflict_shows_in_the_end_of_set_report_as_failed_with_its_message(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        self.site.links[:] = [{"type": "Blocks", "inward": first.jira_key, "outward": second.jira_key}]
        self.queue_only("Blocks")
        self.flow.make_links()
        (failed,) = [f for f in self.flow.link_report(self.sset)["failed"] if f["link_type"] == "Blocks" and "already blocks" in f["message"]]
        self.assertIn("this file says the opposite", failed["message"])

    def test_a_link_of_another_type_between_the_same_two_stories_does_not_count_as_existing(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        self.site.links[:] = [{"type": "Relates", "inward": second.jira_key, "outward": first.jira_key}]
        self.store.mark_link(self.store.links()[0]["id"], "pending")  # the Blocks link is queued again; a Relates link is not a Blocks link
        (made,) = self.flow.make_links()
        self.assertEqual(made.status, "created")

    def test_a_link_that_already_exists_in_jira_is_recorded_not_duplicated(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)  # this made the link
        self.store.mark_link(self.store.links()[0]["id"], "pending")  # as if our record of it had been lost
        self.site.fake.requests.clear()
        (made,) = self.flow.make_links()
        self.assertEqual(made.status, "exists")
        self.assertEqual(len(self.site.links), 1)
        self.assertEqual(self.posts("3/issueLink"), [])  # nothing was created a second time
        self.assertEqual(self.store.links()[0]["status"], "created")

    def test_a_refused_link_is_recorded_as_failed_with_jiras_words_and_not_retried(self):
        self.site.fail_next_link = (400, {"errorMessages": ["Link type is not allowed here."], "errors": {}})
        self.flow.create(self.sset.stories[0], self.sset)
        second = self.flow.create(self.sset.stories[1], self.sset)
        (link,) = second.links
        self.assertEqual(link.status, "failed")
        self.assertEqual(link.message, "Jira answered 400: Link type is not allowed here.")
        self.assertEqual(self.flow.make_links(), [])  # nothing is retried by itself
        self.assertEqual(len(self.posts("3/issueLink")), 1)
        self.assertEqual(len(self.flow.link_report(self.sset)["failed"]), 1)

    def test_a_person_can_try_failed_links_again(self):
        self.site.fail_next_link = (500, {"errorMessages": ["Internal error"]})
        self.flow.create(self.sset.stories[0], self.sset)
        self.flow.create(self.sset.stories[1], self.sset)
        (again,) = self.flow.retry_failed_links()
        self.assertEqual(again.status, "created")
        self.assertEqual(len(self.site.links), 1)

    def test_a_dependency_on_a_story_that_is_not_in_the_set_keeps_waiting_and_is_reported(self):
        sset = self.stories(story_text(1, parent=self.epic_key, deps=[dep("Relates", "@@Story-03-01@@", "@@Story-03-05@@")]))
        self.flow.create(sset.stories[0], sset)
        (waiting,) = self.flow.link_report(sset)["waiting"]
        self.assertEqual((waiting["inward"], waiting["outward"], waiting["outward_key"]), ("@@Story-03-01@@", "@@Story-03-05@@", None))
        self.assertTrue(any("not among these files" in w for w in sset.warnings))

    def test_the_report_lists_created_and_waiting(self):
        self.flow.create(self.sset.stories[0], self.sset)
        self.flow.create(self.sset.stories[1], self.sset)
        report = self.flow.link_report(self.sset)
        self.assertEqual((len(report["created"]), len(report["waiting"]), len(report["failed"])), (1, 0, 0))


class LinksOnTrash(LinkTests, OnTrash):
    pass


class LinksOnDrop(LinkTests, OnDrop):
    pass


class LinkWords(unittest.TestCase):
    def test_plain_words_follow_the_files_meaning(self):
        self.assertEqual(describe_link("Blocks", "DROP-7", "DROP-6"), "DROP-7 is blocked by DROP-6")
        self.assertEqual(describe_link("Duplicate", "A-1", "A-2"), "A-1 is duplicated by A-2")
        self.assertEqual(describe_link("Relates", "A-1", "A-2"), "A-1 relates to A-2")

    def test_jiras_own_wording_wins_and_an_unknown_type_is_still_plain(self):
        self.assertEqual(describe_link("Depends", "A-1", "A-2", {"Depends": ("depends on", "is a dependency of")}), "A-1 depends on A-2")
        self.assertEqual(describe_link("Depends", "A-1", "A-2"), "A-1 is linked (Depends) to A-2")
        self.assertEqual(set(STANDARD_WORDS), {"Blocks", "Cloners", "Duplicate", "Relates"})


# ---------------------------------------------------------------------------------------- create all
class BatchTests:
    def setUp(self):
        super().setUp()
        self.sset = self.stories(*[story_text(n, parent=self.epic_key) for n in (1, 2, 3)])

    def test_every_story_is_created_in_file_order(self):
        batch = self.flow.create_all(self.sset)
        self.assertIsNone(batch.stopped)
        self.assertEqual([r.status for r in batch.results], ["created"] * 3)
        self.assertEqual([self.store.issue(s.canonical).jira_key for s in self.sset.stories], [r.jira_key for r in batch.results])

    def test_it_stops_at_the_first_refusal_and_never_goes_past_it(self):
        self.site.fail_next_create = (400, {"errorMessages": [], "errors": {"summary": "Nope."}})
        batch = self.flow.create_all(self.sset)
        self.assertEqual([r.status for r in batch.results], ["failed"])
        self.assertIn("@@Story-03-01@@", batch.stopped)
        self.assertEqual(batch.remaining, ["@@Story-03-02@@", "@@Story-03-03@@"])
        self.assertEqual(len(self.posts("3/issue")), 1)

    def test_it_stops_at_an_ambiguous_answer_after_one_was_made(self):
        self.flow.create(self.sset.stories[0], self.sset)
        self.site.fake.requests.clear()
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        batch = self.flow.create_all(self.sset)
        self.assertEqual([r.status for r in batch.results], ["failed"])
        self.assertIn("may have created it anyway", batch.stopped)
        self.assertEqual(batch.remaining, ["@@Story-03-03@@"])
        self.assertEqual(len(self.posts("3/issue")), 1)

    def test_starting_again_continues_with_the_rest_and_relies_on_the_duplicate_check(self):
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        self.flow.create_all(self.sset)
        batch = self.flow.create_all(self.sset)
        self.assertIsNone(batch.stopped)
        self.assertEqual(len([s for s in self.sset.stories if self.store.issue(s.canonical)]), 3)

    def test_a_duplicate_stops_the_batch_without_creating_it(self):
        first = self.flow.create(self.sset.stories[0], self.sset)
        self.dbpath.unlink()
        self.store = Store(self.dbpath)
        self.flow = StoryFlow(self.client, self.store, self.config, self.cache, FIELD_MAP, self.PROJECT)
        self.site.fake.requests.clear()
        batch = self.flow.create_all(self.sset)
        self.assertEqual([r.status for r in batch.results], ["duplicate"])
        self.assertEqual(self.posts("3/issue"), [])
        self.assertIn(first.jira_key, [d["key"] for d in batch.results[0].duplicates])

    def test_an_existing_story_is_skipped(self):
        self.flow.create(self.sset.stories[1], self.sset)
        batch = self.flow.create_all(self.sset)
        self.assertEqual(len(batch.results), 2)
        self.assertIsNone(batch.stopped)


class BatchOnTrash(BatchTests, OnTrash):
    pass


class BatchOnDrop(BatchTests, OnDrop):
    pass


# ---------------------------------------------------------------------------------------- deleted in Jira
class DeletedTests:
    def make_pair(self):
        sset = self.stories(story_text(1, parent=self.epic_key, description="Needs @@Story-03-02@@ first."),
                            story_text(2, parent=self.epic_key))
        first = self.flow.create(sset.stories[0], sset)
        return sset, first

    def test_a_404_on_the_guard_read_is_reported_as_gone_not_retried_not_recreated(self):
        sset, first = self.make_pair()
        self.site.delete_issue(first.jira_key)
        self.site.fake.requests.clear()
        second = self.flow.create(sset.stories[1], sset)
        (fix,) = second.fixups
        self.assertEqual(fix.status, "gone")
        self.assertEqual(fix.message, gone_message("@@Story-03-01@@", first.jira_key))
        self.assertIn("not found, or not visible to the writer account", fix.message)
        self.assertEqual(len(self.posts("3/issue")), 1)  # only the second Story; the first was not recreated
        self.assertEqual([r for r in self.site.fake.requests if r["method"] == "PUT"], [])

    def test_a_404_on_the_update_itself_is_reported_as_gone(self):
        sset, first = self.make_pair()
        self.site.fail_next_put = (404, {"errorMessages": ["Issue does not exist."], "errors": {}})
        second = self.flow.create(sset.stories[1], sset)
        (fix,) = second.fixups
        self.assertEqual(fix.status, "gone")
        self.assertEqual(len([r for r in self.site.fake.requests if r["method"] == "PUT"]), 1)  # no retry

    def test_a_gone_epic_is_reported_the_same_way_by_the_epic_flow(self):
        file = parse_epics(yaml.safe_dump({"epics": [epic_dict(5, "Needs @@Epic-06@@."), epic_dict(6)]}, allow_unicode=True, sort_keys=False))
        a = self.epics.create(file.epics[0], file)
        self.site.delete_issue(a.jira_key)
        b = self.epics.create(file.epics[1], file)
        self.assertEqual([f.status for f in b.fixups], ["gone"])

    def test_forgetting_removes_the_mapping_and_keeps_the_history(self):
        sset, first = self.make_pair()
        rec = self.store.issue("story:3:1")
        history_before = [s.uid for s in self.store.snapshot_history(rec.jira_id)]
        self.assertTrue(history_before)
        self.site.delete_issue(first.jira_key)
        out = self.flow.forget("story:3:1")
        self.assertEqual((out["jira_key"], out["dropped_references"]), (first.jira_key, 1))
        self.assertIsNone(self.store.issue("story:3:1"))
        self.assertNotIn("story:3:1", self.store.key_map())
        self.assertEqual([s.uid for s in self.store.snapshot_history(rec.jira_id)], history_before)  # history is kept
        self.assertEqual(self.store.pending_targets_of("story:3:1"), [])

    def test_forgetting_requeues_text_that_was_rewritten_with_the_deleted_key(self):
        sset, first = self.make_pair()
        second = self.flow.create(sset.stories[1], sset)  # Story 1's text now holds Story 2's real key
        self.assertEqual(self.store.pending_sources_for("story:3:2"), [])
        self.site.delete_issue(second.jira_key)
        out = self.flow.forget("story:3:2")
        self.assertEqual(out["requeued_references"], 1)
        self.assertEqual(self.store.pending_sources_for("story:3:2"), ["story:3:1"])

    def test_forgetting_leaves_pending_links_waiting_and_created_links_as_history(self):
        d = [dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")]
        sset = self.stories(story_text(1, parent=self.epic_key, deps=d), story_text(2, parent=self.epic_key))
        first = self.flow.create(sset.stories[0], sset)
        out = self.flow.forget("story:3:1")
        self.assertEqual(out["links_still_waiting"], 1)
        self.assertEqual(len(self.store.links("pending")), 1)

    def test_a_forgotten_story_can_be_created_again_with_a_new_key(self):
        sset, first = self.make_pair()
        self.site.delete_issue(first.jira_key)
        self.flow.forget("story:3:1")
        again = self.flow.create(sset.stories[0], sset)
        self.assertEqual(again.status, "created", again.message)
        self.assertNotEqual(again.jira_key, first.jira_key)
        self.assertEqual(self.store.issue("story:3:1").jira_key, again.jira_key)

    def test_forgetting_something_that_is_not_registered_is_an_error(self):
        with self.assertRaises(StoreError):
            self.flow.forget("story:9:9")

    def test_forgetting_does_not_touch_jira(self):
        sset, first = self.make_pair()
        self.site.fake.requests.clear()
        self.flow.forget("story:3:1")
        self.assertEqual(self.site.fake.requests, [])

    def test_a_deleted_epic_leaves_its_stories_parentless_in_jira_and_stops_new_ones(self):
        sset = self.stories(story_text(1, parent="@@Epic-03@@"))
        made = self.flow.create(sset.stories[0], sset)
        self.site.delete_issue(self.epic_key)
        self.assertNotIn("parent", self.site.issues[made.jira_key]["fields"])
        self.site.fake.requests.clear()
        sset2 = self.stories(story_text(2, parent="@@Epic-03@@"))
        gate = self.gate(sset2)
        self.assertTrue(gate.parent_gone)
        self.assertFalse(gate.ok)
        self.assertEqual([r for r in self.site.fake.requests if r["method"] != "GET"], [])  # the gate creates nothing
        self.epics.forget("epic:3")
        gate = self.gate(sset2)
        self.assertIn("has not been created in Jira yet", gate.reasons[0])


class DeletedOnTrash(DeletedTests, OnTrash):
    pass


class DeletedOnDrop(DeletedTests, OnDrop):
    pass


# ---------------------------------------------------------------------------------------- reading the files
class ReadingTheSet(unittest.TestCase):
    def test_files_are_named_in_the_problems(self):
        with self.assertRaises(IntakeError) as ctx:
            parse_story_set([("a.md", story_text(1)), ("b.md", "jira_fields:\n  summary: x\n")])
        self.assertIn("b.md", str(ctx.exception))

    def test_no_files_is_refused(self):
        with self.assertRaises(IntakeError):
            parse_story_set([])

    def test_a_set_has_one_parent_and_all_warnings(self):
        sset = parse_story_set([("a.md", story_text(1)), ("b.md", story_text(2))])
        self.assertEqual(sset.parent_id, "TRASH-1")
        self.assertEqual(len(sset.stories), 2)


if __name__ == "__main__":
    unittest.main()
