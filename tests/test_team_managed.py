"""Team-managed projects: style detection, the layout-based field check, per-project results, Setup and its guide.

A fake Jira scripted as BOTH a company-managed project (TRASH) and a team-managed one (DROP).
DROP's ids are deliberately different from TRASH's, to show that nothing is copied between projects.
"""

import copy
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from jwi.fields import field_setup  # noqa: E402
from jwi.flows.epic_flow import jql_quote, find_issues  # noqa: E402
from jwi.fields.field_discovery import (  # noqa: E402
    CLASSIC,
    NEXT_GEN,
    cache_from,
    discover,
    passed_projects,
    project_style,
    team_checklist,
    write_cache,
)
from jwi.access.fieldmap import fields_for  # noqa: E402
from jwi.access.jira_payload import load_field_map  # noqa: E402
from jwi.core.settings import SettingsError, read_config  # noqa: E402
from test_app_fields import EMAIL, TOKEN, FieldsApp  # noqa: E402
from test_field_discovery import (  # noqa: E402
    CF,
    IDS,
    TYPES,
    DiscoveryCase,
    field_list,
    trash,
    trash_config,
)
from fake_jira import CLOUD_ID  # noqa: E402

GUIDE = ROOT / "docs" / "support" / "SETUP-team-managed-fields.md"
DROP_IDS = {name: f"customfield_9{i:04d}" for i, name in enumerate(IDS, start=1)}  # not TRASH's ids
EPIC_NAMES = ("Phase", "Document Section Reference", "Relative Complexity Note")
STORY_NAMES = ("Acceptance Criteria", "Implementation Prompt", "Technical & Architectural Guardrails",
               "Unit & Integration Test Specifications")
DROP_PROJECT = {"id": "10037", "key": "DROP", "style": "next-gen", "simplified": True}
DROP_TYPES = [{"id": "10051", "name": "Subtask", "hierarchyLevel": -1}, {"id": "10052", "name": "Epic", "hierarchyLevel": 1},
              {"id": "10053", "name": "Story", "hierarchyLevel": 0}, {"id": "10054", "name": "Bug", "hierarchyLevel": 0},
              {"id": "10055", "name": "Task", "hierarchyLevel": 0}]


def layout(names, ids=DROP_IDS, parent=False, extra=(), types=TYPES):
    """What a team-managed create metadata lists for one issue type: the system fields and the fields on its layout."""
    items = [{"fieldId": "summary", "name": "Summary", "required": True, "schema": {"type": "string"}},
             {"fieldId": "issuetype", "name": "Issue Type", "required": True},
             {"fieldId": "project", "name": "Project", "required": True},
             {"fieldId": "reporter", "name": "Reporter", "required": True},
             {"fieldId": "customfield_10016", "name": "Story point estimate", "required": False,
              "schema": {"type": "number", "custom": f"{CF}:float"}}]
    for name in names:
        items.append({"fieldId": ids[name], "name": name, "required": False,
                      "schema": {"type": "string", "custom": types[name]}})
    items += list(extra)
    if parent:
        items.append({"fieldId": "parent", "name": "Parent", "required": False, "schema": {"type": "issuelink", "system": "parent"}})
    return {"fields": items, "total": len(items)}


def drop(fake, project=None, listing=None, epic=None, story=None):
    """Script a team-managed DROP. Specific rules first (first match wins)."""
    fake.on("GET", "3/project/DROP", project or (200, dict(DROP_PROJECT)))
    fake.on("GET", "3/issue/createmeta/DROP/issuetypes/10052", (200, epic or layout(EPIC_NAMES)))
    fake.on("GET", "3/issue/createmeta/DROP/issuetypes/10053", (200, story or layout(STORY_NAMES, parent=True)))
    fake.on("GET", "3/issue/createmeta/DROP/issuetypes", (200, listing or {"issueTypes": DROP_TYPES, "total": len(DROP_TYPES)}))


def both(config=None):
    cfg = copy.deepcopy(config or trash_config())
    cfg["projects"]["DROP"] = copy.deepcopy(cfg["projects"]["TRASH"])
    return cfg


def only_drop():
    cfg = trash_config()
    cfg["projects"] = {"DROP": cfg["projects"]["TRASH"]}
    return cfg


