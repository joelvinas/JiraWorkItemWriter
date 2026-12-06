"""Field discovery against a fake Jira scripted as the TRASH project. No network."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_jira import CLOUD_ID, FakeJira  # noqa: E402
from jwi.fields.field_discovery import (  # noqa: E402
    cache_from,
    context_covers,
    discover,
    ids_for,
    load_cache,
    project_screens,
    referenced_fields,
    resolve_field,
    screen_contents,
    write_cache,
)
from jwi.access.jira_client import JiraClient  # noqa: E402
from jwi.core.settings import Credentials, read_config  # noqa: E402

CF = "com.atlassian.jira.plugin.system.customfieldtypes"
SAVED = json.loads((ROOT / "tests" / "fixtures" / "field_ids.trash.json").read_text(encoding="utf-8"))

# The ids the saved TRASH file holds, so the fake reproduces the real site.
IDS = {n: f["id"] for n, f in SAVED["fields"].items()}
TYPES = {n: f["type"] for n, f in SAVED["fields"].items()}


def trash_config():
    cfg = read_config(ROOT / "config.example.json")
    cfg["projects"] = {"TRASH": cfg["projects"].pop("YOURPROJECTKEY")}
    return cfg


def field_list(**changes):
    fields = [{"id": "summary", "name": "Summary", "custom": False}]
    for name, fid in IDS.items():
        fields.append({"id": fid, "name": name, "custom": True, "schema": {"custom": TYPES[name]}})
    for name, patch in changes.items():  # name -> None removes it; dict updates it
        name = name.replace("_", " ")
        fields = [f for f in fields if f["name"] != name]
        if patch:
            fields.append(patch)
    return fields


def meta(*field_ids, required=(), parent=False):
    items = [{"fieldId": "summary", "name": "Summary", "required": True},
             {"fieldId": "issuetype", "name": "Issue Type", "required": True},
             {"fieldId": "project", "name": "Project", "required": True},
             {"fieldId": "reporter", "name": "Reporter", "required": True, "hasDefaultValue": True}]
    items += [{"fieldId": fid, "name": fid, "required": False} for fid in field_ids]
    items += [{"fieldId": rid, "name": f"Required {rid}", "required": True} for rid in required]
    if parent:
        items.append({"fieldId": "parent", "name": "Parent", "required": False})
    return {"fields": items, "total": len(items)}


EPIC_IDS = [IDS[n] for n in ("Phase", "Document Section Reference", "Relative Complexity Note")]
STORY_IDS = [IDS[n] for n in ("Acceptance Criteria", "Implementation Prompt",
                              "Technical & Architectural Guardrails", "Unit & Integration Test Specifications")]


def trash(fake, fields=None, project=None, types=None, epic_meta=None, story_meta=None, forbid_admin=True):
    """Script the endpoints a normal TRASH check touches. Specific rules go first (first match wins)."""
    if forbid_admin:
        for prefix in ("3/field/customfield", "3/issuetypescreenscheme", "3/screenscheme", "3/screens"):
            fake.on("GET", prefix, (403, {"errorMessages": ["Only Jira administrators can do this."]}))
    fake.on("GET", "3/issue/createmeta/TRASH/issuetypes/10000", (200, epic_meta or meta(*EPIC_IDS)))
    fake.on("GET", "3/issue/createmeta/TRASH/issuetypes/10017", (200, story_meta or meta(*STORY_IDS, parent=True)))
    fake.on("GET", "3/issuetype/project", (200, types or [
        {"id": "10000", "name": "Epic"}, {"id": "10017", "name": "Story"}, {"id": "10018", "name": "Bug"}]))
    fake.on("GET", "3/project/search", (200, {"values": [{"key": "TRASH"}, {"key": "DEMO"}], "total": 2}))
    fake.on("GET", "3/project/TRASH", project or (200, {"id": "10003", "key": "TRASH", "style": "classic"}))
    fake.on("GET", "3/field", (200, fields if fields is not None else field_list()))


class DiscoveryCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeJira()
        self.fake.__enter__()
        self.addCleanup(self.fake.__exit__)
        self.client = JiraClient(Credentials("writer", "w@x.y", "tok", CLOUD_ID), gateway=self.fake.gateway,
                                 sleep=lambda s: None)
        self.addCleanup(self.client.close)
        self.config = trash_config()

    def run_discovery(self, **kw):
        return discover(self.client, self.config, **kw)


class HappyPath(DiscoveryCase):
    def test_everything_found_and_create_ready(self):
        trash(self.fake)
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["problems"], [])
        epic = result["projects"]["TRASH"]["issue_types"]["Epic"]
        story = result["projects"]["TRASH"]["issue_types"]["Story"]
        self.assertFalse(epic["parent_available"])
        self.assertTrue(story["parent_available"])
        self.assertEqual(epic["other_required_on_create"], [])
        self.assertTrue(all(f["ok"] for f in epic["fields"].values()))
        self.assertTrue(all(f["ok"] for f in story["fields"].values()))

    def test_the_rebuilt_cache_matches_the_saved_trash_file_exactly(self):
        trash(self.fake)
        result = self.run_discovery()
        self.assertEqual(cache_from(result), SAVED)
        self.assertEqual(json.dumps(cache_from(result), indent=2), json.dumps(SAVED, indent=2))  # same key order too

    def test_only_reads_and_only_the_writer_can_do_it(self):
        trash(self.fake)
        self.run_discovery()
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_denied_admin_reads_are_not_called_when_everything_is_creatable(self):
        trash(self.fake)
        result = self.run_discovery()
        self.assertEqual(result["denied"], [])
        self.assertEqual(self.fake.seen("GET", "3/field/"), [])  # no context lookups needed

    def test_referenced_fields_keep_first_seen_order(self):
        self.assertEqual(referenced_fields(self.config), list(IDS))


class FieldProblems(DiscoveryCase):
    def test_a_missing_field_fails_with_a_pointer_to_setup(self):
        trash(self.fake, fields=field_list(Phase=None))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("'Phase' does not exist", result["problems"][0])
        self.assertIn("Setup page", result["problems"][0])
        self.assertEqual(result["projects"]["TRASH"]["issue_types"]["Epic"]["fields"]["Phase"],
                         {"id": None, "ok": False, "status": "missing"})
        self.assertNotIn("Phase", result["fields"])

    def test_a_field_of_the_wrong_type_is_a_mismatch(self):
        wrong = {"id": IDS["Phase"], "name": "Phase", "custom": True, "schema": {"custom": f"{CF}:textarea"}}
        trash(self.fake, fields=field_list(Phase=wrong))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("different type", result["problems"][0])
        self.assertIn(IDS["Phase"], result["problems"][0])

    def test_two_fields_with_one_name_are_ambiguous(self):
        twin = {"id": "customfield_99999", "name": "Phase", "custom": True, "schema": {"custom": f"{CF}:textfield"}}
        fields = field_list() + [twin]
        trash(self.fake, fields=fields)
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("several custom fields", result["problems"][0])

    def test_the_name_must_match_exactly_nothing_close_counts(self):
        """Any other name is simply a different field: no case folding, trimming or rename handling."""
        for other in ("[OLD] Phase", "Jabberwocky", "phase", "PHASE", " Phase", "Phase ", "Phase (old)", IDS["Phase"]):
            fields = field_list()
            fields[1]["name"] = other  # same id and type, only the name differs
            trash(self.fake, fields=fields)
            result = self.run_discovery()
            self.assertNotIn("Phase", result["fields"], other)
            self.assertFalse(result["ok"], other)
            self.assertIn("'Phase' does not exist", result["problems"][0], other)
            self.fake.rules.clear()

    def test_a_field_with_the_exact_name_is_found(self):
        trash(self.fake)
        self.assertEqual(self.run_discovery()["fields"]["Phase"]["id"], IDS["Phase"])

    def test_issue_type_names_ignore_case_and_only_case(self):
        trash(self.fake, types=[{"id": "10000", "name": "EPIC"}, {"id": "10017", "name": "story"}])
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["projects"]["TRASH"]["issue_types"]["Epic"]["id"], "10000")  # the id is what is used later
        self.assertEqual(result["projects"]["TRASH"]["issue_types"]["Story"]["id"], "10017")

    def test_issue_type_names_are_not_trimmed_or_approximated(self):
        for other in (" Epic", "Epic ", "Epics", "Epic (old)"):
            self.fake.rules.clear()
            trash(self.fake, types=[{"id": "10000", "name": other}, {"id": "10017", "name": "Story"}])
            result = self.run_discovery()
            self.assertFalse(result["ok"], other)
            self.assertIn("issue type 'Epic' is not in this project", result["problems"][0], other)

    def test_two_issue_types_that_differ_only_by_case_are_ambiguous(self):
        trash(self.fake, types=[{"id": "10000", "name": "Epic"}, {"id": "10099", "name": "EPIC"}, {"id": "10017", "name": "Story"}])
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("issue type 'Epic' is ambiguous", result["problems"][0])
        self.assertNotIn("Epic", result["projects"]["TRASH"]["issue_types"])

    def test_resolve_field_ignores_non_custom_fields_with_the_same_name(self):
        res = resolve_field("Summary", {"type": f"{CF}:textfield"}, field_list())
        self.assertEqual(res["status"], "missing")


class ProjectProblems(DiscoveryCase):
    def test_an_unreadable_project_lists_the_ones_the_account_can_see(self):
        trash(self.fake, project=(404, {"errorMessages": ["No project could be found with key 'TRASH'."]}))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("cannot read project", result["problems"][0])
        self.assertIn("DEMO, TRASH", result["problems"][0])  # sorted
        self.assertEqual(result["projects"], {})

    def test_a_project_whose_style_cannot_be_told_asks_for_it_in_config(self):
        trash(self.fake, project=(200, {"id": "10003", "key": "TRASH"}))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn('set "style" for it in config.json', result["problems"][0])
        self.assertIsNone(result["results"]["TRASH"]["style"])

    def test_an_issue_type_missing_from_the_project_is_reported(self):
        trash(self.fake, types=[{"id": "10017", "name": "Story"}])
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("issue type 'Epic' is not in this project", result["problems"][0])
        self.assertNotIn("Epic", result["projects"]["TRASH"]["issue_types"])

    def test_unreadable_create_metadata_leaves_readiness_unverified(self):
        trash(self.fake)
        self.fake.rules.insert(0, {"method": "GET", "prefix": "3/issue/createmeta/TRASH/issuetypes/10000",
                                   "responses": [(403, {"errorMessages": ["no"]})], "used": 0})
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertTrue(any("readiness is unverified" in p for p in result["problems"]))
        self.assertIsNone(result["projects"]["TRASH"]["issue_types"]["Epic"]["parent_available"])


class CreateMetadataIsTheAuthority(DiscoveryCase):
    def test_a_field_missing_from_create_metadata_fails_and_says_why_it_cannot_tell(self):
        trash(self.fake, epic_meta=meta(EPIC_IDS[0], EPIC_IDS[1]))  # Relative Complexity Note not creatable
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        (problem,) = result["problems"]
        self.assertIn("'Relative Complexity Note' is not creatable", problem)
        self.assertIn("hidden by field configuration, or the account lacks permission", problem)
        entry = result["projects"]["TRASH"]["issue_types"]["Epic"]["fields"]["Relative Complexity Note"]
        self.assertFalse(entry["ok"])
        self.assertIsNone(entry["context"])  # unknown: the writer cannot read contexts
        self.assertEqual(entry["screens"], {"create": None, "edit": None, "view": None})

    def test_refused_diagnostic_reads_are_reported(self):
        trash(self.fake, epic_meta=meta(EPIC_IDS[0], EPIC_IDS[1]))
        result = self.run_discovery()
        calls = {d["call"] for d in result["denied"]}
        self.assertIn("GET /field/customfield_{n}/context", calls)
        self.assertIn("GET /issuetypescreenscheme/project", calls)

    def test_other_required_fields_are_listed(self):
        trash(self.fake, story_meta=meta(*STORY_IDS, required=("customfield_20000",), parent=True))
        result = self.run_discovery()
        self.assertTrue(result["ok"])  # informational, not a failure
        story = result["projects"]["TRASH"]["issue_types"]["Story"]
        self.assertEqual(story["other_required_on_create"], ["Required customfield_20000 (customfield_20000)"])

    def test_fields_with_defaults_and_automatic_fields_are_not_listed_as_required(self):
        trash(self.fake)
        story = self.run_discovery()["projects"]["TRASH"]["issue_types"]["Story"]
        self.assertEqual(story["other_required_on_create"], [])  # summary, issuetype, project, reporter are automatic


class Diagnosis(DiscoveryCase):
    """With an account that can read contexts and screens (the admin), failures are explained."""

    def test_no_contexts_is_named_as_the_reason(self):
        trash(self.fake, epic_meta=meta(EPIC_IDS[0], EPIC_IDS[1]), forbid_admin=False)
        self.fake.rules.insert(0, {"method": "GET", "prefix": f"3/field/{IDS['Relative Complexity Note']}/context",
                                   "responses": [(200, {"values": [], "isLast": True})], "used": 0})
        self.fake.rules.insert(0, {"method": "GET", "prefix": "3/issuetypescreenscheme/project",
                                   "responses": [(200, {"values": [], "isLast": True})], "used": 0})
        result = self.run_discovery()
        (problem,) = result["problems"]
        self.assertIn("no field contexts", problem)
        entry = result["projects"]["TRASH"]["issue_types"]["Epic"]["fields"]["Relative Complexity Note"]
        self.assertIs(entry["context"], False)

    def test_diagnose_none_never_reads_contexts_even_on_failure(self):
        trash(self.fake, epic_meta=meta(EPIC_IDS[0], EPIC_IDS[1]))
        self.run_discovery(diagnose="none")
        self.assertEqual(self.fake.seen("GET", "3/field/"), [])

    def test_diagnose_all_reads_contexts_for_every_field(self):
        trash(self.fake)
        result = self.run_discovery(diagnose="all")
        self.assertTrue(result["ok"])  # still ok: createmeta says so
        self.assertEqual({d["call"] for d in result["denied"]} >= {"GET /field/customfield_{n}/context"}, True)

    def test_bad_diagnose_value_is_refused(self):
        with self.assertRaises(ValueError):
            self.run_discovery(diagnose="everything")


class ContextCovers(DiscoveryCase):
    def setUp(self):
        super().setUp()
        self.fid = "customfield_10043"

    def contexts(self, values):
        self.fake.on("GET", f"3/field/{self.fid}/context/projectmapping", (200, {"values": self._pmap, "isLast": True}))
        self.fake.on("GET", f"3/field/{self.fid}/context/issuetypemapping", (200, {"values": self._tmap, "isLast": True}))
        self.fake.on("GET", f"3/field/{self.fid}/context", (200, {"values": values, "isLast": True}))

    _pmap = []
    _tmap = []

    def test_a_global_context_covers_every_issue_type_it_lists_or_any(self):
        self.contexts([{"id": "1", "isGlobalContext": True, "isAnyIssueType": True}])
        covered, count = context_covers(self.client, self.fid, "10003", {"10000", "10017"})
        self.assertEqual((covered, count), ({"10000": True, "10017": True}, 1))

    def test_a_project_scoped_context_limited_to_issue_types(self):
        self._pmap = [{"contextId": "5", "projectId": "10003"}]
        self._tmap = [{"contextId": "5", "issueTypeId": "10000"}]
        self.contexts([{"id": "5", "isGlobalContext": False, "isAnyIssueType": False}])
        covered, _ = context_covers(self.client, self.fid, "10003", {"10000", "10017"})
        self.assertEqual(covered, {"10000": True, "10017": False})

    def test_a_context_for_another_project_does_not_count(self):
        self._pmap = [{"contextId": "5", "projectId": "99999"}]
        self.contexts([{"id": "5", "isGlobalContext": False, "isAnyIssueType": True}])
        covered, count = context_covers(self.client, self.fid, "10003", {"10000"})
        self.assertEqual((covered, count), ({"10000": False}, 1))

    def test_no_contexts_at_all(self):
        self.contexts([])
        self.assertEqual(context_covers(self.client, self.fid, "10003", {"10000"}), ({"10000": False}, 0))

    def test_a_refused_read_is_unknown_not_an_error(self):
        self.fake.on("GET", f"3/field/{self.fid}/context", (403, {"errorMessages": ["no"]}))
        self.assertEqual(context_covers(self.client, self.fid, "10003", {"10000"}), (None, None))


class Screens(DiscoveryCase):
    def test_screens_per_issue_type_with_default_fallback(self):
        self.fake.on("GET", "3/issuetypescreenscheme/mapping", (200, {"values": [
            {"issueTypeId": "default", "screenSchemeId": "7"}, {"issueTypeId": "10000", "screenSchemeId": "8"}], "isLast": True}))
        self.fake.on("GET", "3/issuetypescreenscheme/project", (200, {"values": [
            {"issueTypeScreenScheme": {"id": "3"}}], "isLast": True}))
        self.fake.on("GET", "3/screenscheme", (200, {"values": [
            {"id": 7, "screens": {"default": 70, "edit": 71}}, {"id": 8, "screens": {"default": 80}}], "isLast": True}))
        out = project_screens(self.client, "10003", {"10000", "10017"})
        self.assertEqual(out["10000"], {"create": 80, "edit": 80, "view": 80})
        self.assertEqual(out["10017"], {"create": 70, "edit": 71, "view": 70})

    def test_no_screen_scheme_or_a_refusal_gives_none(self):
        self.fake.on("GET", "3/issuetypescreenscheme/project", (200, {"values": [], "isLast": True}))
        self.assertIsNone(project_screens(self.client, "10003", {"10000"}))
        self.fake.rules.clear()
        self.fake.on("GET", "3/issuetypescreenscheme/project", (403, {"errorMessages": ["no"]}))
        self.assertIsNone(project_screens(self.client, "10003", {"10000"}))

    def test_screen_contents_collects_fields_across_tabs(self):
        self.fake.on("GET", "3/screens/70/tabs/1/fields", (200, [{"id": "summary"}]))
        self.fake.on("GET", "3/screens/70/tabs/2/fields", (200, [{"id": "customfield_10043"}]))
        self.fake.on("GET", "3/screens/70/tabs", (200, [{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]))
        ids, tabs = screen_contents(self.client, 70)
        self.assertEqual(ids, {"summary", "customfield_10043"})
        self.assertEqual(len(tabs), 2)


class Cache(DiscoveryCase):
    def test_a_good_result_writes_the_cache_and_the_report(self):
        trash(self.fake)
        result = self.run_discovery()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "field_ids.json"
            self.assertTrue(write_cache(result, path))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), SAVED)
            self.assertTrue((Path(tmp) / "field_ids.report.json").is_file())
            self.assertFalse((Path(tmp) / "field_ids.json.tmp").exists())  # replaced atomically, no leftovers

    def test_a_result_where_no_project_passed_writes_only_the_report_and_removes_the_old_cache(self):
        trash(self.fake, fields=field_list(Phase=None))
        result = self.run_discovery()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "field_ids.json"
            path.write_text(json.dumps(SAVED), encoding="utf-8")
            self.assertFalse(write_cache(result, path))
            self.assertFalse(path.exists())  # a stale entry for a failed project is never left to be trusted
            report = json.loads((Path(tmp) / "field_ids.report.json").read_text(encoding="utf-8"))
            self.assertFalse(report["ok"])

    def test_load_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "field_ids.json"
            self.assertIsNone(load_cache(path))  # absent
            path.write_text("not json", encoding="utf-8")
            self.assertIsNone(load_cache(path))  # corrupt
            path.write_text('{"unrelated": 1}', encoding="utf-8")
            self.assertIsNone(load_cache(path))  # wrong shape
            path.write_text(json.dumps(SAVED), encoding="utf-8-sig")
            self.assertEqual(load_cache(path), SAVED)

    def test_ids_for_maps_yaml_keys_to_field_ids_per_issue_type(self):
        self.assertEqual(ids_for(SAVED, "TRASH", "Epic"), {
            "phase": "customfield_10043", "document_section_reference": "customfield_10044",
            "relative_complexity_note": "customfield_10045"})
        self.assertEqual(set(ids_for(SAVED, "TRASH", "Story")), {
            "acceptance_criteria", "implementation_prompt",
            "technical_architectural_guardrails", "unit_integration_test_specifications"})

    def test_ids_for_skips_fields_without_a_yaml_key(self):
        cache = copy.deepcopy(SAVED)
        del cache["fields"]["Phase"]["yaml_key"]
        self.assertNotIn("phase", ids_for(cache, "TRASH", "Epic"))


if __name__ == "__main__":
    unittest.main()
