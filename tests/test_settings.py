"""Settings and credential handling. No network, no samples needed."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.core.settings import (  # noqa: E402
    GATEWAY,
    SettingsError,
    Settings,
    read_config,
    read_credentials,
)

WRITER_TOKEN = "writer-secret-token"
ADMIN_TOKEN = "admin-secret-token"


def env_text(email, token, cloud="11111111-2222-3333-4444-555555555555", extra=""):
    return f"JIRA_EMAIL={email}\nJIRA_API_TOKEN={token}\nJIRA_CLOUD_ID={cloud}\n{extra}"


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name, text, encoding="utf-8"):
        (self.dir / name).write_text(text, encoding=encoding)
        return self.dir / name


class Credentials(TempDirCase):
    def test_reads_a_complete_file(self):
        creds = read_credentials(self.write(".env.writer", env_text("bot@serviceaccount.atlassian.com", WRITER_TOKEN)), "writer")
        self.assertEqual(creds.auth, ("bot@serviceaccount.atlassian.com", WRITER_TOKEN))
        self.assertEqual(creds.api_base(), f"{GATEWAY}/11111111-2222-3333-4444-555555555555/rest/api/3")  # v3 is the default
        self.assertEqual(creds.api_base(version=2).rsplit("/", 1)[-1], "2")

    def test_values_are_stripped(self):
        creds = read_credentials(self.write(".env.writer", "JIRA_EMAIL= a@b.c \nJIRA_API_TOKEN= tok \nJIRA_CLOUD_ID= cid \n"), "writer")
        self.assertEqual((creds.email, creds.token, creds.cloud_id), ("a@b.c", "tok", "cid"))

    def test_file_with_a_bom_still_reads_the_first_variable(self):
        path = self.write(".env.writer", env_text("a@b.c", WRITER_TOKEN), encoding="utf-8-sig")
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(read_credentials(path, "writer").email, "a@b.c")

    def test_missing_file_names_the_file(self):
        with self.assertRaises(SettingsError) as cm:
            read_credentials(self.dir / ".env.writer", "writer")
        self.assertIn(".env.writer", str(cm.exception))

    def test_missing_variables_are_named_without_leaking_values(self):
        path = self.write(".env.writer", f"JIRA_EMAIL=a@b.c\nJIRA_API_TOKEN={WRITER_TOKEN}\n")
        with self.assertRaises(SettingsError) as cm:
            read_credentials(path, "writer")
        message = str(cm.exception)
        self.assertIn("JIRA_CLOUD_ID", message)
        self.assertNotIn(WRITER_TOKEN, message)
        self.assertNotIn("a@b.c", message)

    def test_empty_value_counts_as_missing(self):
        path = self.write(".env.writer", "JIRA_EMAIL=\nJIRA_API_TOKEN=x\nJIRA_CLOUD_ID=y\n")
        with self.assertRaises(SettingsError) as cm:
            read_credentials(path, "writer")
        self.assertIn("JIRA_EMAIL", str(cm.exception))

    def test_oauth_variables_produce_a_warning_not_an_error(self):
        path = self.write(".env.writer", env_text("a@b.c", "tok", extra="JIRA_CLIENT_ID=abc\n"))
        creds = read_credentials(path, "writer")
        self.assertEqual(len(creds.warnings), 1)
        self.assertIn("JIRA_CLIENT_ID", creds.warnings[0])

    def test_repr_hides_every_credential(self):
        creds = read_credentials(self.write(".env.writer", env_text("bot@x.y", WRITER_TOKEN)), "writer")
        text = repr(creds)
        for secret in ("bot@x.y", WRITER_TOKEN, "11111111-2222"):
            self.assertNotIn(secret, text)


class WriterAndAdminStaySeparate(TempDirCase):
    def test_two_files_never_mix_or_touch_the_environment(self):
        before = dict(os.environ)
        self.write(".env.writer", env_text("writer@x.y", WRITER_TOKEN, cloud="writer-cloud"))
        self.write(".env.admin", env_text("admin@x.y", ADMIN_TOKEN, cloud="admin-cloud"))
        settings = Settings(self.dir)
        writer, admin = settings.writer(), settings.admin()
        self.assertEqual((writer.email, writer.token, writer.cloud_id), ("writer@x.y", WRITER_TOKEN, "writer-cloud"))
        self.assertEqual((admin.email, admin.token, admin.cloud_id), ("admin@x.y", ADMIN_TOKEN, "admin-cloud"))
        # Reading again in the opposite order gives the same answers.
        self.assertEqual(settings.admin().token, ADMIN_TOKEN)
        self.assertEqual(settings.writer().token, WRITER_TOKEN)
        self.assertEqual(dict(os.environ), before)  # nothing leaked into the process environment

    def test_admin_is_optional(self):
        self.write(".env.writer", env_text("w@x.y", WRITER_TOKEN))
        self.assertIsNone(Settings(self.dir).admin())

    def test_an_incomplete_admin_file_is_an_error_not_silently_ignored(self):
        self.write(".env.admin", "JIRA_EMAIL=a@b.c\n")
        with self.assertRaises(SettingsError):
            Settings(self.dir).admin()


class Config(TempDirCase):
    def base(self, **over):
        cfg = {
            "fields": {
                "Phase": {"type": "com.atlassian.jira.plugin.system.customfieldtypes:textfield", "description": "d", "yaml_key": "phase"},
                "Notes": {"type": "com.atlassian.jira.plugin.system.customfieldtypes:textarea", "description": "d", "yaml_key": "notes"},
            },
            "projects": {"TRASH": {"issue_types": {"Epic": ["Phase", "Notes"]}}},
        }
        cfg.update(over)
        return cfg

    def load(self, cfg):
        return read_config(self.write("config.json", json.dumps(cfg)))

    def test_valid_config_loads(self):
        self.assertIn("Phase", self.load(self.base())["fields"])

    def test_the_shipped_example_is_valid(self):
        cfg = read_config(ROOT / "config.example.json")
        self.assertIn("Epic", next(iter(cfg["projects"].values()))["issue_types"])

    def test_config_with_a_bom_loads(self):
        path = self.write("config.json", json.dumps(self.base()), encoding="utf-8-sig")
        self.assertIn("fields", read_config(path))

    def test_missing_file_points_at_the_example(self):
        with self.assertRaises(SettingsError) as cm:
            read_config(self.dir / "config.json")
        self.assertIn("config.example.json", str(cm.exception))

    def test_invalid_json_reports_the_position(self):
        path = self.write("config.json", '{"fields": ')
        with self.assertRaises(SettingsError) as cm:
            read_config(path)
        self.assertIn("line 1", str(cm.exception))

    def test_every_problem_is_reported_together(self):
        cfg = self.base()
        cfg["fields"]["Phase"].pop("type")
        cfg["fields"]["Notes"]["yaml_key"] = "phase"  # duplicate of Phase
        cfg["projects"]["TRASH"]["issue_types"]["Story"] = ["Nope"]
        with self.assertRaises(SettingsError) as cm:
            self.load(cfg)
        message = str(cm.exception)
        self.assertIn("missing 'type'", message)
        self.assertIn("already used by", message)
        self.assertIn("'Nope' is not defined", message)

    def test_unknown_type_needs_a_searcher(self):
        cfg = self.base()
        cfg["fields"]["Phase"]["type"] = "some.other:type"
        with self.assertRaises(SettingsError):
            self.load(cfg)
        cfg["fields"]["Phase"]["searcher"] = "some.other:searcher"
        self.load(cfg)

    def test_every_known_format_is_accepted_on_textarea_fields(self):
        for fmt in ("text", "gherkin", "markdown", "markdown-rendered"):
            cfg = self.base()
            cfg["fields"]["Notes"]["format"] = fmt
            self.assertEqual(self.load(cfg)["fields"]["Notes"]["format"], fmt)

    def test_format_is_optional(self):
        self.assertNotIn("format", self.load(self.base())["fields"]["Notes"])

    def test_unknown_format_is_refused_and_names_the_choices(self):
        cfg = self.base()
        cfg["fields"]["Notes"]["format"] = "html"
        with self.assertRaises(SettingsError) as cm:
            self.load(cfg)
        self.assertIn("unknown format 'html'", str(cm.exception))
        self.assertIn("markdown-rendered", str(cm.exception))

    def test_format_is_refused_on_single_line_fields(self):
        cfg = self.base()
        cfg["fields"]["Phase"]["format"] = "text"
        with self.assertRaises(SettingsError) as cm:
            self.load(cfg)
        self.assertIn("only applies to multi-line", str(cm.exception))

    def test_the_shipped_example_declares_the_agreed_formats(self):
        fields = read_config(ROOT / "config.example.json")["fields"]
        self.assertEqual(
            {n: f.get("format") for n, f in fields.items() if "format" in f},
            {
                "Acceptance Criteria": "gherkin",
                "Implementation Prompt": "markdown",
                "Technical & Architectural Guardrails": "markdown",
                "Unit & Integration Test Specifications": "markdown-rendered",
                "Relative Complexity Note": "text",
            },
        )

    def test_the_real_config_is_valid_if_present(self):
        if (ROOT / "config.json").is_file():
            read_config(ROOT / "config.json")

    def test_site_must_be_https(self):
        with self.assertRaises(SettingsError):
            self.load(self.base(site="http://x.atlassian.net"))
        self.load(self.base(site="https://x.atlassian.net"))


class SiteAndStatus(TempDirCase):
    def test_site_is_empty_when_config_is_missing_or_has_none(self):
        self.assertEqual(Settings(self.dir).site(), "")
        self.write("config.json", json.dumps({"fields": {}, "projects": {}}))
        self.assertEqual(Settings(self.dir).site(), "")

    def test_site_drops_a_trailing_slash(self):
        self.write("config.json", json.dumps({"site": "https://x.atlassian.net/"}))
        self.assertEqual(Settings(self.dir).site(), "https://x.atlassian.net")

    def test_status_reports_readiness_without_secrets(self):
        self.write(".env.writer", env_text("w@x.y", WRITER_TOKEN))
        status = Settings(self.dir).status()
        self.assertTrue(status["writer_ready"])
        self.assertFalse(status["admin_present"])
        self.assertIn("config.json", status["config_error"])
        self.assertNotIn(WRITER_TOKEN, json.dumps(status))

    def test_status_when_nothing_is_set_up(self):
        status = Settings(self.dir).status()
        self.assertFalse(status["writer_ready"])
        self.assertIn(".env.writer", status["writer_error"])


class EditsTakeEffectWithoutARestart(TempDirCase):
    """The README says a change to .env.writer, .env.admin or config.json needs no restart. Settings reads the files
    (dotenv_values and json) on every call and keeps nothing, and neither this test nor the code reloads anything."""

    def test_a_new_writer_token_is_read_by_the_same_settings_object(self):
        self.write(".env.writer", env_text("w@x.y", "first-token"))
        settings = Settings(self.dir)
        self.assertEqual(settings.writer().token, "first-token")
        self.write(".env.writer", env_text("w@x.y", "second-token"))
        self.assertEqual(settings.writer().token, "second-token")

    def test_a_new_admin_token_is_read_by_the_same_settings_object(self):
        self.write(".env.writer", env_text("w@x.y", WRITER_TOKEN))
        self.write(".env.admin", env_text("a@x.y", "first-admin"))
        settings = Settings(self.dir)
        self.assertEqual(settings.admin().token, "first-admin")
        self.write(".env.admin", env_text("a@x.y", "second-admin"))
        self.assertEqual(settings.admin().token, "second-admin")

    def test_a_changed_config_is_read_by_the_same_settings_object(self):
        case = Config()
        settings = Settings(self.dir)
        self.write("config.json", json.dumps(case.base()))
        self.assertEqual(list(settings.config()["projects"]), ["TRASH"])
        changed = case.base(projects={"OTHER": {"issue_types": {"Epic": ["Phase", "Notes"]}}})
        changed["fields"]["Phase"]["description"] = "changed"
        self.write("config.json", json.dumps(changed))
        self.assertEqual(list(settings.config()["projects"]), ["OTHER"])
        self.assertEqual(settings.config()["fields"]["Phase"]["description"], "changed")

    def test_the_environment_is_not_involved(self):
        self.write(".env.writer", env_text("w@x.y", "env-check-token"))
        before = dict(os.environ)
        Settings(self.dir).writer()
        self.assertEqual(dict(os.environ), before)  # nothing was loaded into the process, so nothing can go stale

    def test_the_port_is_read_on_every_call_too(self):
        """Why the README says to restart after editing PORT: the server binds once, but this value moves."""
        self.write(".env.writer", env_text("w@x.y", WRITER_TOKEN, extra="PORT=5001\n"))
        settings = Settings(self.dir)
        self.assertEqual(settings.port(), 5001)
        self.write(".env.writer", env_text("w@x.y", WRITER_TOKEN, extra="PORT=5002\n"))
        self.assertEqual(settings.port(), 5002)


if __name__ == "__main__":
    unittest.main()