def site_fields_hidden():
    """GET /field that does not list the custom fields at all (it can hide them), only the system ones."""
    return [{"id": "summary", "name": "Summary", "custom": False}]


# ---------------------------------------------------------------------------------------- style
class Style(unittest.TestCase):
    def test_style_comes_from_the_project(self):
        self.assertEqual(project_style({"style": "classic"}, None), (CLASSIC, "Jira"))
        self.assertEqual(project_style({"style": "next-gen"}, "classic"), (NEXT_GEN, "Jira"))  # Jira wins over config

    def test_the_simplified_flag_is_the_fallback(self):
        self.assertEqual(project_style({"simplified": True}, None), (NEXT_GEN, "Jira (simplified flag)"))
        self.assertEqual(project_style({"simplified": False}, None), (CLASSIC, "Jira (simplified flag)"))
        self.assertEqual(project_style({"style": "weird", "simplified": True}, None)[0], NEXT_GEN)

    def test_config_is_the_last_resort(self):
        self.assertEqual(project_style(None, "next-gen"), (NEXT_GEN, "config.json"))
        self.assertEqual(project_style({"id": "1"}, "classic"), (CLASSIC, "config.json"))
        self.assertEqual(project_style({"id": "1"}, None), (None, ""))
        self.assertEqual(project_style(None, "bogus"), (None, ""))

    def test_config_json_checks_the_style_word(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            cfg = trash_config()
            cfg["projects"]["TRASH"]["style"] = "team-managed"
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(cfg), encoding="utf-8")
            with self.assertRaises(SettingsError) as ctx:
                read_config(path)
            self.assertIn("classic", str(ctx.exception))
            cfg["projects"]["TRASH"]["style"] = "next-gen"
            path.write_text(json.dumps(cfg), encoding="utf-8")
            self.assertEqual(read_config(path)["projects"]["TRASH"]["style"], "next-gen")


class StyleFallbacks(DiscoveryCase):
    def test_simplified_flag_alone_makes_a_team_managed_project(self):
        self.config = only_drop()
        trash(self.fake)
        drop(self.fake, project=(200, {"id": "10037", "key": "DROP", "simplified": True}))
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["results"]["DROP"]["style"], NEXT_GEN)
        self.assertEqual(result["results"]["DROP"]["style_source"], "Jira (simplified flag)")

    def test_a_refused_project_read_uses_the_style_written_in_config(self):
        self.config = only_drop()
        self.config["projects"]["DROP"]["style"] = "next-gen"
        trash(self.fake)
        drop(self.fake, project=(403, {"errorMessages": ["no"]}))
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual((result["results"]["DROP"]["style"], result["results"]["DROP"]["style_source"]), (NEXT_GEN, "config.json"))
        self.assertIsNone(result["projects"]["DROP"]["id"])  # unknown: Jira would not say
        self.assertTrue(any("would not let the writer read the project" in w for w in result["warnings"]))

    def test_a_refused_project_read_without_a_style_in_config_fails(self):
        self.config = only_drop()
        trash(self.fake)
        drop(self.fake, project=(403, {"errorMessages": ["no"]}))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("cannot read project", result["problems"][0])

    def test_a_missing_project_is_not_guessed_from_config(self):
        self.config = only_drop()
        self.config["projects"]["DROP"]["style"] = "next-gen"
        trash(self.fake)
        drop(self.fake, project=(404, {"errorMessages": ["not found"]}))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertIn("cannot read project", result["problems"][0])  # 404 is "cannot see it", not "refused"

    def test_a_company_managed_project_with_a_refused_read_uses_createmeta_for_its_issue_types(self):
        self.config["projects"]["TRASH"]["style"] = "classic"
        trash(self.fake, project=(403, {"errorMessages": ["no"]}))
        self.fake.on("GET", "3/issue/createmeta/TRASH/issuetypes", (200, {"issueTypes": [
            {"id": "10000", "name": "Epic"}, {"id": "10017", "name": "Story"}], "total": 2}))
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["results"]["TRASH"]["style"], CLASSIC)
        self.assertEqual(result["projects"]["TRASH"]["issue_types"]["Epic"]["id"], "10000")


