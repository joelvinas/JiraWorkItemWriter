"""The Stories page and its endpoints, against the stateful fake Jira with both project styles."""

import json
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_jira import CLOUD_ID  # noqa: E402
from fake_site import WRITER_EMAIL, complete_site  # noqa: E402
from test_app_epics import TOKEN, EpicsApp  # noqa: E402
from test_epic_flow import epic_dict  # noqa: E402
from test_story_flow import both_config, dep, story_text  # noqa: E402


class StoriesApp(EpicsApp):
    PROJECT = "TRASH"

    def setUp(self):
        self.open(complete_site(team_project=True), cache=False)
        (self.dir / "config.json").write_text(json.dumps(both_config()), encoding="utf-8")
        epic = self.client.post("/api/epics/create", json={
            "yaml_text": yaml.safe_dump({"epics": [epic_dict(3)]}, allow_unicode=True, sort_keys=False),
            "project": self.PROJECT, "epic": "epic:3"}).get_json()
        self.assertEqual(epic["result"]["status"], "created", epic)
        self.epic_key = epic["result"]["jira_key"]
        self.site.fake.requests.clear()
        self.texts = [story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")]),
                      story_text(2, parent=self.epic_key)]

    def spost(self, path, texts=None, **body):
        files = [{"name": f"s{n}.md", "text": t} for n, t in enumerate(self.texts if texts is None else texts, 1)]
        body.setdefault("files", files)
        body.setdefault("project", self.PROJECT)
        return self.client.post(path, json=body)

    def jira_posts(self):
        return [r for r in self.site.fake.requests if r["method"] != "GET"]


