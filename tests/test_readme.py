"""README.md is the first thing a reviewer and a new user read, so it must not drift: every link resolves, every file and
page it names exists, it holds no volatile fact and no real address or secret, and it does not copy the setup guide.
"""

import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "support" / "SETUP-service-accounts.md").read_text(encoding="utf-8")
PLAN = (ROOT / "docs" / "implementation-plan.md").read_text(encoding="utf-8")
NAV = (ROOT / "templates" / "_nav.html").read_text(encoding="utf-8")
APP = (ROOT / "app.py").read_text(encoding="utf-8")
REQUIREMENTS = (ROOT / "requirements.txt").read_text(encoding="utf-8")

# Files the app creates on one person's computer: not in the repository, so they may be named without existing there.
LOCAL_ONLY = {".env.writer", ".env.admin", "config.json", "workitems.db", "epics.yaml", "field_ids.json"}
FILE_EXTENSIONS = (".py", ".bat", ".json", ".md", ".yaml", ".db", ".html", ".js", ".css", ".txt", ".jsonl")


def slug(heading: str) -> str:
    """GitHub-style anchor (assumed): lower case, backticks and punctuation dropped (hyphens and underscores kept),
    each space becomes a hyphen. Duplicate headings (GitHub adds -1, -2) are not handled: the guide has none."""
    text = heading.replace("`", "").strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(path: Path) -> set:
    return {slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*$", path.read_text(encoding="utf-8"), re.M)}


def section(text: str, heading_start: str) -> str:
    start = text.index(heading_start)
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else len(text)]


class TheLinksResolve(unittest.TestCase):
    LINKS = re.findall(r"\]\(([^)\s]+)\)", README)

    def test_the_readme_has_links(self):
        self.assertGreaterEqual(len(self.LINKS), 8)

    def test_every_relative_link_names_an_existing_file_and_a_real_anchor(self):
        for link in self.LINKS:
            if re.match(r"[a-z]+://", link):
                continue
            target, _, anchor = link.partition("#")
            path = ROOT / target
            self.assertTrue(path.exists(), f"{link}: {target} does not exist")
            if anchor:
                self.assertTrue(path.suffix == ".md", f"{link}: anchors only make sense in Markdown")
                self.assertIn(anchor, anchors(path), f"{link}: no such heading in {target}")

    def test_links_to_the_adr_carry_no_anchor(self):
        adr = [link for link in self.LINKS if "adr/" in link]
        self.assertTrue(adr)
        for link in adr:
            self.assertNotIn("#", link, "the ADR's decisions are paragraphs, not headings")

    def test_the_readme_names_the_adr_decisions_in_words(self):
        self.assertIn("decisions 17 and 18", README)


class NamesThatAreMentionedExist(unittest.TestCase):
    def test_every_file_or_folder_in_backticks_exists_or_is_a_known_local_file(self):
        tokens = re.findall(r"`([^`\n]+)`", README)
        checked = 0
        for token in tokens:
            filelike = token.endswith(FILE_EXTENSIONS) or token.endswith("/") or token.startswith(".env")
            if not filelike or token.startswith("/") or " " in token or token in FILE_EXTENSIONS:
                continue
            checked += 1
            self.assertTrue((ROOT / token).exists() or token in LOCAL_ONLY, f"{token} is not in the repository")
        self.assertGreaterEqual(checked, 15)

    def test_the_pages_table_names_pages_that_exist(self):
        labels = set(re.findall(r'\("\w+", "[^"]*", "([^"]+)"\)', NAV)) | {"Team-managed guide"}
        rows = [r for r in section(README, "## The pages").splitlines() if r.startswith("|")][2:]
        self.assertGreaterEqual(len(rows), 6)
        named = set()
        for row in rows:
            cells = [c.strip() for c in row.strip("|").split("|")]
            name = cells[0].strip("*")
            named.add(name)
            self.assertIn(name, labels, f"{name} is not a page name in the navigation")
            address = cells[1].strip("`")
            self.assertRegex(APP, r'@app\.get\("' + re.escape(address) + r'"\)', f"{address} is not a page route")
        self.assertTrue(set(re.findall(r'\("\w+", "[^"]*", "([^"]+)"\)', NAV)) <= named, "a page in the navigation is missing")

    def test_the_python_version_is_the_one_requirements_records(self):
        self.assertIn("Python 3.14", README)
        self.assertIn("Python 3.14", REQUIREMENTS.splitlines()[0])