# ---------------------------------------------------------------------------------------- the check
class TeamManagedCheck(DiscoveryCase):
    def setUp(self):
        super().setUp()
        self.config = only_drop()

    def run_check(self, **drop_kw):
        trash(self.fake, fields=site_fields_hidden())
        drop(self.fake, **drop_kw)
        return self.run_discovery()

    def test_createmeta_is_the_authority_even_when_the_site_field_list_hides_the_fields(self):
        result = self.run_check()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["results"]["DROP"]["style"], NEXT_GEN)
        epic = result["projects"]["DROP"]["issue_types"]["Epic"]
        self.assertTrue(all(f["ok"] and f["creatable"] for f in epic["fields"].values()))
        self.assertEqual(epic["fields"]["Phase"]["id"], DROP_IDS["Phase"])  # from DROP's own layout, not the site list
        self.assertEqual(result["unresolved"], {})
        self.assertEqual(result["fields"]["Phase"]["jql"], f"cf[{DROP_IDS['Phase'].split('_')[-1]}]")

    def test_ids_come_from_the_projects_own_createmeta_and_nothing_else(self):
        result = self.run_check()
        cache = cache_from(result)
        self.assertEqual(cache["projects"]["DROP"]["style"], NEXT_GEN)
        self.assertEqual(cache["projects"]["DROP"]["id"], "10037")
        self.assertEqual(cache["projects"]["DROP"]["issue_types"]["Epic"]["id"], "10052")
        self.assertEqual(cache["projects"]["DROP"]["issue_types"]["Story"]["id"], "10053")  # TRASH's are 10000 and 10017
        story_ids = cache["projects"]["DROP"]["issue_types"]["Story"]["fields"]
        self.assertEqual(story_ids["Acceptance Criteria"], DROP_IDS["Acceptance Criteria"])

    def test_the_rest_of_the_app_reads_those_ids(self):
        cache = cache_from(self.run_check())
        specs = fields_for(self.config, cache, "DROP", "Story", load_field_map(ROOT / "field_map.json"))
        by_key = {s.yaml_key: s.jira_field for s in specs}
        self.assertEqual(by_key["acceptance_criteria"], DROP_IDS["Acceptance Criteria"])
        self.assertEqual(by_key["summary"], "summary")

    def test_no_context_screen_or_admin_call_is_made(self):
        self.run_check()
        for prefix in ("3/field/", "3/issuetypescreenscheme", "3/screenscheme", "3/screens", "3/issuetype/project"):
            self.assertEqual(self.fake.seen("GET", prefix), [], prefix)
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})

    def test_parent_is_reported_for_stories_only(self):
        result = self.run_check()
        types = result["projects"]["DROP"]["issue_types"]
        self.assertEqual((types["Epic"]["parent_available"], types["Story"]["parent_available"]), (False, True))

    def test_other_required_fields_are_listed(self):
        extra = [{"fieldId": "customfield_10099", "name": "Squad", "required": True}]
        result = self.run_check(story=layout(STORY_NAMES, parent=True, extra=extra))
        self.assertEqual(result["projects"]["DROP"]["issue_types"]["Story"]["other_required_on_create"], ["Squad (customfield_10099)"])

    def test_a_field_missing_from_one_issue_type_only_fails_that_type(self):
        trash(self.fake, fields=field_list())  # the site-wide field list does know the field
        drop(self.fake, story=layout([n for n in STORY_NAMES if n != "Acceptance Criteria"], parent=True))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertEqual(result["results"]["DROP"]["ok"], False)
        epic = result["projects"]["DROP"]["issue_types"]["Epic"]
        story = result["projects"]["DROP"]["issue_types"]["Story"]
        self.assertTrue(all(f["ok"] for f in epic["fields"].values()))
        self.assertEqual(story["fields"]["Acceptance Criteria"]["status"], "not_on_layout")
        self.assertFalse(story["fields"]["Acceptance Criteria"]["creatable"])
        (problem,) = result["problems"]
        self.assertIn("DROP/Story: 'Acceptance Criteria' is not on the Story layout", problem)
        self.assertIn("Add fields, then Save changes", problem)
        self.assertNotIn("DROP/Epic", problem)

    def test_a_field_the_site_does_not_list_either_says_an_administrator_must_create_it(self):
        result = self.run_check(epic=layout([n for n in EPIC_NAMES if n != "Phase"]))
        (problem,) = result["problems"]
        self.assertIn("DROP/Epic: 'Phase' is not on the Epic layout and the site's field list does not show it either", problem)
        self.assertEqual(result["projects"]["DROP"]["issue_types"]["Epic"]["fields"]["Phase"]["status"], "missing")

    def test_the_same_name_with_another_type_is_not_that_field(self):
        wrong = layout(EPIC_NAMES, types={**TYPES, "Phase": f"{CF}:textarea"})
        result = self.run_check(epic=wrong)
        (problem,) = result["problems"]
        self.assertIn("different type than config.json expects", problem)

    def test_two_fields_with_the_same_name_and_type_on_one_layout_are_ambiguous(self):
        twin = [{"fieldId": "customfield_9999", "name": "Phase", "required": False, "schema": {"type": "string", "custom": TYPES["Phase"]}}]
        result = self.run_check(epic=layout(EPIC_NAMES, extra=twin))
        (problem,) = result["problems"]
        self.assertIn("share this name and type", problem)

    def test_a_space_scoped_field_with_the_same_name_is_resolved_by_the_layout_not_the_site_list(self):
        # The site lists a second, space-scoped "Phase"; the layout holds only one of them, which is the one used.
        scoped = {"id": "customfield_9500", "name": "Phase", "custom": True, "scope": {"type": "PROJECT"}, "schema": {"custom": TYPES["Phase"]}}
        trash(self.fake, fields=[*field_list(), scoped])
        drop(self.fake, epic=layout(EPIC_NAMES, ids={**DROP_IDS, "Phase": "customfield_9500"}))
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["projects"]["DROP"]["issue_types"]["Epic"]["fields"]["Phase"]["id"], "customfield_9500")

    def test_an_issue_type_the_space_does_not_have_is_reported(self):
        result = self.run_check(listing={"issueTypes": [{"id": "10053", "name": "Story"}], "total": 1})
        self.assertIn("issue type 'Epic' is not in this project", result["problems"][0])

    def test_unreadable_createmeta_is_unverified_not_ready(self):
        trash(self.fake, fields=site_fields_hidden())
        self.fake.on("GET", "3/issue/createmeta/DROP/issuetypes/10052", (500, {"errorMessages": ["boom"]}))
        drop(self.fake)
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertTrue(any("cannot read create metadata" in p for p in result["problems"]))
        self.assertEqual(result["projects"]["DROP"]["issue_types"]["Epic"]["fields"]["Phase"]["status"], "unverified")