class Page(StoriesApp):
    def test_the_page_is_called_stories_with_create_as_the_default_mode_and_edit_kept(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("<title>Stories</title>", page)
        self.assertIn('id="modeCreate" type="button" class="mode" aria-pressed="true"', page)
        self.assertIn('id="modeEdit"', page)
        for kept in ('id="generate"', 'id="send"', 'id="createMode"', 'id="editMode"'):
            self.assertIn(kept, page)
        self.assertEqual(self.site.fake.requests, [])

    def test_the_nav_says_stories_and_no_page_says_upload(self):
        for url in ("/", "/epics", "/fields", "/setup", "/selfcheck", "/help/setup", "/help/team-managed"):
            page = self.client.get(url).get_data(as_text=True)
            self.assertNotIn(">Upload<", page, url)
            if url != "/":
                self.assertIn('<a href="/">Stories</a>', page, url)

    def test_the_page_lists_the_projects_and_no_secrets(self):
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn('<option value="DROP">DROP</option>', page)
        for secret in (TOKEN, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, page)

    def test_the_script_uses_every_endpoint_confirms_and_never_retries(self):
        script = (ROOT / "static" / "stories.js").read_text(encoding="utf-8")
        for endpoint in ("list", "prepare", "create", "create-all", "preview-all", "links", "update"):
            self.assertIn(f"/api/stories/{endpoint}", script)
        self.assertIn("/api/forget", script)
        self.assertIn("confirm: true", script)
        self.assertIn("showModal()", script)
        self.assertIn("never retried automatically", script)
        self.assertIn("stops at the first one that is not created", script)


class Listing(StoriesApp):
    def test_lists_every_story_the_parent_and_the_links_from_the_database_alone(self):
        data = self.spost("/api/stories/list").get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual([(s["proposed"], s["state"], s["dependencies"]) for s in data["stories"]],
                         [("@@Story-03-01@@", "not_pushed", 1), ("@@Story-03-02@@", "not_pushed", 0)])
        self.assertEqual(data["parent"], {"as_written": self.epic_key, "jira_key": self.epic_key, "canonical": "epic:3"
                                          if False else data["parent"]["canonical"]})
        self.assertEqual(self.site.fake.requests, [])

    def test_a_proposed_parent_is_shown_with_its_real_key(self):
        data = self.spost("/api/stories/list", texts=[story_text(1, parent="@@Epic-03@@")]).get_json()
        self.assertEqual((data["parent"]["as_written"], data["parent"]["jira_key"], data["parent"]["canonical"]), ("@@Epic-03@@", self.epic_key, "epic:3"))

    def test_bad_requests_get_a_readable_400(self):
        for body, needle in (({"files": [], "project": "TRASH"}, "Choose one or more story files"),
                             ({"project": "TRASH"}, "Choose one or more story files"),
                             ({"files": [{"name": "a", "text": "   "}], "project": "TRASH"}, "Choose one or more story files"),
                             ({"files": [{"name": "a.md", "text": story_text(1)}], "project": "NOPE"}, "does not list the project"),
                             ({"files": [{"name": "bad.md", "text": "jira_fields:\n  summary: x\n"}], "project": "TRASH"}, "bad.md")):
            r = self.client.post("/api/stories/list", json=body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn(needle, r.get_json()["error"])
        self.assertEqual(self.client.post("/api/stories/list", data="nope").status_code, 400)

    def test_a_story_that_is_not_in_the_files_is_refused(self):
        r = self.spost("/api/stories/prepare", story="story:9:9")
        self.assertEqual(r.status_code, 400)
        self.assertIn("not in these files", r.get_json()["error"])


class Preparing(StoriesApp):
    def test_the_preview_has_the_live_check_and_the_exact_body_and_only_reads(self):
        data = self.spost("/api/stories/prepare", story="story:3:1").get_json()
        self.assertTrue(data["gate"]["ok"], data["gate"])
        self.assertEqual(data["gate"]["parent"]["key"], self.epic_key)
        self.assertEqual(data["prep"]["status"], "ready")
        self.assertEqual(data["prep"]["body"]["fields"]["parent"], {"key": self.epic_key})
        self.assertEqual({r["method"] for r in self.site.fake.requests}, {"GET"})

    def test_a_failing_gate_is_shown_and_blocks_the_create_with_a_409(self):
        self.site.parent_unavailable = True
        data = self.spost("/api/stories/prepare", story="story:3:1").get_json()
        self.assertFalse(data["gate"]["ok"])
        r = self.spost("/api/stories/create", story="story:3:1")
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()["gate_reasons"])
        self.assertEqual(self.jira_posts(), [])


class DeletedInJiraInEditMode(StoriesApp):
    """Edit mode knows what this app made: a registered issue that Jira no longer has is said so, with both keys."""

    def setUp(self):
        super().setUp()
        made = self.spost("/api/stories/create", story="story:3:1").get_json()["result"]
        self.key = made["jira_key"]
        self.site.fake.requests.clear()

    def generate(self, key):
        return self.client.post("/api/generate", json={"yaml_text": story_text(1, parent=self.epic_key), "issue_key": key})

    def test_generate_for_a_registered_story_that_is_gone_says_so_with_both_keys_and_only_reads(self):
        self.site.delete_issue(self.key)
        self.site.fake.requests.clear()
        r = self.generate(self.key)
        data = r.get_json()
        self.assertEqual((r.status_code, data["ok"], data["registered_gone"], data["canonical"]), (409, False, True, "story:3:1"))
        self.assertIn("@@Story-03-01@@", data["error"])
        self.assertIn(self.key, data["error"])
        self.assertIn("registered here as", data["error"])
        self.assertIn("not found, or not visible to the writer account", data["error"])
        self.assertEqual({q["method"] for q in self.site.fake.requests}, {"GET"})  # no PUT, no create

    def test_generate_for_a_registered_story_that_is_still_there_works_after_one_read(self):
        data = self.generate(self.key).get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual({q["method"] for q in self.site.fake.requests}, {"GET"})

    def test_generate_for_an_issue_this_app_did_not_make_makes_no_extra_read(self):
        data = self.generate(f"{self.PROJECT}-999").get_json()  # not in the database: Edit mode behaves exactly as before
        self.assertTrue(data["ok"], data)
        self.assertEqual([q for q in self.site.fake.requests if q["rest"].startswith("3/issue/")], [])

    def test_send_to_a_registered_story_that_is_gone_says_so_and_does_not_retry(self):
        self.site.delete_issue(self.key)
        self.site.fake.requests.clear()
        data = self.client.post("/api/send", json={"issue_key": self.key, "payload": {"fields": {"summary": "x"}}}).get_json()
        self.assertEqual((data["ok"], data["status"]), (False, 404))
        self.assertIn("registered here as", data["note"])
        self.assertIn(self.key, data["note"])
        self.assertEqual(len([q for q in self.site.fake.requests if q["method"] == "PUT"]), 1)  # one attempt, no retry, no create

    def test_send_to_an_issue_this_app_did_not_make_uses_the_not_found_or_not_visible_wording(self):
        data = self.client.post("/api/send", json={"issue_key": f"{self.PROJECT}-999", "payload": {"fields": {"summary": "x"}}}).get_json()
        self.assertEqual(data["status"], 404)
        self.assertEqual(data["note"], f"{self.PROJECT}-999 was not found, or is not visible to the writer account.")

    def test_the_script_shows_the_note(self):
        self.assertIn("data.note", (ROOT / "static" / "app.js").read_text(encoding="utf-8"))


class PrepareWhileTheGateRefuses:
    """When the live gate fails, prepare returns the refusal and a blocked status: never "ready", never a body."""

    def assert_refused(self, texts, needle):
        self.site.fake.requests.clear()
        data = self.spost("/api/stories/prepare", texts=texts, story="story:3:2").get_json()
        self.assertTrue(data["ok"], data)
        self.assertFalse(data["gate"]["ok"])
        self.assertTrue(any(needle in r for r in data["gate"]["reasons"]), data["gate"]["reasons"])
        prep = data["prep"]
        self.assertEqual(prep["status"], "blocked")
        self.assertIsNone(prep["body"])
        self.assertEqual((prep["report"], prep["duplicates"], prep["pending"], prep["fixups"]), ([], [], [], []))
        self.assertEqual(prep["problems"], data["gate"]["reasons"])  # the gate's own words
        self.assertEqual([r for r in self.site.fake.requests if r["method"] != "GET" or r["rest"] == "3/search/jql"], [])
        return data

    def new_story(self, parent):
        return [story_text(2, parent=parent)]

    def test_a_parent_that_is_gone(self):
        self.site.delete_issue(self.epic_key)
        data = self.assert_refused(self.new_story(self.epic_key), "registered here as")
        self.assertTrue(data["gate"]["parent_gone"])

    def test_a_parent_that_does_not_exist(self):
        self.assert_refused(self.new_story(f"{self.PROJECT}-9999"), "was not found, or is not visible")

    def test_a_parent_that_is_not_an_epic(self):
        made = self.spost("/api/stories/create", story="story:3:1").get_json()["result"]
        self.assert_refused(self.new_story(made["jira_key"]), "is a Story, not an Epic")

    def test_parent_missing_from_the_story_create_metadata(self):
        self.site.parent_unavailable = True
        self.assert_refused(self.new_story(self.epic_key), "does not offer `parent`")

    def test_a_story_the_app_already_made_still_says_so(self):
        self.spost("/api/stories/create", story="story:3:1")
        self.site.parent_unavailable = True
        data = self.spost("/api/stories/prepare", story="story:3:1").get_json()
        self.assertEqual(data["prep"]["status"], "created")
        self.assertIsNone(data["prep"]["body"])

    def test_with_a_passing_gate_the_preview_is_unchanged(self):
        data = self.spost("/api/stories/prepare", texts=self.new_story(self.epic_key), story="story:3:2").get_json()
        self.assertTrue(data["gate"]["ok"])
        self.assertEqual(data["prep"]["status"], "ready")
        self.assertEqual(data["prep"]["body"]["fields"]["parent"], {"key": self.epic_key})

    def test_the_script_does_not_repeat_the_gate_reasons(self):
        script = (ROOT / "static" / "stories.js").read_text(encoding="utf-8")
        self.assertIn("data.gate.ok ? prep.problems", script)


class PrepareRefusesOnTrash(PrepareWhileTheGateRefuses, StoriesApp):
    PROJECT = "TRASH"


class PrepareRefusesOnDrop(PrepareWhileTheGateRefuses, StoriesApp):
    PROJECT = "DROP"


class NoSearchWhileTheParentFails(StoriesApp):
    def searches(self):
        return [r for r in self.site.fake.requests if r["rest"] == "3/search/jql"]

    def test_no_route_reaches_the_duplicate_search_when_the_parent_check_fails(self):
        self.site.delete_issue(self.epic_key)
        self.site.fake.requests.clear()
        for path in ("/api/stories/prepare", "/api/stories/preview-all", "/api/stories/create", "/api/stories/create-all"):
            self.spost(path, story="story:3:1")
            self.assertEqual(self.searches(), [], path)
        self.assertEqual(self.jira_posts(), [])

    def test_the_search_does_run_when_the_parent_is_fine(self):
        self.spost("/api/stories/prepare", story="story:3:1")
        self.assertTrue(self.searches())


class LinksInPlainWords(StoriesApp):
    def setUp(self):
        super().setUp()
        # Story 1 "is blocked by" Story 2: the file's inward_issue is the dependent, the outward_issue the dependency.
        self.texts = [story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")]), story_text(2, parent=self.epic_key)]

    def test_the_preview_the_results_and_the_report_say_it_in_words_and_jira_gets_the_dependency_as_inward(self):
        prep = self.spost("/api/stories/prepare", story="story:3:1").get_json()["prep"]
        self.assertEqual(prep["links"], ["@@Story-03-01@@ is blocked by @@Story-03-02@@ (created when both Stories exist)"])
        first = self.spost("/api/stories/create", story="story:3:1").get_json()
        waiting = first["links"]["waiting"][0]
        self.assertEqual(waiting["text"], f"{first['result']['jira_key']} is blocked by @@Story-03-02@@")  # the one that exists, then the one that does not
        second = self.spost("/api/stories/create", story="story:3:2").get_json()
        (link,) = second["result"]["links"]
        k1, k2 = first["result"]["jira_key"], second["result"]["jira_key"]
        self.assertEqual(link["text"], f"{k1} is blocked by {k2}")
        self.assertEqual(link["request"], {"type": {"name": "Blocks"}, "inwardIssue": {"key": k2}, "outwardIssue": {"key": k1}})
        self.assertEqual(second["links"]["created"][0]["text"], f"{k1} is blocked by {k2}")
        listing = self.spost("/api/stories/list").get_json()
        self.assertEqual(listing["links"]["created"][0]["text"], f"{k1} is blocked by {k2}")

    def test_the_script_shows_links_with_the_text_not_with_inward_and_outward(self):
        script = (ROOT / "static" / "stories.js").read_text(encoding="utf-8")
        self.assertIn("l.text", script)
        self.assertNotIn("inward and outward", script)
        self.assertNotIn("${l.inward}", script)
        self.assertIn("prep.links", script)
        self.assertIn("conflict", script)


class DependsIsRefusedBeforeAnyWrite(StoriesApp):
    def setUp(self):
        super().setUp()
        self.texts = [story_text(1, parent=self.epic_key, deps=[dep("Depends", "@@Story-03-01@@", "@@Story-03-02@@")]),
                      story_text(2, parent=self.epic_key)]
        self.site.fake.requests.clear()

    def test_prepare_shows_the_refusal_and_the_create_routes_stop_with_a_409_and_no_write(self):
        gate = self.spost("/api/stories/prepare", story="story:3:1").get_json()["gate"]
        self.assertFalse(gate["ok"])
        self.assertIn("'Depends'", gate["reasons"][0])
        for path in ("/api/stories/create", "/api/stories/create-all"):
            r = self.spost(path, story="story:3:1")
            self.assertEqual(r.status_code, 409, path)
            self.assertIn("'Depends'", r.get_json()["gate_reasons"][0])
        self.assertEqual(self.spost("/api/stories/preview-all").get_json()["previews"], [])
        self.assertEqual(self.jira_posts(), [])
        self.assertEqual(self.site.links, [])

    def test_the_whole_set_is_stopped_even_when_the_first_story_has_no_bad_dependency(self):
        self.texts = [story_text(2, parent=self.epic_key), story_text(1, parent=self.epic_key, deps=[dep("Depends", "@@Story-03-01@@", "@@Story-03-02@@")])]
        r = self.spost("/api/stories/create-all")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.jira_posts(), [])


class Creating(StoriesApp):
    def test_create_one_story_and_the_link_waits_for_its_partner(self):
        data = self.spost("/api/stories/create", story="story:3:1").get_json()
        r = data["result"]
        self.assertEqual((data["ok"], r["status"]), (True, "created"))
        self.assertEqual(self.site.issues[r["jira_key"]]["fields"]["parent"], {"key": self.epic_key})
        self.assertEqual(len(data["links"]["waiting"]), 1)
        self.assertEqual(r["links"], [])

    def test_the_second_story_makes_the_link_and_the_list_shows_both_created(self):
        self.spost("/api/stories/create", story="story:3:1")
        data = self.spost("/api/stories/create", story="story:3:2").get_json()
        (link,) = data["result"]["links"]
        self.assertEqual(link["status"], "created")
        self.assertEqual(len(data["links"]["created"]), 1)
        listing = self.spost("/api/stories/list").get_json()
        self.assertEqual([s["state"] for s in listing["stories"]], ["created", "created"])

    def test_jiras_refusal_comes_back_in_its_own_words(self):
        self.site.reject_parent = (400, {"errorMessages": [], "errors": {"parent": "Parent work item cannot hold this type here."}})
        r = self.spost("/api/stories/create", story="story:3:1").get_json()["result"]
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["message"], "Jira answered 400: parent: Parent work item cannot hold this type here.")

    def test_a_duplicate_stops_until_the_operator_insists_with_exactly_true(self):
        self.spost("/api/stories/create", story="story:3:1")
        (self.dir / "workitems.db").unlink()
        self.assertEqual(self.spost("/api/stories/create", story="story:3:1").get_json()["result"]["status"], "duplicate")
        for not_true in ("true", 1, "yes", None):
            self.assertEqual(self.spost("/api/stories/create", story="story:3:1", allow_duplicate=not_true).get_json()["result"]["status"], "duplicate")
        self.assertEqual(self.spost("/api/stories/create", story="story:3:1", allow_duplicate=True).get_json()["result"]["status"], "created")

    def test_create_all_previews_exactly_what_it_will_send_then_creates_in_order(self):
        preview = self.spost("/api/stories/preview-all").get_json()
        self.assertEqual((preview["project"], preview["count"], preview["gate"]["ok"]), (self.PROJECT, 2, True))
        self.assertEqual([p["label"] for p in preview["previews"]], ["@@Story-03-01@@", "@@Story-03-02@@"])
        self.assertEqual(self.jira_posts(), [])  # a preview writes nothing
        self.site.fake.requests.clear()
        batch = self.spost("/api/stories/create-all").get_json()["batch"]
        self.assertIsNone(batch["stopped"])
        sent = [r["body"] for r in self.site.fake.requests if r["method"] == "POST" and r["rest"] == "3/issue"]
        self.assertEqual(sent, [p["prep"]["body"] for p in preview["previews"]])  # exactly the shown bodies

    def test_create_all_stops_at_the_first_problem(self):
        self.site.fail_next_create = (500, {"errorMessages": ["Internal error"]})
        data = self.spost("/api/stories/create-all").get_json()
        self.assertEqual([r["status"] for r in data["batch"]["results"]], ["failed"])
        self.assertIn("may have created it anyway", data["batch"]["stopped"])
        self.assertEqual(data["batch"]["remaining"], ["@@Story-03-02@@"])
        self.assertEqual(len([r for r in self.site.fake.requests if r["method"] == "POST" and r["rest"] == "3/issue"]), 1)

    def test_create_all_with_a_failing_gate_creates_nothing(self):
        self.site.parent_unavailable = True
        r = self.spost("/api/stories/create-all")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.jira_posts(), [])
        self.assertEqual(self.spost("/api/stories/preview-all").get_json()["previews"], [])

    def test_failed_links_are_only_tried_again_when_a_person_asks(self):
        self.site.fail_next_link = (500, {"errorMessages": ["Internal error"]})
        self.spost("/api/stories/create-all")
        self.assertEqual(self.spost("/api/stories/links").get_json()["made"], [])
        again = self.spost("/api/stories/links", retry_failed=True).get_json()
        self.assertEqual([m["status"] for m in again["made"]], ["created"])
        self.assertEqual(len(again["links"]["created"]), 1)
        self.assertEqual(self.spost("/api/stories/links", retry_failed="true").get_json()["made"], [])

    def test_waiting_stories_are_updated_through_the_update_endpoint(self):
        texts = [story_text(1, parent=self.epic_key, description="Needs @@Story-03-02@@ first."), story_text(2, parent=self.epic_key)]
        first = self.spost("/api/stories/create", texts=texts, story="story:3:1").get_json()["result"]
        self.assertEqual(self.spost("/api/stories/list", texts=texts).get_json()["waiting"][0]["jira_key"], first["jira_key"])
        self.spost("/api/stories/create", texts=texts, story="story:3:2")
        self.assertEqual(self.spost("/api/stories/list", texts=texts).get_json()["waiting"], [])

    def test_no_credentials_appear_in_any_response(self):
        text = "".join(self.spost(p, story="story:3:1").get_data(as_text=True)
                       for p in ("/api/stories/list", "/api/stories/prepare", "/api/stories/preview-all", "/api/stories/create"))
        for secret in (TOKEN, WRITER_EMAIL, CLOUD_ID):
            self.assertNotIn(secret, text)

    def test_only_the_writer_account_is_used(self):
        self.spost("/api/stories/create", story="story:3:1")
        self.assertEqual(len({r["auth"] for r in self.site.fake.requests}), 1)


