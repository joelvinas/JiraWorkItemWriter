"""Every local file the app creates or reads (credentials, config, caches, the database and its backups, exports) is
covered by .gitignore, and nothing that belongs in the repository is. Git is not run: a small matcher reads the file.
"""

import fnmatch
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.core import settings  # noqa: E402

RULES = [line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#")]


def ignored(path: str) -> bool:
    """Would git ignore this relative path (forward slashes)? Handles the forms .gitignore uses here: names, globs,
    a trailing / for folders, a path with a / in it, and ! to put a file back. The last matching rule wins."""
    parts = path.split("/")
    result = False
    for rule in RULES:
        negate = rule.startswith("!")
        pattern = rule[1:] if negate else rule
        folder_only = pattern.endswith("/")
        pattern = pattern.strip("/")
        if "/" in pattern:
            hit = fnmatch.fnmatchcase(path, pattern) or any(fnmatch.fnmatchcase("/".join(parts[:n]), pattern) for n in range(1, len(parts)))
        else:
            candidates = parts[:-1] if folder_only else parts  # a name matches a file or any folder on the way to it
            hit = any(fnmatch.fnmatchcase(part, pattern) for part in candidates)
        if hit:
            result = not negate
    return result


# Files the app makes or reads on this computer, or that a person makes while using it: never committed.
LOCAL = [
    ".env", ".env.writer", ".env.admin", ".env.local",
    settings.WRITER_FILE, settings.ADMIN_FILE, settings.CONFIG_FILE, settings.FIELD_IDS_FILE, settings.DATABASE_FILE,
    "field_ids.json", "field_ids.report.json", "field_ids.json.tmp",
    "workitems.db", "workitems.db-journal", "workitems.db-wal", "workitems.db-shm",
    "workitems.db.2026-10-05", "workitems-backup.db", "workitems.db.bak", "backups/workitems.db",
    "output/epics.resolved.yaml", "output/epics/TRASH-12.epic.yaml",
    "jira_trace.jsonl", "jira_trace_2026-10-05.jsonl",
    "__pycache__/app.cpython-314.pyc", "tests/__pycache__/x.pyc", ".venv/Scripts/python.exe", ".vs/slnx.sqlite",
]
# Files that belong in the repository: if one of these were ignored, it would silently be missing from a clone.
TRACKED = [
    ".env.example", "config.example.json", "field_map.json", "requirements.txt", "start.bat", "install.bat", ".gitignore",
    "app.py", "jwi/flows/story_flow.py", "static/api.js", "static/app.css", "templates/index.html",
    "docs/implementation-plan.md", "docs/support/SETUP-service-accounts.md", "docs/adr/0001-integrate-jirafieldchecker.md",
    "samples/epics.yaml", "tests/fixtures/field_ids.trash.json", "tests/test_app_protection.py",
]
# A file with a name like these must never be left outside .gitignore.
SECRET_LOOKING = re.compile(r"(^\.env(\..+)?$)|(\.db(-.+|\..+)?$)|(\.sqlite)|(^jira_trace)|(\.bak$)|(^field_ids(\.report)?\.json(\.tmp)?$)|(\.log$)")


class TheMatcher(unittest.TestCase):
    def test_it_agrees_with_git_on_the_rules_we_use(self):
        self.assertTrue(ignored(".env.writer"))
        self.assertFalse(ignored(".env.example"))  # put back by "!.env.example"
        self.assertTrue(ignored("output/a/b.yaml"))
        self.assertFalse(ignored("outputs/a.yaml"))
        self.assertTrue(ignored("tests/__pycache__/x.pyc"))
        self.assertFalse(ignored("tests/fixtures/field_ids.trash.json"))  # only the exact name field_ids.json is local


class LocalFilesAreIgnored(unittest.TestCase):
    def test_every_local_file_is_ignored(self):
        for path in LOCAL:
            self.assertTrue(ignored(path), f"{path} is not covered by .gitignore")

    def test_the_names_the_app_uses_come_from_settings(self):
        self.assertEqual(settings.DATABASE_FILE, "workitems.db")  # the guide and the backups refer to this name
        self.assertEqual(settings.FIELD_IDS_FILE, "field_ids.json")

    def test_files_that_belong_in_the_repository_are_not_ignored(self):
        for path in TRACKED:
            self.assertFalse(ignored(path), f"{path} is ignored, so it would be missing from a clone")
            self.assertTrue((ROOT / path).exists(), f"{path} does not exist")

    def test_no_secret_looking_file_in_the_working_folder_is_left_outside_gitignore(self):
        offenders = []
        for path in ROOT.rglob("*"):
            if not path.is_file():
                continue
            relative = path.relative_to(ROOT).as_posix()
            if relative.startswith((".git/", ".venv/")) or "__pycache__" in relative:
                continue
            if SECRET_LOOKING.search(path.name) and path.name != ".env.example" and not ignored(relative):
                offenders.append(relative)
        self.assertEqual(offenders, [])

    def test_the_gitignore_has_no_rule_that_would_hide_source_code_or_docs(self):
        for rule in RULES:
            self.assertNotIn(rule, ("*", "*.py", "*.md", "*.json", "*.js", "*.html", "docs/", "tests/", "static/", "templates/", "samples/"), rule)


if __name__ == "__main__":
    unittest.main()