# ---------------------------------------------------------------------------------------- per project
class EachProjectOnItsOwn(DiscoveryCase):
    def setUp(self):
        super().setUp()
        self.config = both()

    def script(self, **drop_kw):
        trash(self.fake)
        drop(self.fake, **drop_kw)

    def test_both_pass_and_both_are_cached_with_their_style(self):
        self.script()
        result = self.run_discovery()
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual({k: r["style"] for k, r in result["results"].items()}, {"TRASH": CLASSIC, "DROP": NEXT_GEN})
        cache = cache_from(result)
        self.assertEqual(set(cache["projects"]), {"TRASH", "DROP"})
        self.assertEqual(cache["projects"]["TRASH"]["style"], CLASSIC)
        self.assertEqual(cache["projects"]["TRASH"]["issue_types"]["Epic"]["id"], "10000")
        self.assertEqual(cache["projects"]["DROP"]["issue_types"]["Epic"]["id"], "10052")

    def test_a_failing_project_does_not_stop_the_others_being_checked_or_cached(self):
        self.script(story=layout([n for n in STORY_NAMES if n != "Acceptance Criteria"], parent=True))
        result = self.run_discovery()
        self.assertFalse(result["ok"])
        self.assertEqual({k: r["ok"] for k, r in result["results"].items()}, {"TRASH": True, "DROP": False})
        self.assertEqual(passed_projects(result), ["TRASH"])
        self.assertEqual(set(cache_from(result)["projects"]), {"TRASH"})
        self.assertEqual(result["results"]["TRASH"]["problems"], [])

    def test_the_cache_file_holds_only_projects_that_passed_and_drops_a_stale_entry(self):
        import tempfile
        self.script()
        good = self.run_discovery()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "field_ids.json"
            self.assertTrue(write_cache(good, path))
            self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))["projects"]), {"TRASH", "DROP"})
            self.fake.rules.clear()
            self.script(story=layout([n for n in STORY_NAMES if n != "Implementation Prompt"], parent=True))
            bad = self.run_discovery()
            self.assertTrue(write_cache(bad, path))
            self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))["projects"]), {"TRASH"})  # DROP's old entry is gone
            self.assertFalse(bad["ok"])
            report = json.loads((Path(tmp) / "field_ids.report.json").read_text(encoding="utf-8"))
            self.assertFalse(report["results"]["DROP"]["ok"])

    def test_an_unreadable_project_fails_alone(self):
        self.script(project=(404, {"errorMessages": ["No project"]}))
        result = self.run_discovery()
        self.assertEqual({k: r["ok"] for k, r in result["results"].items()}, {"TRASH": True, "DROP": False})
        self.assertNotIn("DROP", result["projects"])
        self.assertEqual(passed_projects(result), ["TRASH"])

    def test_a_field_the_site_list_hides_fails_company_managed_only(self):
        # The site list hides Phase: TRASH (company-managed, trusts the site list for ids) fails; DROP's layout supplies it.
        trash(self.fake, fields=field_list(Phase=None))
        drop(self.fake)
        result = self.run_discovery()
        self.assertEqual({k: r["ok"] for k, r in result["results"].items()}, {"TRASH": False, "DROP": True})
        self.assertIn("field 'Phase' does not exist in Jira", result["results"]["TRASH"]["problems"][0])
        self.assertEqual(result["results"]["DROP"]["problems"], [])

    def test_the_company_managed_result_is_the_same_with_or_without_a_team_managed_project(self):
        self.script()
        with_drop = self.run_discovery()
        self.fake.rules.clear()
        trash(self.fake)
        self.config = trash_config()
        alone = self.run_discovery()
        self.assertEqual(with_drop["projects"]["TRASH"], alone["projects"]["TRASH"])
        self.assertEqual(with_drop["results"]["TRASH"], alone["results"]["TRASH"])
        self.assertEqual(alone["problems"], [])

    def test_the_checklist_marks_each_field(self):
        self.script(story=layout([n for n in STORY_NAMES if n != "Acceptance Criteria"], parent=True))
        (item,) = team_checklist(self.run_discovery(), self.config)
        self.assertEqual(item["project"], "DROP")
        self.assertFalse(item["ok"])
        by_type = {t["issue_type"]: {f["name"]: f["ready"] for f in t["fields"]} for t in item["issue_types"]}
        self.assertEqual(set(by_type), {"Epic", "Story"})
        self.assertTrue(all(by_type["Epic"].values()))
        self.assertFalse(by_type["Story"]["Acceptance Criteria"])
        self.assertTrue(by_type["Story"]["Implementation Prompt"])

    def test_the_checklist_is_empty_for_company_managed_only(self):
        trash(self.fake)
        self.config = trash_config()
        self.assertEqual(team_checklist(self.run_discovery(), self.config), [])