def fail_without_showing(pattern: str, text: str, what: str, flags: int = 0):
    """Fail if `pattern` matches, naming only what was found and on which line, never the matched text: a failure
    message must not be able to print a secret."""
    found = re.search(pattern, text, flags)
    if found:
        line = text.count("\n", 0, found.start()) + 1
        raise AssertionError(f"{what} (README line {line})")


def local_secrets(base: Path) -> list:
    """(label, value) for every value in the local credential and config files. The label names the file and the
    variable, never the value."""
    found = []
    for name in (".env.writer", ".env.admin", ".env"):
        path = base / name
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                variable, value = line.split("=", 1)
                value = value.strip().strip("\"'")
                if len(value) >= 6:
                    found.append((f"{name}: {variable.strip()}", value))
    config = base / "config.json"
    if config.exists():
        data = json.loads(config.read_text(encoding="utf-8-sig"))
        site = str(data.get("site", ""))
        if site:
            found.append(("config.json: site", site.replace("https://", "").split(".")[0]))
        found += [(f"config.json: project key (projects entry {i + 1})", key) for i, key in enumerate(data.get("projects", {}))]
    return found


def check_no_local_secrets(text: str, base: Path):
    """Fail, naming the file and the variable only, if a local secret or project key appears in `text`."""
    for label, value in local_secrets(base):
        if value in text:
            raise AssertionError(f"the README contains the value of {label}")
    for key in ("TRASH", "DROP"):
        fail_without_showing(r"\b" + re.escape(key) + r"\b", text, "the README names a sandbox project key")


class NoVolatileFacts(unittest.TestCase):
    TEXT = README.replace("127.0.0.1", "")

    def test_no_counts_versions_dates_or_audit_results(self):
        fail_without_showing(r"(?i)\b(\d[\d,]*|one|two|three|four|five|six|seven|eight|nine|ten|twenty)\s+(tests|routes|endpoints|packages)\b",
                             self.TEXT, "a count")
        fail_without_showing(r"\d+\.\d+\.\d+", self.TEXT, "a version number")
        fail_without_showing(r"==\s*\d", self.TEXT, "a pinned version")
        fail_without_showing(r"\b20\d\d-\d\d-\d\d\b", self.TEXT, "a date")
        fail_without_showing(r"(?i)pip-audit|audit result|vulnerabilit", self.TEXT, "an audit result")


