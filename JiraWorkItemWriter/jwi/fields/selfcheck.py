"""The self-check: is this installation ready, and can each account do its job?

Replaces the Checker's .bat files, which were only a series of tests:
    install.bat  ->  installation()     Python, packages, config and credential files (offline)
    Test_1.bat   ->  admin_result()     the admin account can read Jira and is (or is not) an administrator now
    Test_2.bat   ->  the Setup page     writing is deliberate, so it is never part of a check
    Test_3.bat   ->  writer_result()     the writer account can create issues with every configured field

Every check returns {"id", "title", "status", "message"} with status one of ok, warn, fail or skipped.
Messages name files and variables but never contain a credential value.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

from jwi.core.settings import SettingsError, Settings, read_config, read_credentials
from jwi.fields.field_discovery import NEXT_GEN, STYLE_WORDS
from jwi.core.store import Store, StoreError

OK, WARN, FAIL, SKIPPED = "ok", "warn", "fail", "skipped"
MIN_PYTHON = (3, 9)
# (import name, distribution name)
PACKAGES = (("flask", "Flask"), ("yaml", "PyYAML"), ("requests", "requests"),
            ("dotenv", "python-dotenv"), ("markdown", "Markdown"))
PLACEHOLDER_PROJECT = "YOURPROJECTKEY"


def check(check_id: str, title: str, status: str, message: str) -> dict:
    return {"id": check_id, "title": title, "status": status, "message": message}


def overall(checks: list[dict]) -> str:
    """fail if any check failed, else warn if any warned, else ok."""
    statuses = {c["status"] for c in checks}
    return FAIL if FAIL in statuses else WARN if WARN in statuses else OK


# --------------------------------------------------------------------------- installation (offline)
def _python() -> dict:
    v = sys.version_info
    version = f"{v.major}.{v.minor}.{v.micro}"
    if (v.major, v.minor) >= MIN_PYTHON:
        return check("python", "Python", OK, f"Python {version}.")
    return check("python", "Python", FAIL, f"Python {version} is too old; {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is needed.")


def _packages() -> dict:
    found, missing = [], []
    for module, dist in PACKAGES:
        if importlib.util.find_spec(module) is None:
            missing.append(dist)
            continue
        try:
            found.append(f"{dist} {importlib.metadata.version(dist)}")
        except importlib.metadata.PackageNotFoundError:
            found.append(dist)
    if missing:
        return check("packages", "Required packages", FAIL, f"Not installed: {', '.join(missing)}. Run install.bat.")
    return check("packages", "Required packages", OK, ", ".join(found) + ".")


def _config(settings: Settings) -> dict:
    try:
        cfg = read_config(settings.base_dir / "config.json")
    except SettingsError as exc:
        return check("config", "config.json", FAIL, str(exc))
    projects = list(cfg.get("projects", {}))
    if not projects:
        return check("config", "config.json", WARN, "Valid, but it lists no projects.")
    if PLACEHOLDER_PROJECT in projects:
        return check("config", "config.json", FAIL, f"Still has the example project key {PLACEHOLDER_PROJECT}. Replace it with your Jira project key.")
    return check("config", "config.json", OK, f"{len(cfg.get('fields', {}))} fields declared; project(s): {', '.join(projects)}.")


def _writer_file(settings: Settings) -> dict:
    try:
        creds = read_credentials(settings.base_dir / ".env.writer", "writer")
    except SettingsError as exc:
        return check("writer-file", ".env.writer", FAIL, str(exc))
    if creds.warnings:
        return check("writer-file", ".env.writer", WARN, "Complete. " + " ".join(creds.warnings))
    return check("writer-file", ".env.writer", OK, "Complete: email, API token and cloud ID are set.")


def _admin_file(settings: Settings) -> dict:
    path = settings.base_dir / ".env.admin"
    if not path.is_file():
        return check("admin-file", ".env.admin", OK, "Not present. That is fine: it is only needed if you want the Setup page to create fields.")
    try:
        creds = read_credentials(path, "admin")
    except SettingsError as exc:
        return check("admin-file", ".env.admin", FAIL, str(exc))
    note = " " + " ".join(creds.warnings) if creds.warnings else ""
    return check("admin-file", ".env.admin", WARN if creds.warnings else OK,
                 "Complete. The account only needs to be in the Jira administrators group while Setup runs." + note)


def _field_map(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not isinstance(data.get("fields"), dict):
            raise ValueError("no 'fields' mapping")
    except FileNotFoundError:
        return check("field-map", "field_map.json", FAIL, "Missing. Restore it from the repository (git checkout field_map.json).")
    except ValueError as exc:
        return check("field-map", "field_map.json", FAIL, f"Not usable: {exc}.")
    return check("field-map", "field_map.json", OK, f"{len(data['fields'])} YAML keys mapped.")


def _guide(path: Path) -> dict:
    if path.is_file():
        return check("guide", "Setup guide", OK, "docs/support/SETUP-service-accounts.md is present.")
    return check("guide", "Setup guide", WARN, "docs/support/SETUP-service-accounts.md is missing, so the Setup guide page cannot be shown.")


def _database(settings: Settings) -> dict:
    """The work item database opens (it is created on first use) and is the schema this version understands."""
    path = settings.database_path
    try:
        store = Store(path)
        counts = store.counts()
        version = store.schema_version
    except StoreError as exc:
        return check("database", path.name, FAIL, str(exc))
    except (sqlite3.Error, OSError) as exc:
        return check("database", path.name, FAIL, f"Could not open it: {exc}. If the file is damaged, move it aside and the app will start a fresh one.")
    waiting = counts["pending_ref"] + counts["pending_link"]
    return check("database", path.name, OK,
                 f"Schema {version}. {counts['issue_map']} issue(s) registered, {counts['snapshot']} snapshot(s) kept, "
                 f"{waiting} reference(s) and link(s) recorded.")


def installation(settings: Settings, field_map_path: Path, guide_path: Path) -> list[dict]:
    """The offline checks: nothing here calls Jira."""
    return [_python(), _packages(), _config(settings), _writer_file(settings), _admin_file(settings),
            _field_map(field_map_path), _database(settings), _guide(guide_path)]


# --------------------------------------------------------------------------- Jira checks (given what Jira said)
def failure(check_id: str, title: str, message: str) -> list[dict]:
    return [check(check_id, title, FAIL, message)]


def writer_result(identity: str, result: dict) -> list[dict]:
    """The writer account: can it create issues with every configured field?"""
    out = [check("writer-signin", "Writer signs in", OK, f"Authenticated as: {identity}")]
    if result["ok"]:
        out.append(check("writer-fields", "Writer can create issues", OK,
                         "Every configured field is ready: the writer can create issues with all of them."))
    else:
        out.append(check("writer-fields", "Writer can create issues", FAIL, "; ".join(result["problems"])))
    for pkey, res in (result.get("results") or {}).items():
        out.append(_style_line(pkey, res))
    for warning in result.get("warnings", []):
        out.append(check("writer-note", "Note", WARN, warning))
    return out


def _style_line(pkey: str, res: dict) -> dict:
    """One line per configured project: its style, and where that was learned."""
    style = res.get("style")
    if style is None:
        return check(f"project-style-{pkey}", f"Project {pkey}", WARN, "Jira did not say whether this project is company-managed or team-managed.")
    words = STYLE_WORDS[style]
    where = f"read from {res['style_source']}" if res.get("style_source") else ""
    extra = " Setup never changes it; fields are added in its layout editor (see the team-managed guide)." if style == NEXT_GEN else ""
    return check(f"project-style-{pkey}", f"Project {pkey}", OK, f"{words} ({style}), {where}.{extra}")


def refused(role: str, exc) -> list[dict]:
    """Jira refused the sign-in or the first read (401 or 403).

    For the writer that is a failure. The admin account is meant to be switched off between setups,
    so for it a refusal is only a warning that says how to switch it on.
    """
    reason = f"Jira refused the request ({exc.status})."
    if role == "admin":
        return [check("admin-signin", "Admin signs in", WARN,
                      f"{reason} If the account is switched off, or not in the Jira administrators group, that is expected "
                      "between setups. Switch it on only while the Setup page runs.")]
    return [check("writer-signin", "Writer signs in", FAIL,
                  f"{reason} The account may be disabled, or its token revoked, expired or missing a scope. "
                  "See the Setup guide, step 4 and Troubleshooting.")]


def skipped_admin() -> list[dict]:
    return [check("admin-signin", "Admin account", SKIPPED, "No .env.admin: the Setup page is not available. Optional.")]


def admin_result(identity: str, plan: dict) -> list[dict]:
    """The admin account: can it read Jira, is it an administrator right now, and what could Setup add?"""
    out = [check("admin-signin", "Admin signs in", OK, f"Authenticated as: {identity}")]
    if plan["is_admin"] is False:
        out.append(check("admin-group", "Administrator right now", WARN,
                         "Not in the Jira administrators group at the moment. That is correct day to day; "
                         "add the account only while Setup runs."))
    elif plan["is_admin"] is None:
        out.append(check("admin-group", "Administrator right now", WARN, "Jira would not say whether the account is an administrator."))
    else:
        out.append(check("admin-group", "Administrator right now", OK,
                         "In the Jira administrators group. Remove it again when Setup is finished."))
    if plan["denied"] and plan["is_admin"] is not False:
        out.append(check("admin-refused", "Calls Jira refused", WARN, "; ".join(d["call"] for d in plan["denied"])))
    if plan["manual"]:
        out.append(check("admin-manual", "Needs a person", WARN, "; ".join(plan["manual"])))
    if plan["actions"]:
        n = len(plan["actions"])
        out.append(check("admin-todo", "Setup", WARN, f"{n} item{'s' if n != 1 else ''} could be added: open the Setup page."))
    elif plan["is_admin"] is not False:
        out.append(check("admin-todo", "Setup", OK, "Nothing to add: everything config.json declares is in place."))
    return out