# ---------------------------------------------------------------------------------------- Setup
class SetupLeavesTeamManagedAlone(DiscoveryCase):
    def setUp(self):
        super().setUp()
        self.config = only_drop()

    def script(self, fields=None, **drop_kw):
        trash(self.fake, fields=fields if fields is not None else site_fields_hidden())
        self.fake.on("GET", "3/field/search", (200, {"values": [], "isLast": True}))
        self.fake.on("GET", "3/mypermissions", (200, {"permissions": {"ADMINISTER": {"havePermission": True}}}))
        drop(self.fake, **drop_kw)

    def test_plan_has_nothing_to_create_and_shows_the_checklist(self):
        self.script()
        plan = field_setup.plan(self.client, self.config)
        self.assertEqual((plan["actions"], plan["manual"]), ([], []))
        (item,) = plan["team_managed"]
        self.assertTrue(item["ok"])
        self.assertTrue(plan["complete"])

    def test_a_field_only_a_team_managed_project_uses_is_never_planned_for_creation(self):
        self.script(epic=layout([n for n in EPIC_NAMES if n != "Phase"]))
        plan = field_setup.plan(self.client, self.config)
        self.assertEqual(plan["actions"], [])
        self.assertEqual(plan["problems"], [])  # the Setup list is for company-managed projects
        self.assertFalse(plan["complete"])
        (item,) = plan["team_managed"]
        epic = next(t for t in item["issue_types"] if t["issue_type"] == "Epic")
        self.assertFalse(next(f for f in epic["fields"] if f["name"] == "Phase")["ready"])

    def test_apply_refuses_anything_that_belongs_to_a_team_managed_project_and_sends_no_write(self):
        self.script()
        out = field_setup.apply(self.client, self.config, ["screen:DROP:10100", "context:Phase:DROP", "field:Phase"])
        by_id = {r["id"]: r for r in out["results"]}
        for refused in ("screen:DROP:10100", "context:Phase:DROP"):
            self.assertEqual((by_id[refused]["ok"], by_id[refused].get("refused")), (False, True))
            self.assertIn("team-managed", by_id[refused]["message"])
        self.assertTrue(by_id["field:Phase"]["skipped"])  # nothing to do, nothing created
        self.assertEqual([r for r in self.fake.requests if r["method"] != "GET"], [])


