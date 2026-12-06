"""The Epics page and its endpoints, against the stateful fake Jira."""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app as app_module  # noqa: E402
from clients import api_client  # noqa: E402
from jwi.core.adf import adf_to_text, field_to_adf  # noqa: E402
from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import WRITER_EMAIL, complete_site, the_users_site  # noqa: E402
from jwi.fields.field_discovery import cache_from, discover  # noqa: E402
from jwi.access.jira_client import JiraClient  # noqa: E402
from jwi.core.settings import Credentials, Settings  # noqa: E402
from test_epic_flow import epic_dict  # noqa: E402
from test_field_discovery import trash_config  # noqa: E402

TOKEN = "s3cret-writer-token"


def epics_text(*epics):
    return yaml.safe_dump({"epics": list(epics)}, allow_unicode=True, sort_keys=False)


THREE = epics_text(
    epic_dict(1, "Needs @@Epic-02@@ first, then @@Epic-03@@."),
    epic_dict(2, "Builds on @@Epic-01@@ and is read by @@Epic-03@@."),
    epic_dict(3, "Final epic; refers back to @@Epic-01@@ and @@Epic-02@@."))


class EpicsApp(unittest.TestCase):
    def open(self, site, cache=True):
        site.__enter__()
        self.addCleanup(site.__exit__)
        self.site = site
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / ".env.writer").write_text(f"JIRA_EMAIL={WRITER_EMAIL}\nJIRA_API_TOKEN={TOKEN}\nJIRA_CLOUD_ID={CLOUD_ID}\n", encoding="utf-8")
        (self.dir / "config.json").write_text(json.dumps(trash_config()), encoding="utf-8")
        self._saved = app_module.settings
        app_module.settings = Settings(self.dir, gateway=site.gateway)
        self.addCleanup(setattr, app_module, "settings", self._saved)
        self.client = api_client(app_module.app)
        if cache:
            with JiraClient(Credentials("writer", WRITER_EMAIL, TOKEN, CLOUD_ID), gateway=site.gateway, sleep=lambda s: None) as c:
                (self.dir / "field_ids.json").write_text(json.dumps(cache_from(discover(c, trash_config()))), encoding="utf-8")
        self.site.fake.requests.clear()
        return site

    def post(self, path, **body):
        body.setdefault("yaml_text", THREE)
        body.setdefault("project", "TRASH")
        return self.client.post(path, json=body)

    def jira_calls(self):
        return [r for r in self.site.fake.requests]

    def text(self, key, field="description"):
        return adf_to_text(self.site.issues[key]["fields"][field])


class Page(EpicsApp):
    def test_page_renders_with_the_projects_and_no_secrets_and_no_jira_call(self):
        self.open(complete_site())
        page = self.client.get("/epics").get_data(as_text=True)
        self.assertIn("Epics", page)
        self.assertIn('<option value="TRASH">TRASH</option>', page)
        for secret in (TOKEN, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, page)
        self.assertEqual(self.jira_calls(), [])

    def test_page_says_which_setting_is_missing(self):
        self.open(complete_site())
        (self.dir / ".env.writer").unlink()
        page = self.client.get("/epics").get_data(as_text=True)
        self.assertIn(".env.writer", page)
        self.assertIn('data-configured="false"', page)

    def test_the_script_uses_exactly_the_four_endpoints_and_confirms_before_creating(self):
        script = (ROOT / "static" / "epics.js").read_text(encoding="utf-8")
        for endpoint in ("list", "prepare", "create", "update"):
            self.assertIn(f"/api/epics/{endpoint}", script)
        self.assertIn("showModal()", script)  # a confirmation stands between a click and a new issue
        self.assertIn("never retried automatically", script)

    def test_the_page_is_in_the_navigation_first(self):
        self.open(complete_site())
        page = self.client.get("/epics").get_data(as_text=True)
        self.assertLess(page.index('href="/"'), page.index('href="/fields"'))


