"""Setup (creating fields, contexts and screen placements) against a stateful fake of TRASH."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import ADMIN_EMAIL, CF, WRITER_EMAIL, JiraSite, the_users_site  # noqa: E402
from jwi.fields.field_discovery import discover  # noqa: E402
from jwi.fields.field_setup import apply, plan  # noqa: E402
from jwi.access.jira_client import JiraClient  # noqa: E402
from jwi.core.settings import Credentials  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

NEW_FIELDS = ["Phase", "Document Section Reference", "Relative Complexity Note", "Acceptance Criteria",
              "Technical & Architectural Guardrails", "Unit & Integration Test Specifications"]


class SetupCase(unittest.TestCase):
    def open(self, site):
        site.__enter__()
        self.addCleanup(site.__exit__)
        self.site = site
        self.config = trash_config()
        self.admin = JiraClient(Credentials("admin", ADMIN_EMAIL, "tok", CLOUD_ID), gateway=site.gateway, sleep=lambda s: None)
        self.writer = JiraClient(Credentials("writer", WRITER_EMAIL, "tok", CLOUD_ID), gateway=site.gateway, sleep=lambda s: None)
        self.addCleanup(self.admin.close)
        self.addCleanup(self.writer.close)
        return site

    def ids(self, p, *kinds):
        return [a["id"] for a in p["actions"] if not kinds or a["kind"] in kinds]

    def writer_ok(self):
        return discover(self.writer, self.config)["ok"]


class Plan(SetupCase):
    def test_the_users_site_needs_six_fields_and_nothing_else(self):
        self.open(the_users_site())
        p = plan(self.admin, self.config)
        self.assertEqual(self.ids(p), [f"field:{n}" for n in NEW_FIELDS])
        self.assertTrue(p["is_admin"])
        self.assertEqual(p["manual"], [])
        self.assertFalse(p["complete"])

    def test_the_plan_only_reads(self):
        self.open(the_users_site())
        plan(self.admin, self.config)
        self.assertEqual(self.site.methods_used(), {"GET"})

    def test_an_action_describes_itself(self):
        self.open(the_users_site())
        action = next(a for a in plan(self.admin, self.config)["actions"] if a["id"] == "field:Phase")
        self.assertEqual((action["kind"], action["group"]), ("field", "fields"))
        self.assertEqual(action["title"], "Create field 'Phase'")
        self.assertIn("textfield", action["detail"])
        self.assertEqual(action["params"]["searcherKey"], f"{CF}:textsearcher")

    def test_a_field_with_a_look_alike_name_is_not_the_field(self):
        """The old '[OLD] Phase' or 'customfield_10043' field does not count: the exact name is missing."""
        site = self.open(JiraSite())
        site.add_field("[OLD] Phase", f"{CF}:textfield", on_screens=(21,))
        p = plan(self.admin, self.config)
        self.assertIn("field:Phase", self.ids(p))

    def test_a_complete_site_has_nothing_to_do(self):
        site = self.open(JiraSite())
        for name, type_key, sid in [("Phase", "textfield", 21), ("Document Section Reference", "textfield", 21),
                                    ("Relative Complexity Note", "textarea", 21), ("Acceptance Criteria", "textarea", 19),
                                    ("Implementation Prompt", "textarea", 19), ("Technical & Architectural Guardrails", "textarea", 19),
                                    ("Unit & Integration Test Specifications", "textarea", 19)]:
            site.add_field(name, f"{CF}:{type_key}", on_screens=(sid,))
        p = plan(self.admin, self.config)
        self.assertTrue(p["complete"], p)
        self.assertEqual(p["actions"], [])

    def test_ambiguous_and_wrong_type_fields_are_left_for_a_person(self):
        site = self.open(JiraSite())
        site.add_field("Phase", f"{CF}:textfield")
        site.add_field("Phase", f"{CF}:textfield")  # two with the exact name: ambiguous
        site.add_field("Acceptance Criteria", f"{CF}:textfield")  # wrong type
        p = plan(self.admin, self.config)
        self.assertNotIn("field:Phase", self.ids(p))
        self.assertNotIn("field:Acceptance Criteria", self.ids(p))
        self.assertEqual(len(p["manual"]), 2)
        self.assertTrue(any("several custom fields" in m for m in p["manual"]))
        self.assertTrue(any("different type" in m for m in p["manual"]))

    def test_without_administer_jira_the_plan_says_so_and_cannot_see_screens(self):
        self.open(the_users_site(admin_enabled=False))
        p = plan(self.admin, self.config)
        self.assertFalse(p["is_admin"])
        self.assertTrue(p["denied"])
        self.assertEqual(self.ids(p, "screen", "context"), [])
        self.assertEqual(len(self.ids(p, "field")), 6)  # still listed: the field list is readable by anyone


class ApplyFields(SetupCase):
    def test_creating_fields_makes_them_exist_and_nothing_else_happens(self):
        site = self.open(the_users_site())
        out = apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        self.assertEqual(len(site.posts("field")), 6)
        self.assertEqual({r.removeprefix("3/") for r in site.posts("field")}, {"field"})
        self.assertEqual(site.methods_used(), {"GET", "POST"})  # additive only: nothing deleted or changed
        self.assertTrue(all(any(f["name"] == n for f in site.fields) for n in NEW_FIELDS))

    def test_the_created_field_has_the_declared_type_description_and_searcher(self):
        site = self.open(the_users_site())
        apply(self.admin, self.config, ["field:Acceptance Criteria"])
        body = next(r for r in site.fake.requests if r["method"] == "POST")["body"]
        self.assertEqual(body["name"], "Acceptance Criteria")
        self.assertEqual(body["type"], f"{CF}:textarea")
        self.assertEqual(body["searcherKey"], f"{CF}:textsearcher")
        self.assertIn("completed", body["description"])

    def test_only_the_approved_items_are_performed(self):
        site = self.open(the_users_site())
        out = apply(self.admin, self.config, ["field:Phase"])
        self.assertEqual(len(site.posts("field")), 1)
        self.assertEqual([r["id"] for r in out["results"]], ["field:Phase"])
        self.assertEqual(len(self.ids(out["plan"], "field")), 5)  # the rest are still offered

    def test_nothing_approved_means_nothing_done(self):
        site = self.open(the_users_site())
        out = apply(self.admin, self.config, [])
        self.assertEqual(out["results"], [])
        self.assertEqual(site.posts(), [])

    def test_repeating_an_apply_cannot_create_duplicates(self):
        site = self.open(the_users_site())
        ids = [f"field:{n}" for n in NEW_FIELDS]
        apply(self.admin, self.config, ids)
        second = apply(self.admin, self.config, ids)
        self.assertEqual(len(site.posts("field")), 6)  # still six creates in total
        self.assertTrue(all(r.get("skipped") for r in second["results"]))
        self.assertEqual([f["name"] for f in site.fields].count("Phase"), 1)

    def test_an_unknown_id_is_skipped_not_trusted(self):
        site = self.open(the_users_site())
        out = apply(self.admin, self.config, ["field:Jabberwocky", "delete:everything"])
        self.assertEqual(site.posts(), [])
        self.assertTrue(all(r.get("skipped") for r in out["results"]))

    def test_one_failed_create_is_reported_and_the_rest_still_happen(self):
        site = self.open(the_users_site())
        site.fail_create_for = {"Phase"}
        out = apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        by_id = {r["id"]: r for r in out["results"]}
        self.assertFalse(by_id["field:Phase"]["ok"])
        self.assertIn("500", by_id["field:Phase"]["message"])
        self.assertEqual(sum(r["ok"] for r in out["results"]), 5)
        self.assertEqual(len(site.posts("field")), 6)  # the 500 is not retried: a retry could duplicate
        self.assertIn("field:Phase", self.ids(out["plan"]))  # and it is offered again next time

    def test_without_administer_jira_every_create_fails_with_a_pointer(self):
        site = self.open(the_users_site(admin_enabled=False))
        out = apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        self.assertTrue(all(not r["ok"] for r in out["results"]))
        self.assertIn("administrators group", out["results"][0]["message"])
        self.assertFalse(any(f["name"] == "Phase" for f in site.fields))


class WhenTheFieldListLagsBehind(SetupCase):
    """Seen on TRASH: a freshly created field was missing from GET /field, so 'missing' could not be trusted."""

    def lagging_site(self):
        return self.open(the_users_site(list_hides_new_fields=True))

    def create_all(self):
        return apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])

    def test_the_plain_field_list_really_does_hide_the_new_fields(self):
        self.lagging_site()
        self.create_all()
        names = {f["name"] for f in self.admin.get("/field")}
        self.assertFalse(names & set(NEW_FIELDS))  # the premise of the incident
        self.assertFalse(discover(self.admin, self.config)["ok"])  # judged from that list alone they look missing

    def test_the_plan_still_knows_they_exist_and_does_not_offer_to_create_them_again(self):
        self.lagging_site()
        out = self.create_all()
        self.assertEqual(self.ids(out["plan"], "field"), [])
        self.assertEqual(self.ids(out["plan"]), ["screen:TRASH:19", "screen:TRASH:21"])  # it moves on to the screens

    def test_a_repeated_apply_creates_nothing_even_while_the_list_lags(self):
        site = self.lagging_site()
        ids = [f"field:{n}" for n in NEW_FIELDS]
        self.create_all()
        second = apply(self.admin, self.config, ids)
        self.assertEqual(len(site.posts("field")), 6)
        self.assertEqual([f["name"] for f in site.fields].count("Phase"), 1)
        self.assertTrue(all(r.get("skipped") for r in second["results"]))

    def test_the_writer_sees_the_fields_once_they_are_on_screens(self):
        self.lagging_site()
        self.create_all()
        self.assertFalse(self.writer_ok())
        apply(self.admin, self.config, ["screen:TRASH:19", "screen:TRASH:21"])
        self.assertTrue(self.writer_ok())

    def test_a_non_admin_falls_back_to_the_plain_list(self):
        from jwi.fields.field_setup import known_fields
        self.open(the_users_site(admin_enabled=False))
        names = {f["name"] for f in known_fields(self.admin, self.config)}
        self.assertIn("Implementation Prompt", names)
        self.assertNotIn("Phase", names)

    def test_known_fields_asks_by_name_and_finds_only_exact_matches_downstream(self):
        from jwi.fields.field_setup import known_fields
        site = self.open(JiraSite())
        site.add_field("Phase (old copy)", f"{CF}:textfield")  # a substring hit from /field/search
        listed = {f["name"] for f in known_fields(self.admin, self.config)}
        self.assertIn("Phase (old copy)", listed)
        self.assertIn("field:Phase", self.ids(plan(self.admin, self.config)))  # but it is not 'Phase'


class ApplyScreens(SetupCase):
    def finish_fields(self):
        apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        return plan(self.admin, self.config)

    def test_after_the_fields_exist_the_screens_are_offered_per_screen(self):
        self.open(the_users_site())
        p = self.finish_fields()
        self.assertEqual(self.ids(p), ["screen:TRASH:19", "screen:TRASH:21"])
        epic = next(a for a in p["actions"] if a["id"] == "screen:TRASH:21")
        self.assertEqual(epic["group"], "screens")
        self.assertEqual(sorted(epic["params"]["fields"]), ["Document Section Reference", "Phase", "Relative Complexity Note"])
        self.assertEqual(epic["params"]["tab_id"], 24)
        self.assertIn("Field Tab", epic["title"])

    def test_a_shared_screen_is_flagged_before_anything_is_added(self):
        self.open(the_users_site())
        story = next(a for a in self.finish_fields()["actions"] if a["id"] == "screen:TRASH:19")
        self.assertIn("also used by: Bug", story["detail"])
        self.assertIn("never widens", story["detail"])

    def test_an_unshared_screen_has_no_warning(self):
        self.open(the_users_site())
        epic = next(a for a in self.finish_fields()["actions"] if a["id"] == "screen:TRASH:21")
        self.assertEqual(epic["detail"], "")

    def test_adding_to_screens_makes_the_fields_creatable_for_the_writer(self):
        site = self.open(the_users_site())
        self.assertFalse(self.writer_ok())  # the writer cannot use the new fields yet
        self.finish_fields()
        out = apply(self.admin, self.config, ["screen:TRASH:19", "screen:TRASH:21"])
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        self.assertTrue(out["plan"]["complete"], out["plan"])
        self.assertTrue(self.writer_ok())  # Test 3 in the old .bat files: the writer can create issues now
        self.assertEqual(site.methods_used(), {"GET", "POST"})

    def test_only_fields_that_are_not_already_on_the_screen_are_added(self):
        site = self.open(the_users_site())
        p = self.finish_fields()
        story = next(a for a in p["actions"] if a["id"] == "screen:TRASH:19")
        self.assertNotIn("Implementation Prompt", story["params"]["fields"])  # it already had its exact name and place
        apply(self.admin, self.config, ["screen:TRASH:19"])
        self.assertEqual(len(site.posts("screens/19")), 3)

    def test_a_screen_with_no_tabs_is_left_for_a_person(self):
        site = self.open(the_users_site())
        self.finish_fields()
        site.screens[21]["tabs"] = []
        p = plan(self.admin, self.config)
        self.assertNotIn("screen:TRASH:21", self.ids(p))
        self.assertTrue(any("has no tabs" in m for m in p["manual"]))


class ApplyContexts(SetupCase):
    def test_jira_normally_gives_a_new_field_its_own_context(self):
        self.open(the_users_site(auto_context=True))
        apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        self.assertEqual(self.ids(plan(self.admin, self.config), "context"), [])

    def test_a_field_with_no_context_gets_one_limited_to_its_project_and_issue_types(self):
        site = self.open(the_users_site(auto_context=False))
        apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])
        p = plan(self.admin, self.config)
        contexts = {a["id"]: a for a in p["actions"] if a["kind"] == "context"}
        self.assertEqual(len(contexts), 6)
        phase = contexts["context:Phase:TRASH"]
        self.assertEqual(phase["params"]["projectIds"], ["10003"])
        self.assertEqual(phase["params"]["issueTypeIds"], ["10000"])  # Epic only
        self.assertEqual(contexts["context:Acceptance Criteria:TRASH"]["params"]["issueTypeIds"], ["10017"])  # Story only
        self.assertEqual(phase["group"], "fields")
        out = apply(self.admin, self.config, list(contexts))
        self.assertTrue(all(r["ok"] for r in out["results"]), out["results"])
        self.assertEqual(self.ids(out["plan"], "context"), [])
        self.assertEqual(len(site.posts("field/")), 6)

    def test_the_full_three_round_setup_reaches_a_state_the_writer_can_use(self):
        self.open(the_users_site(auto_context=False))
        apply(self.admin, self.config, [f"field:{n}" for n in NEW_FIELDS])  # round 1: fields
        p = plan(self.admin, self.config)
        apply(self.admin, self.config, self.ids(p, "context"))  # round 2: contexts
        p = plan(self.admin, self.config)
        out = apply(self.admin, self.config, self.ids(p, "screen"))  # round 3: screens
        self.assertTrue(out["plan"]["complete"], out["plan"])
        self.assertTrue(self.writer_ok())


if __name__ == "__main__":
    unittest.main()