# ---------------------------------------------------------------------------------------- routes
class TeamManagedApp(FieldsApp):
    """The pages and endpoints, with DROP and TRASH both configured."""

    def setUp(self):
        super().setUp()
        (self.dir / "config.json").write_text(json.dumps(both()), encoding="utf-8")

    def script(self, **drop_kw):
        self.fake.rules.clear()
        trash(self.fake)
        drop(self.fake, **drop_kw)

    def test_the_field_check_reports_each_project_and_caches_the_ones_that_passed(self):
        self.script(story=layout([n for n in STORY_NAMES if n != "Acceptance Criteria"], parent=True))
        data = self.check().get_json()
        self.assertFalse(data["result"]["ok"])
        self.assertEqual(data["result"]["results"]["TRASH"]["ok"], True)
        self.assertEqual(data["result"]["results"]["DROP"]["ok"], False)
        self.assertTrue(data["cache_written"])
        self.assertEqual(data["cache_projects"], ["TRASH"])
        self.assertEqual(set(json.loads(self.cache.read_text(encoding="utf-8"))["projects"]), {"TRASH"})

    def test_the_story_edit_flow_uses_the_team_managed_projects_own_ids(self):
        self.script()
        r = self.client.post("/api/generate", json={"issue_key": "DROP-1", "yaml_text": (
            "jira_fields:\n  summary: Hello\n  acceptance_criteria: |\n    Feature: x\n")})
        data = r.get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["endpoint"], "/rest/api/3/issue/DROP-1")
        self.assertIn(DROP_IDS["Acceptance Criteria"], data["payload"]["fields"])
        self.assertNotIn(IDS["Acceptance Criteria"], data["payload"]["fields"])

    def test_a_project_that_failed_last_time_is_rebuilt_live_for_the_story_edit_flow(self):
        self.script()
        stale = {"fields": {}, "projects": {}}
        self.cache.write_text(json.dumps(stale), encoding="utf-8")
        r = self.client.post("/api/generate", json={"issue_key": "DROP-1", "yaml_text": "jira_fields:\n  summary: Hello\n"})
        self.assertTrue(r.get_json()["ok"], r.get_json())
        self.assertIn("DROP", json.loads(self.cache.read_text(encoding="utf-8"))["projects"])

    def test_the_team_managed_checklist_endpoint_needs_no_admin_account(self):
        self.script()
        self.assertFalse((self.dir / ".env.admin").exists())
        data = self.client.post("/api/setup/team-managed", json={}).get_json()
        self.assertTrue(data["ok"])
        (item,) = data["projects"]
        self.assertEqual(item["project"], "DROP")
        self.assertTrue(item["ok"])
        self.assertEqual({r["method"] for r in self.fake.requests}, {"GET"})
        for secret in (TOKEN, EMAIL, CLOUD_ID):
            self.assertNotIn(secret, json.dumps(data))

    def test_the_setup_page_shows_the_team_managed_section_and_links_the_guide(self):
        page = self.client.get("/setup").get_data(as_text=True)
        self.assertIn("Team-managed projects", page)
        self.assertIn('href="/help/team-managed"', page)
        self.assertIn("team.js", page)
        self.assertEqual(self.fake.requests, [])

    def test_the_self_check_shows_one_style_line_per_project(self):
        self.script()
        checks = {c["id"]: c for c in self.client.post("/api/selfcheck/writer", json={}).get_json()["checks"]}
        self.assertIn("company-managed (classic)", checks["project-style-TRASH"]["message"])
        self.assertIn("team-managed (next-gen)", checks["project-style-DROP"]["message"])
        self.assertIn("Setup never changes it", checks["project-style-DROP"]["message"])

    def test_the_field_check_page_script_shows_results_per_project(self):
        script = (ROOT / "static" / "fields.js").read_text(encoding="utf-8")
        for needle in ("result.results", "team-managed", "cache_projects", "cacheProjects"):
            self.assertIn(needle, script)

    def test_no_credentials_appear_in_the_responses(self):
        self.script()
        text = self.check().get_data(as_text=True) + self.client.post("/api/setup/team-managed", json={}).get_data(as_text=True)
        for secret in (TOKEN, EMAIL, CLOUD_ID):
            self.assertNotIn(secret, text)