class ListingEpics(EpicsApp):
    def setUp(self):
        self.open(complete_site())

    def test_lists_every_epic_with_where_it_stands(self):
        data = self.post("/api/epics/list").get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["shape"], "epics")
        self.assertEqual([(e["proposed"], e["state"]) for e in data["epics"]],
                         [("@@Epic-01@@", "not_pushed"), ("@@Epic-02@@", "not_pushed"), ("@@Epic-03@@", "not_pushed")])
        self.assertEqual(data["waiting"], [])

    def test_it_reads_only_our_own_database(self):
        self.post("/api/epics/list")
        self.assertEqual(self.jira_calls(), [])

    def test_the_database_is_created_where_settings_say(self):
        self.post("/api/epics/list")
        self.assertTrue((self.dir / "workitems.db").is_file())

    def test_after_creating_the_list_shows_the_key_and_what_is_still_waiting(self):
        self.post("/api/epics/create", epic="epic:1")
        data = self.post("/api/epics/list").get_json()
        first = data["epics"][0]
        self.assertEqual((first["state"], first["jira_key"]), ("created", "TRASH-1"))
        self.assertEqual(first["waiting_on"], ["@@Epic-02@@", "@@Epic-03@@"])
        (w,) = data["waiting"]
        self.assertEqual((w["label"], w["jira_key"]), ("@@Epic-01@@", "TRASH-1"))
        self.assertEqual([(t["label"], t["exists"]) for t in w["targets"]], [("@@Epic-02@@", False), ("@@Epic-03@@", False)])

    def test_an_exported_epic_shows_its_own_key(self):
        text = "key: TRASH-12\nproposed_key: '@@Epic-01@@'\njira_id: '10051'\nsummary: x\ndescription: y\nphase: p\ndocument_section_reference: s\nrelative_complexity_note: n\n"
        (e,) = self.post("/api/epics/list", yaml_text=text).get_json()["epics"]
        self.assertEqual((e["state"], e["jira_key"]), ("has_key", "TRASH-12"))

    def test_file_warnings_and_epic_warnings_come_along(self):
        text = epics_text(epic_dict(1, relative_complexity_note=None), epic_dict(3))
        data = self.post("/api/epics/list", yaml_text=text).get_json()
        self.assertTrue(any("not numbered" in w for w in data["file_warnings"]))
        self.assertTrue(any("relative_complexity_note is missing" in w for w in data["epics"][0]["warnings"]))


class BadRequests(EpicsApp):
    def setUp(self):
        self.open(complete_site())

    def test_each_refusal_is_json_with_a_message(self):
        cases = [
            (dict(yaml_text=""), "Choose an Epics file"),
            (dict(project="NOPE"), "does not list the project"),
            (dict(yaml_text="a: [x\n"), "line"),
            (dict(yaml_text="jira_fields:\n  key: x\n"), "story file"),
            (dict(yaml_text="epics: []\n"), "no Epics"),
        ]
        for body, fragment in cases:
            r = self.post("/api/epics/list", **body)
            self.assertEqual(r.status_code, 400, body)
            self.assertFalse(r.get_json()["ok"])
            self.assertIn(fragment, r.get_json()["error"], body)

    def test_a_body_that_is_not_json_is_refused(self):
        for path in ("list", "prepare", "create", "update"):
            r = self.client.post(f"/api/epics/{path}", data="yaml_text=x", content_type="application/x-www-form-urlencoded")
            self.assertEqual(r.status_code, 400, path)
            self.assertFalse(r.get_json()["ok"])

    def test_an_epic_that_is_not_in_the_file(self):
        for path in ("prepare", "create"):
            r = self.post(f"/api/epics/{path}", epic="epic:99")
            self.assertEqual(r.status_code, 400)
            self.assertIn("not in the file", r.get_json()["error"])
        self.assertEqual(self.post("/api/epics/create", epic=None).status_code, 400)

    def test_without_credentials_nothing_is_sent(self):
        (self.dir / ".env.writer").unlink()
        r = self.post("/api/epics/list")
        self.assertEqual(r.status_code, 400)
        self.assertIn(".env.writer", r.get_json()["error"])
        self.assertEqual(self.jira_calls(), [])

    def test_an_unreachable_jira_is_a_clean_502(self):
        app_module.settings = Settings(self.dir, gateway="http://127.0.0.1:9/ex/jira")
        r = self.post("/api/epics/prepare", epic="epic:1")
        self.assertEqual(r.status_code, 502)
        self.assertIn("Could not reach Jira", r.get_json()["error"])
        self.assertNotIn(TOKEN, r.get_data(as_text=True))

    def test_a_switched_off_writer_is_explained_without_html(self):
        self.site.disabled_accounts.add(WRITER_EMAIL)
        r = self.post("/api/epics/prepare", epic="epic:1")
        self.assertEqual(r.status_code, 502)
        self.assertIn("Jira refused the request", r.get_json()["error"])
        for junk in ("<html", "<script", "(null)"):
            self.assertNotIn(junk, r.get_data(as_text=True))