class NoRealAddressesOrSecrets(unittest.TestCase):
    def test_no_token_email_cloud_id_or_site(self):
        fail_without_showing(r"ATATT[A-Za-z0-9_\-]{10,}", README, "an API token")
        fail_without_showing(r"[\w.+-]+@[\w-]+\.[\w.-]+", README, "an email address")
        fail_without_showing(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", README, "a cloud ID")
        for host in re.findall(r"[\w<>-]+\.atlassian\.net", README):
            self.assertEqual(host, "<your-site>.atlassian.net", "a real Jira site address")

    def test_none_of_the_values_in_the_local_files_appear(self):
        check_no_local_secrets(README, ROOT)

    def test_the_placeholders_are_used(self):
        for placeholder in ("<your-site>", "<writer-email>", "<project-key>"):
            self.assertIn(placeholder, README)


class AFailureNeverPrintsASecret(unittest.TestCase):
    """The check is proved on a planted fake secret in a temporary folder: the failure names the file and the variable,
    and its text does not hold the value."""
    SECRET = "FAKE-secret-value-9f3a"

    def test_the_failure_text_names_the_variable_and_not_the_value(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / ".env.writer").write_text(f"JIRA_EMAIL=someone\nJIRA_API_TOKEN={self.SECRET}\n", encoding="utf-8")
            (base / "config.json").write_text(json.dumps({"site": "https://fakesite-1234.atlassian.net",
                                                          "projects": {"FAKEKEY": {}}}), encoding="utf-8")
            for text in (f"Set the token to {self.SECRET} now.", "Use https://fakesite-1234.atlassian.net here.", "Project FAKEKEY is it."):
                with self.assertRaises(AssertionError) as caught:
                    check_no_local_secrets(text, base)
                message = str(caught.exception)
                for value in (self.SECRET, "fakesite-1234", "FAKEKEY"):
                    self.assertNotIn(value, message)
            with self.assertRaises(AssertionError) as caught:
                check_no_local_secrets(f"token {self.SECRET}", base)
            self.assertIn(".env.writer: JIRA_API_TOKEN", str(caught.exception))

    def test_the_pattern_checks_do_not_print_what_they_matched(self):
        with self.assertRaises(AssertionError) as caught:
            fail_without_showing(r"ATATT[A-Za-z0-9_\-]{10,}", "line one\nATATTsecretsecretsecret", "an API token")
        self.assertNotIn("secretsecret", str(caught.exception))
        self.assertIn("README line 2", str(caught.exception))

    def test_a_clean_text_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            check_no_local_secrets("nothing to see", Path(folder))


class TheReadmeDoesNotCopyTheGuide(unittest.TestCase):
    def test_no_long_line_is_copied_from_the_setup_guide(self):
        readme_lines = {line.strip() for line in README.splitlines()}
        for line in GUIDE.splitlines():
            if len(line.strip()) >= 80:
                self.assertNotIn(line.strip(), readme_lines)

    def test_the_checklist_and_backup_steps_are_not_repeated(self):
        guide_parts = section(GUIDE, "## Before the first real run") + section(GUIDE, "## Back up `workitems.db`")
        # each step's lead phrase, such as "**Start from a clean local state.**"
        bold = {b for b in re.findall(r"^\s*(?:\d+\.|-)\s+\*\*(.+?)\*\*", guide_parts, re.M) if len(b) >= 12}
        self.assertGreaterEqual(len(bold), 8)
        for phrase in bold:
            self.assertNotIn(phrase, README, "the README repeats a step of the guide; link to it instead")

    def test_the_two_topics_are_links_only(self):
        for heading, anchor in (("## Before you use a real site", "#before-the-first-real-run"),
                                ("## Backup and reset", "#back-up-workitemsdb-before-each-real-session")):
            self.assertIn(anchor, section(README, heading))
            self.assertLess(len(section(README, heading)), 700)


class TheStatusAgreesWithThePlan(unittest.TestCase):
    def test_the_readme_says_not_ready_only_while_the_plan_does(self):
        plan_not_ready = "Real-site run status: not ready" in PLAN
        readme_not_ready = "not ready for a real site" in README.lower()
        self.assertEqual(readme_not_ready, plan_not_ready,
                         "the plan's real-site status changed: revisit the README's status and the first-run notes")


class WhatTheReadmePromises(unittest.TestCase):
    def test_the_required_parts_are_there(self):
        for heading in ("## What it does not do", "## Quick start", "### Requirements", "## The pages", "## Troubleshooting",
                        "## Safety", "## State of the project", "## Repository layout", "## Running the tests"):
            self.assertIn(heading, README)
        for needle in ("Task and Bug", "no code that deletes", "separate documents", "cannot stop any other program",
                       "unencrypted", "An earlier copy", "Ctrl+C", "List only the project you mean",
                       "Stop it now", "without a restart", "stop the app and run `start.bat` again"):
            self.assertIn(needle.lower(), README.lower())


if __name__ == "__main__":
    unittest.main()