class TheCreateGate(DiscoveryCase):
    """The Epics page asks the same live question before a create."""

    def setUp(self):
        super().setUp()
        self.config = both()

    def test_a_team_managed_epic_passes_the_gate_and_uses_its_own_issue_type(self):
        from jwi.flows.epic_flow import check_gate
        trash(self.fake)
        drop(self.fake)
        gate = check_gate(self.client, self.config, "DROP", "Epic")
        self.assertTrue(gate.ok, gate.reasons)
        self.assertEqual(gate.result["projects"]["DROP"]["issue_types"]["Epic"]["id"], "10052")

    def test_a_missing_layout_field_stops_only_that_projects_epic_with_the_layout_instruction(self):
        from jwi.flows.epic_flow import check_gate
        trash(self.fake)
        drop(self.fake, epic=layout([n for n in EPIC_NAMES if n != "Phase"]))
        gate = check_gate(self.client, self.config, "DROP", "Epic")
        self.assertFalse(gate.ok)
        self.assertEqual(len(gate.reasons), 1)
        self.assertIn("is not on the Epic layout", gate.reasons[0])
        self.assertNotIn("Setup page", gate.reasons[0])
        self.assertTrue(check_gate(self.client, self.config, "TRASH", "Epic").ok)  # TRASH is unaffected