class Preview(EpicsApp):
    def setUp(self):
        self.open(complete_site())

    def test_gate_and_request_for_a_ready_epic(self):
        data = self.post("/api/epics/prepare", epic="epic:1").get_json()
        self.assertTrue(data["gate"]["ok"], data["gate"])
        prep = data["prep"]
        self.assertEqual((prep["status"], prep["epic"]), ("ready", "epic:1"))
        self.assertEqual(prep["body"]["fields"]["issuetype"], {"id": "10000"})
        self.assertEqual(prep["pending"], ["epic:2", "epic:3"])
        self.assertEqual([r["yaml_key"] for r in prep["report"]][:2], ["summary", "description"])

    def test_the_preview_changes_nothing(self):
        self.post("/api/epics/prepare", epic="epic:1")
        self.assertEqual({r["method"] for r in self.jira_calls()}, {"GET"})
        self.assertEqual(self.site.issues, {})

    def test_a_failing_gate_is_reported_with_its_reasons(self):
        self.site.screens[21]["fields"].discard(self.site.field_id("Phase"))
        data = self.post("/api/epics/prepare", epic="epic:1").get_json()
        self.assertFalse(data["gate"]["ok"])
        self.assertTrue(any("'Phase' is not creatable" in r for r in data["gate"]["reasons"]))

    def test_duplicates_are_shown_in_the_preview(self):
        self.site.__exit__()  # replace the site with one that already holds an Epic of that name
        self.open(complete_site())
        with JiraClient(Credentials("writer", WRITER_EMAIL, TOKEN, CLOUD_ID), gateway=self.site.gateway, sleep=lambda s: None) as c:
            c.post("/issue", {"fields": {"project": {"key": "TRASH"}, "issuetype": {"id": "10000"}, "summary": "Epic 1 title"}})
        prep = self.post("/api/epics/prepare", epic="epic:1").get_json()["prep"]
        self.assertEqual([d["key"] for d in prep["duplicates"]], ["TRASH-1"])


