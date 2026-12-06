"""Epic export: the files the Mise agent is given."""
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jwi.flows import export  # noqa: E402
from jwi.core.adf import adf_to_text  # noqa: E402
from jwi.flows.intake import parse_epics  # noqa: E402
from jwi.core.store import Store  # noqa: E402
from test_app_epics import EpicsApp, THREE, epics_text  # noqa: E402
from fake_site import complete_site  # noqa: E402
from test_epic_flow import epic_dict  # noqa: E402

MULTI = "Line one.\n\n  IN SCOPE: (1) a, (2) b.\nLast line with @@Epic-02@@ and 'quotes': colons."


class Dumping(unittest.TestCase):
    def test_multi_line_text_is_a_block_and_round_trips(self):
        text = export.dump({"key": "TRASH-1", "description": MULTI, "phase": "Phase 1"})
        self.assertIn("description: |", text)
        self.assertEqual(yaml.safe_load(text)["description"], MULTI)

    def test_order_is_kept_and_proposed_key_is_quoted(self):
        text = export.dump({"key": "TRASH-1", "proposed_key": "@@Epic-01@@", "jira_id": "10051", "summary": "S"})
        self.assertEqual(list(yaml.safe_load(text)), ["key", "proposed_key", "jira_id", "summary"])
        self.assertEqual(yaml.safe_load(text)["jira_id"], "10051")  # still text, not a number
        self.assertEqual(yaml.safe_load(text)["proposed_key"], "@@Epic-01@@")

    def test_awkward_text_still_survives(self):
        for awkward in ("trailing space \nnext", " leading\nspace", "tab\there\nand more", "ünïcode ✓\nline", "a\r\nb"):
            self.assertEqual(yaml.safe_load(export.dump({"d": awkward}))["d"], awkward.replace("\r\n", "\n"))

    def test_no_anchors_are_written_for_repeated_text(self):
        same = "x\ny"
        self.assertNotIn("&", export.dump({"a": same, "b": same}))


class Exporting(EpicsApp):
    def setUp(self):
        self.open(complete_site())

    def export(self, **extra):
        return self.post("/api/epics/export", **extra).get_json()

    def test_nothing_created_means_nothing_exported_and_all_listed(self):
        data = self.export()
        self.assertEqual((data["files"], data["combined"]), ([], None))
        self.assertEqual(data["not_created"], ["@@Epic-01@@", "@@Epic-02@@", "@@Epic-03@@"])

    def test_a_created_epic_shows_the_real_key_and_keeps_the_proposed_one(self):
        self.post("/api/epics/create", epic="epic:1")
        self.site.fake.requests.clear()
        data = self.export()
        (f,) = data["files"]
        self.assertEqual((f["name"], f["jira_key"], f["proposed"]), ("TRASH-1.epic.yaml", "TRASH-1", "@@Epic-01@@"))
        block = yaml.safe_load(f["text"])
        self.assertEqual((block["key"], block["proposed_key"], block["jira_id"]), ("TRASH-1", "@@Epic-01@@", str(self.site.issues["TRASH-1"]["id"])))
        self.assertEqual(f["unresolved"], ["@@Epic-02@@", "@@Epic-03@@"])
        self.assertEqual(data["not_created"], ["@@Epic-02@@", "@@Epic-03@@"])
        self.assertEqual(self.site.fake.requests, [])  # nothing but our own database

    def test_known_keys_are_swapped_in_every_text_field(self):
        for n in (1, 2, 3):
            self.post("/api/epics/create", epic=f"epic:{n}")
        data = self.export()
        by = {f["jira_key"]: yaml.safe_load(f["text"]) for f in data["files"]}
        self.assertEqual(by["TRASH-1"]["description"], "Needs TRASH-2 first, then TRASH-3.")
        self.assertEqual(by["TRASH-3"]["description"], "Final epic; refers back to TRASH-1 and TRASH-2.")
        self.assertEqual(data["not_created"], [])
        self.assertTrue(all(f["unresolved"] == [] for f in data["files"]))

    def test_the_combined_file_lists_them_in_file_order(self):
        for n in (3, 1):
            self.post("/api/epics/create", epic=f"epic:{n}")
        combined = self.export()["combined"]
        self.assertEqual(combined["name"], "epics.resolved.yaml")
        self.assertEqual([e["proposed_key"] for e in yaml.safe_load(combined["text"])["epics"]], ["@@Epic-01@@", "@@Epic-03@@"])

    def test_every_exported_file_reads_back_as_the_same_epic(self):
        for n in (1, 2, 3):
            self.post("/api/epics/create", epic=f"epic:{n}")
        data = self.export()
        original = {e.canonical: e for e in parse_epics(THREE).epics}
        for f in data["files"]:
            (back,) = parse_epics(f["text"]).epics
            self.assertEqual((back.jira_key, back.proposed), (f["jira_key"], f["proposed"]))
            self.assertEqual(back.canonical, original[back.canonical].canonical)
            self.assertEqual(back.summary, original[back.canonical].summary)
        self.assertEqual(len(parse_epics(data["combined"]["text"]).epics), 3)

    def test_the_exported_text_is_what_jira_holds_for_a_clean_epic(self):
        for n in (1, 2, 3):
            self.post("/api/epics/create", epic=f"epic:{n}")
        by = {f["jira_key"]: yaml.safe_load(f["text"]) for f in self.export()["files"]}
        for key, block in by.items():
            self.assertEqual(block["description"], self.text(key))

    def test_writing_puts_the_files_under_output_and_not_otherwise(self):
        self.post("/api/epics/create", epic="epic:1")
        self.export()
        self.assertFalse((self.dir / "output").exists())
        data = self.export(write=True)
        self.assertEqual(sorted(data["written"]), ["output/epics.resolved.yaml", "output/epics/TRASH-1.epic.yaml"])
        self.assertTrue((self.dir / "output" / "epics" / "TRASH-1.epic.yaml").is_file())
        for not_true in ("true", 1, None):
            self.assertEqual(self.export(write=not_true)["written"], [])

    def test_a_missing_file_is_a_clear_400(self):
        r = self.client.post("/api/epics/export", json={"project": "TRASH"})
        self.assertEqual(r.status_code, 400)

    def test_output_is_ignored_by_git(self):
        ignore = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("output/", ignore)


class Naming(unittest.TestCase):
    def test_an_unusable_key_never_becomes_a_file_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "w.db")
            file = parse_epics(epics_text(epic_dict(1)))
            store.register_issue("epic:1", "@@Epic-01@@", "Epic", "TRASH", "../evil", "1")
            with self.assertRaises(ValueError):
                export.build(file, store)


if __name__ == "__main__":
    unittest.main()