# ---------------------------------------------------------------------------------------- the guide
class TheGuide(unittest.TestCase):
    def setUp(self):
        self.client = api_client(app_module.app)
        self.text = GUIDE.read_text(encoding="utf-8")

    def test_the_page_renders_the_file(self):
        r = self.client.get("/help/team-managed")
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("Adding the custom fields to a team-managed space", self.text)  # the source is the one file
        for heading in ("Before you start", "Step 1: Open the layout of an issue type", "Step 2: Add the fields",
                        "Step 3: Repeat for the other issue type", "Step 4: Check"):
            self.assertIn(heading, page)
        self.assertIn("<table>", page)

    def test_the_contents_list_links_to_real_sections(self):
        page = self.client.get("/help/team-managed").get_data(as_text=True)
        links = re.findall(r'<li><a href="#([^"]+)">', page)
        self.assertGreaterEqual(len(links), 4)
        for anchor in links:
            self.assertIn(f'id="{anchor}"', page)

    def test_external_links_open_safely_in_a_new_tab(self):
        page = self.client.get("/help/team-managed").get_data(as_text=True)
        for tag in re.findall(r'<a href="https?://[^>]+>', page):
            self.assertIn('rel="noopener noreferrer"', tag)

    def test_it_lists_exactly_the_fields_config_declares_for_each_issue_type(self):
        cfg = read_config(ROOT / "config.example.json")
        types = next(iter(cfg["projects"].values()))["issue_types"]
        self.assertEqual(set(types), {"Epic", "Story"})  # only Epic and Story are managed
        for issue_type, names in types.items():
            row = next(line for line in self.text.splitlines() if line.startswith(f"| **{issue_type}**"))
            for name in names:
                self.assertIn(name, row, f"{issue_type}: {name}")
            self.assertEqual(len(row.split("|")[2].split(",")), len(names))

    def test_it_never_mentions_task_or_bug_as_managed(self):
        self.assertIn("Task and Bug are not managed", self.text)

    def test_it_says_the_things_a_person_must_do(self):
        for needle in ("Space settings", "Work items", "Add fields", "Save changes", "both", "Epic", "Story"):
            self.assertIn(needle, self.text)

    def test_what_the_check_says_is_in_the_guide(self):
        # Drift test: the messages quoted in the guide are the ones the code produces.
        from jwi.fields.field_discovery import _layout_problem
        samples = {
            "not_on_layout": {"status": "not_on_layout"},
            "missing": {"status": "missing"},
            "type_mismatch": {"status": "type_mismatch", "detail": [["customfield_1", "x"]]},
            "ambiguous": {"status": "ambiguous", "detail": ["customfield_1", "customfield_2"]},
        }
        for status, res in samples.items():
            message = _layout_problem("DROP", "Epic", "Phase", res)
            phrase = {"not_on_layout": "is not on the Epic layout of this team-managed project. Add it in Space settings > Work items > Epic > Add fields, then Save changes",
                      "missing": "is not on the Epic layout and the site's field list does not show it either",
                      "type_mismatch": "is on the layout with a different type than config.json expects",
                      "ambiguous": "several custom fields on the layout share this name and type"}[status]
            self.assertIn(phrase, message)
            self.assertIn(phrase, self.text, status)

    def test_it_has_no_secret(self):
        self.assertNotRegex(self.text, r"ATATT[A-Za-z0-9_\-]{20,}")

    def test_a_missing_guide_is_a_readable_404(self):
        saved = app_module.TEAM_GUIDE_PATH
        app_module.TEAM_GUIDE_PATH = ROOT / "docs" / "support" / "nope.md"
        self.addCleanup(setattr, app_module, "TEAM_GUIDE_PATH", saved)
        r = self.client.get("/help/team-managed")
        self.assertEqual(r.status_code, 404)
        self.assertIn("SETUP-team-managed-fields.md", r.get_data(as_text=True))

    def test_the_accounts_guide_no_longer_says_team_managed_is_refused(self):
        text = (ROOT / "docs" / "support" / "SETUP-service-accounts.md").read_text(encoding="utf-8")
        self.assertNotIn("The tool refuses team-managed projects", text)
        self.assertIn("/help/team-managed", text)


# ---------------------------------------------------------------------------------------- JQL
class JqlQuotesTheProjectKey(DiscoveryCase):
    def test_quote(self):
        self.assertEqual(jql_quote("DROP"), '"DROP"')
        self.assertEqual(jql_quote('a"b\\c'), '"a\\"b\\\\c"')

    def test_the_duplicate_search_quotes_a_reserved_word_key(self):
        self.fake.on("GET", "3/search/jql", (200, {"issues": [], "isLast": True}))
        find_issues(self.client, "DROP", "10052")
        (req,) = self.fake.seen("GET", "3/search/jql")
        self.assertEqual(req["query"]["jql"], 'project = "DROP" AND issuetype = 10052')

    def test_no_jql_in_the_app_leaves_a_project_key_unquoted(self):
        # Every JQL string the app builds lives behind jql_quote: look for any other `project =` in the source.
        sources = [ROOT / "app.py"] + sorted((ROOT / "jwi").rglob("*.py"))
        self.assertEqual(len([s for s in sources if s.name != "__init__.py"]), 17, "app.py plus the 16 modules: the scan has shrunk")
        for path in sources:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if re.search(r"project\s*(=|in)\s*[^\s\"'{(]", line) and "jql" in line.lower():
                    self.fail(f"{path.name}:{number} builds JQL with an unquoted project: {line.strip()}")
                if re.search(r"project\s*=\s*\{", line) and "jql_quote" not in line:
                    self.fail(f"{path.name}:{number} puts a project key into JQL without jql_quote: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