class Creating(EpicsApp):
    def setUp(self):
        self.open(complete_site())

    def test_create_one_epic(self):
        data = self.post("/api/epics/create", epic="epic:1").get_json()
        r = data["result"]
        self.assertEqual((data["ok"], r["status"], r["jira_key"]), (True, "created", "TRASH-1"))
        self.assertEqual(self.site.issues["TRASH-1"]["fields"]["summary"], "Epic 1 title")
        self.assertEqual(self.text("TRASH-1"), "Needs @@Epic-02@@ first, then @@Epic-03@@.")

    def test_the_whole_sequence_through_the_routes_ends_with_real_keys(self):
        for n in (1, 2, 3):
            self.assertEqual(self.post("/api/epics/create", epic=f"epic:{n}").get_json()["result"]["status"], "created")
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first, then TRASH-3.")
        self.assertEqual(self.text("TRASH-2"), "Builds on TRASH-1 and is read by TRASH-3.")
        self.assertEqual(self.text("TRASH-3"), "Final epic; refers back to TRASH-1 and TRASH-2.")
        self.assertEqual(self.post("/api/epics/list").get_json()["waiting"], [])

    def test_creating_the_second_epic_reports_the_update_of_the_first(self):
        self.post("/api/epics/create", epic="epic:1")
        r = self.post("/api/epics/create", epic="epic:2").get_json()["result"]
        (fix,) = r["fixups"]
        self.assertEqual((fix["label"], fix["jira_key"], fix["status"], fix["fields"]), ("@@Epic-01@@", "TRASH-1", "updated", ["description"]))

    def test_creating_twice_makes_one_epic(self):
        self.post("/api/epics/create", epic="epic:1")
        again = self.post("/api/epics/create", epic="epic:1").get_json()["result"]
        self.assertEqual(again["status"], "created")
        self.assertIn("already created as TRASH-1", again["message"])
        self.assertEqual(len(self.site.issues), 1)

    def test_a_failing_gate_stops_the_create_with_a_409_and_sends_no_post(self):
        self.site.screens[21]["fields"].discard(self.site.field_id("Phase"))
        r = self.post("/api/epics/create", epic="epic:1")
        self.assertEqual(r.status_code, 409)
        self.assertIn("cannot create this Epic yet", r.get_json()["error"])
        self.assertTrue(r.get_json()["gate_reasons"])
        self.assertEqual(self.site.issues, {})

    def test_the_gate_is_checked_live_not_trusted_from_a_saved_file(self):
        self.post("/api/epics/prepare", epic="epic:1")  # passes now
        self.site.screens[21]["fields"].discard(self.site.field_id("Phase"))  # then Jira changes
        self.assertEqual(self.post("/api/epics/create", epic="epic:1").status_code, 409)

    def test_a_duplicate_stops_the_create_until_the_operator_insists(self):
        self.post("/api/epics/create", epic="epic:1")
        (self.dir / "workitems.db").unlink()  # the database is lost
        stopped = self.post("/api/epics/create", epic="epic:1").get_json()["result"]
        self.assertEqual((stopped["status"], [d["key"] for d in stopped["duplicates"]]), ("duplicate", ["TRASH-1"]))
        self.assertEqual(len(self.site.issues), 1)
        for not_true in ("true", 1, "yes", None):
            self.assertEqual(self.post("/api/epics/create", epic="epic:1", allow_duplicate=not_true).get_json()["result"]["status"], "duplicate")
        forced = self.post("/api/epics/create", epic="epic:1", allow_duplicate=True).get_json()["result"]
        self.assertEqual(forced["status"], "created")
        self.assertEqual(len(self.site.issues), 2)

    def test_a_jira_error_is_passed_through_in_the_result(self):
        self.site.fail_next_create = (400, {"errorMessages": [], "errors": {"description": "Something is wrong."}})
        r = self.post("/api/epics/create", epic="epic:1").get_json()["result"]
        self.assertEqual((r["status"], r["maybe_created"]), ("failed", False))
        self.assertIn("description: Something is wrong.", r["message"])

    def test_an_ambiguous_failure_says_the_epic_may_exist(self):
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        r = self.post("/api/epics/create", epic="epic:1").get_json()["result"]
        self.assertEqual((r["status"], r["maybe_created"]), ("failed", True))

    def test_no_credentials_appear_in_any_response(self):
        text = "".join(self.post(p, epic="epic:1").get_data(as_text=True) for p in ("/api/epics/list", "/api/epics/prepare", "/api/epics/create"))
        for secret in (TOKEN, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, text)

    def test_only_the_writer_account_is_used(self):
        self.post("/api/epics/create", epic="epic:1")
        self.assertEqual(len({r["auth"] for r in self.site.fake.requests}), 1)

    def test_a_missing_field_cache_is_rebuilt_from_jira_first(self):
        (self.dir / "field_ids.json").unlink()
        self.assertEqual(self.post("/api/epics/create", epic="epic:1").get_json()["result"]["status"], "created")
        self.assertTrue((self.dir / "field_ids.json").is_file())