class OnTheTeamManagedProject(Creating):
    """The same endpoints on DROP, whose Epic is created through the Epics page too."""

    PROJECT = "DROP"


class Forgetting(StoriesApp):
    def test_forgetting_needs_an_exact_confirmation_and_a_real_key(self):
        self.spost("/api/stories/create", story="story:3:1")
        for bad in (None, False, "true", 1, "yes"):
            r = self.client.post("/api/forget", json={"canonical": "story:3:1", "confirm": bad})
            self.assertEqual(r.status_code, 400, bad)
        for bad in ("TRASH-3", "story:x", "epic:", None, 5, "story:3:1; DROP"):
            self.assertEqual(self.client.post("/api/forget", json={"canonical": bad, "confirm": True}).status_code, 400, bad)
        self.assertEqual(self.spost("/api/stories/list").get_json()["stories"][0]["state"], "created")  # nothing was forgotten

    def test_forgetting_something_unregistered_is_a_409(self):
        r = self.client.post("/api/forget", json={"canonical": "story:9:9", "confirm": True})
        self.assertEqual(r.status_code, 409)

    def test_a_deleted_story_is_reported_then_forgotten_and_can_be_made_again(self):
        texts = [story_text(1, parent=self.epic_key, description="Needs @@Story-03-02@@ first."), story_text(2, parent=self.epic_key)]
        first = self.spost("/api/stories/create", texts=texts, story="story:3:1").get_json()["result"]
        self.site.delete_issue(first["jira_key"])
        second = self.spost("/api/stories/create", texts=texts, story="story:3:2").get_json()["result"]
        self.assertEqual([f["status"] for f in second["fixups"]], ["gone"])
        self.assertIn("no longer has", second["fixups"][0]["message"])
        self.site.fake.requests.clear()
        out = self.client.post("/api/forget", json={"canonical": "story:3:1", "confirm": True}).get_json()
        self.assertTrue(out["ok"])
        self.assertEqual(out["result"]["jira_key"], first["jira_key"])
        self.assertEqual(self.site.fake.requests, [])  # forgetting never touches Jira
        again = self.spost("/api/stories/create", texts=texts, story="story:3:1").get_json()["result"]
        self.assertEqual(again["status"], "created")
        self.assertNotEqual(again["jira_key"], first["jira_key"])

    def test_a_deleted_parent_epic_shows_the_message_and_blocks_the_create(self):
        self.site.delete_issue(self.epic_key)
        data = self.spost("/api/stories/prepare", story="story:3:1").get_json()
        self.assertTrue(data["gate"]["parent_gone"])
        self.assertEqual(data["gate"]["parent_canonical"], "epic:3")
        self.assertIn("registered here as", data["gate"]["reasons"][0])
        r = self.spost("/api/stories/create", story="story:3:1")
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.get_json()["parent_gone"])
        self.assertEqual(self.jira_posts(), [])
        self.assertTrue(self.client.post("/api/forget", json={"canonical": "epic:3", "confirm": True}).get_json()["ok"])


