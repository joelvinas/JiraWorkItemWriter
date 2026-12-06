"""docs/security-notes.md is for an outside reviewer, so its tags must be checkable: every [code: ...] tag names a file that
exists, and the claims are all tagged one of the three ways."""

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES = (ROOT / "docs" / "security-notes.md").read_text(encoding="utf-8")
BODY = NOTES.split("\n## 1.", 1)[1]  # the first paragraph explains the tags; it is not a claim
FILE_LIKE = re.compile(r"^[\w.*/\-]+$")


def exists(token: str) -> bool:
    if "*" in token:
        return any(ROOT.glob(token))
    return (ROOT / token).exists() or (ROOT / "tests" / token).exists()


class EveryCodeTagNamesFilesThatExist(unittest.TestCase):
    def test_every_code_tag_has_a_file_and_every_file_exists(self):
        tags = re.findall(r"\[code(?::[^\]]*)?\]", BODY)
        self.assertGreaterEqual(len(tags), 25)
        for tag in tags:
            self.assertTrue(tag.startswith("[code: "), f"{tag} names no file")
            files = [t for t in re.findall(r"`([^`]+)`", tag) if FILE_LIKE.match(t) and ("." in t or "/" in t)]
            self.assertTrue(files, f"{tag} names no file")
            for name in files:
                self.assertTrue(exists(name), f"{tag}: {name} does not exist")

    def test_the_tags_are_one_of_the_three_kinds(self):
        for tag in re.findall(r"\[([a-z]+):", BODY):
            self.assertIn(tag, ("code", "live", "assumed"), tag)

    def test_every_assumed_tag_says_why(self):
        for tag in re.findall(r"\[assumed:([^\]]*)\]", BODY):
            self.assertGreater(len(tag.strip()), 10, tag)

    def test_the_final_count_of_assumed_claims_is_what_the_report_says(self):
        self.assertEqual(len(re.findall(r"\[assumed:", BODY)), 5)  # the tag legend in the first paragraph is not a claim

    def test_the_notes_say_what_the_guard_cannot_stop(self):
        for needle in ("It stops:", "It cannot stop:", "DNS rebinding", "any program on the computer"):
            self.assertIn(needle, NOTES)

    def test_the_notes_do_not_present_inability_to_delete_as_a_control(self):
        self.assertNotIn("cannot delete", NOTES.replace("Whether the writer account can delete", ""))
        self.assertIn("unverified", NOTES.lower())
        self.assertIn("possibly delete", NOTES)

    def test_the_notes_record_the_audit_tool_version_and_date(self):
        self.assertRegex(NOTES, r"pip-audit` 2\.\d+\.\d+, run on 2026-10-05 at \d\d:\d\d")

    def test_the_notes_carry_no_placeholder_and_no_secret(self):
        self.assertNotIn("(to be filled in)", NOTES)
        self.assertNotRegex(NOTES, r"ATATT[A-Za-z0-9_\-]{20,}")


if __name__ == "__main__":
    unittest.main()