class UpdatingWaitingEpics(EpicsApp):
    def setUp(self):
        self.open(complete_site())
        self.post("/api/epics/create", epic="epic:1")
        self.site.person_edits("TRASH-1", description=field_to_adf("A person rewrote this.", "text"))
        self.created = self.post("/api/epics/create", epic="epic:2").get_json()["result"]

    def test_the_blocked_update_is_reported_with_what_a_person_changed(self):
        (fix,) = self.created["fixups"]
        self.assertEqual(fix["status"], "blocked")
        (change,) = fix["changes"]
        self.assertEqual((change["field"], change["in_jira_now"], change["ours"]),
                         ("description", "A person rewrote this.", "Needs TRASH-2 first, then @@Epic-03@@."))
        self.assertEqual(self.text("TRASH-1"), "A person rewrote this.")

    def waiting(self, data):
        return {w["label"]: w for w in data["waiting"]}

    def test_it_stays_in_the_waiting_list_with_its_target_ready(self):
        waiting = self.waiting(self.post("/api/epics/list").get_json())
        self.assertEqual(set(waiting), {"@@Epic-01@@", "@@Epic-02@@"})  # Epic 2 also mentions Epic 3, which does not exist yet
        first = waiting["@@Epic-01@@"]
        self.assertEqual((first["jira_key"], [(t["label"], t["exists"]) for t in first["targets"]]),
                         ("TRASH-1", [("@@Epic-02@@", True), ("@@Epic-03@@", False)]))
        self.assertEqual([(t["label"], t["exists"]) for t in waiting["@@Epic-02@@"]["targets"]], [("@@Epic-03@@", False)])

    def test_updating_without_force_is_blocked_again(self):
        data = self.post("/api/epics/update").get_json()
        self.assertEqual([f["status"] for f in data["fixups"]], ["blocked"])
        self.assertEqual(self.text("TRASH-1"), "A person rewrote this.")

    def test_force_must_be_exactly_true(self):
        for not_true in ("true", 1, "yes"):
            data = self.post("/api/epics/update", force=not_true).get_json()
            self.assertEqual([f["status"] for f in data["fixups"]], ["blocked"])

    def test_forcing_one_epic_overwrites_it_and_leaves_the_waiting_list_shorter(self):
        data = self.post("/api/epics/update", sources=["epic:1"], force=True).get_json()
        self.assertEqual([f["status"] for f in data["fixups"]], ["updated"])
        self.assertEqual(self.text("TRASH-1"), "Needs TRASH-2 first, then @@Epic-03@@.")
        first = self.waiting(data)["@@Epic-01@@"]
        self.assertEqual([(t["label"], t["exists"]) for t in first["targets"] if t["exists"]], [])  # the ready one is done
        self.assertEqual([t["label"] for t in first["targets"]], ["@@Epic-03@@"])  # only Epic 3 is still awaited

    def test_sources_must_be_a_list_of_text(self):
        for bad in ("epic:1", [1], {"a": 1}):
            r = self.post("/api/epics/update", sources=bad)
            self.assertEqual(r.status_code, 400, bad)

    def test_updating_a_source_that_is_not_waiting_does_nothing(self):
        data = self.post("/api/epics/update", sources=["epic:9"]).get_json()
        self.assertEqual(data["fixups"], [])

    def test_a_blocked_epic_is_not_touched_by_later_creations_either(self):
        self.post("/api/epics/create", epic="epic:3")
        self.assertEqual(self.text("TRASH-1"), "A person rewrote this.")  # still the person's text, never overwritten silently