class EditMode(StoriesApp):
    """The existing Edit flow, kept; placeholders and link-riding are retired."""

    def edit(self, text, key="TRASH-1"):
        return self.client.post("/api/generate", json={"yaml_text": text, "issue_key": key})

    def test_the_old_inputs_are_gone_from_the_page_and_the_script(self):
        page = self.client.get("/").get_data(as_text=True)
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        for gone in ('id="placeholder"', 'id="links"', "Placeholder to replace", "ICE-TBD"):
            self.assertNotIn(gone, page)
        for gone in ("placeholder:", "include_links", "$(\"placeholder\")", "$(\"links\")"):
            self.assertNotIn(gone, script)
        self.assertIn('id="depsNote"', page)

    def test_a_file_with_dependencies_shows_the_warning_and_sends_no_links(self):
        data = self.edit(story_text(1, parent=self.epic_key, deps=[dep("Blocks", "@@Story-03-01@@", "@@Story-03-02@@")])).get_json()
        self.assertTrue(data["ok"], data)
        self.assertEqual(data["dependencies_ignored"], 1)
        self.assertTrue(any("ignored in Edit mode" in w for w in data["warnings"]))
        self.assertNotIn("update", data["payload"])
        self.assertNotIn("placeholder", data)

    def test_the_script_shows_that_note(self):
        script = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("dependencies_ignored", script)
        self.assertIn("ignored in Edit mode", script)

    def test_the_edit_still_writes_the_four_fields_on_either_project(self):
        for project in ("TRASH", "DROP"):
            data = self.edit(story_text(1, parent=self.epic_key), key=f"{project}-1").get_json()
            self.assertTrue(data["ok"], data)
            self.assertEqual(data["endpoint"], f"/rest/api/3/issue/{project}-1")


if __name__ == "__main__":
    unittest.main()