class AdoptingExistingEpics(EpicsApp):
    """The database was lost after Epics 1 and 2 were created."""

    def setUp(self):
        self.open(complete_site())
        self.post("/api/epics/create", epic="epic:1")
        self.post("/api/epics/create", epic="epic:2")
        (self.dir / "workitems.db").unlink()
        self.site.fake.requests.clear()

    def test_reconcile_finds_them_and_only_reads(self):
        data = self.post("/api/epics/reconcile").get_json()
        self.assertTrue(data["ok"])
        by = {m["epic"]: m["status"] for m in data["matches"]}
        self.assertEqual((by["epic:1"], by["epic:2"]), ("match", "match"))
        self.assertNotIn("epic:3", [e for e, s in by.items() if s != "no_match"])
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})

    def test_adopt_records_without_writing_to_jira(self):
        data = self.post("/api/epics/adopt", epics=["epic:1", "epic:2"]).get_json()
        self.assertEqual([r["status"] for r in data["results"]], ["adopted", "adopted"])
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})
        states = {e["canonical"]: (e["state"], e["jira_key"], e["adopted"]) for e in self.post("/api/epics/list").get_json()["epics"]}
        self.assertEqual(states["epic:1"], ("created", "TRASH-1", True))
        self.assertEqual(states["epic:3"][0], "not_pushed")

    def test_adopt_validates_its_list(self):
        for bad in (None, [], "epic:1", [1], ["epic:1", 2]):
            r = self.post("/api/epics/adopt", epics=bad)
            self.assertEqual(r.status_code, 400, bad)
            self.assertFalse(r.get_json()["ok"])

    def test_merge_needs_a_jira_key(self):
        for bad in (None, "", "trash-1", "TRASH-1; DROP", 5):
            self.assertEqual(self.post("/api/epics/merge", epic="epic:1", issue_key=bad).status_code, 400, bad)

    def test_merge_registers_the_chosen_issue(self):
        r = self.post("/api/epics/merge", epic="epic:1", issue_key="TRASH-1").get_json()
        self.assertEqual((r["ok"], r["result"]["status"], r["result"]["jira_key"]), (True, "adopted", "TRASH-1"))
        self.assertEqual({q["method"] for q in self.site.fake.requests}, {"GET"})

    def test_decline_needs_the_exact_confirmation(self):
        for not_true in (None, False, "true", 1, "yes"):
            r = self.post("/api/epics/decline", epic="epic:1", issue_key="TRASH-1", confirm=not_true).get_json()
            self.assertNotEqual(r.get("result", {}).get("status"), "declined", not_true)
        self.assertNotIn("declined", self.client.post("/api/epics/reconcile", json={"yaml_text": THREE, "project": "TRASH"}).get_data(as_text=True))

    def test_a_confirmed_decline_stops_the_offer(self):
        r = self.post("/api/epics/decline", epic="epic:1", issue_key="TRASH-1", confirm=True).get_json()
        self.assertEqual(r["result"]["status"], "declined")
        by = {m["epic"]: m["status"] for m in self.post("/api/epics/reconcile").get_json()["matches"]}
        self.assertNotEqual(by.get("epic:1"), "match")

    def test_no_credentials_appear_in_any_response(self):
        text = "".join(self.post(p, epic="epic:1", issue_key="TRASH-1", epics=["epic:1"]).get_data(as_text=True)
                       for p in ("/api/epics/reconcile", "/api/epics/adopt", "/api/epics/merge"))
        for secret in (TOKEN, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, text)

    def test_the_script_asks_before_registering_and_double_confirms_never(self):
        script = (ROOT / "static" / "epics.js").read_text(encoding="utf-8")
        for endpoint in ("reconcile", "adopt", "merge", "decline"):
            self.assertIn(f"/api/epics/{endpoint}", script)
        self.assertIn("confirm: true", script)
        self.assertIn("no way to undo", script)


class WithoutTheFields(EpicsApp):
    def test_a_site_with_missing_fields_blocks_every_create(self):
        self.open(the_users_site(), cache=False)
        r = self.post("/api/epics/create", epic="epic:1")
        self.assertIn(r.status_code, (400, 409))  # no cache can be built, or the gate refuses
        self.assertFalse(r.get_json()["ok"])
        self.assertEqual(self.site.issues, {})


if __name__ == "__main__":
    unittest.main()
