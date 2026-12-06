"""Settings: config.json plus the two credential files.

Each .env.* file is read into its own dictionary (dotenv_values), never into
os.environ. The writer and admin credentials therefore cannot overwrite each
other, and neither leaks into the process environment or child processes.

Problems are raised as SettingsError. Messages name the missing variables or
files but never contain a credential value.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from jwi.core.adf import FORMATS

GATEWAY = "https://api.atlassian.com/ex/jira"
REQUIRED = ("JIRA_EMAIL", "JIRA_API_TOKEN", "JIRA_CLOUD_ID")
WRITER_FILE = ".env.writer"
ADMIN_FILE = ".env.admin"
CONFIG_FILE = "config.json"
FIELD_IDS_FILE = "field_ids.json"
DATABASE_FILE = "workitems.db"

CF = "com.atlassian.jira.plugin.system.customfieldtypes"
PROJECT_STYLES = ("classic", "next-gen")  # Jira's own words for company-managed and team-managed
KNOWN_FIELD_TYPES =(f"{CF}:textfield", f"{CF}:textarea")
HELP = "See the setup guide (the Setup guide page, or docs/support/SETUP-service-accounts.md)."


class SettingsError(Exception):
    """A settings file is missing, incomplete or invalid."""


@dataclass(frozen=True)
class Credentials:
    role: str  # "writer" or "admin"
    email: str = field(repr=False)
    token: str = field(repr=False)
    cloud_id: str = field(repr=False)
    warnings: tuple[str, ...] = ()

    @property
    def auth(self) -> tuple[str, str]:
        return (self.email, self.token)

    def api_base(self, gateway: str = GATEWAY, version: int = 3) -> str:
        return f"{gateway.rstrip('/')}/{self.cloud_id}/rest/api/{version}"


def read_credentials(path: str | Path, role: str) -> Credentials:
    """Read one credentials file. Raises SettingsError if it is absent or incomplete."""
    path = Path(path)
    if not path.is_file():
        raise SettingsError(f"Credentials file not found: {path.name}. Create it from .env.example. {HELP}")
    # utf-8-sig tolerates a BOM, which would otherwise hide the first variable name.
    raw = dotenv_values(path, encoding="utf-8-sig")
    values = {k: (v or "").strip() for k, v in raw.items()}
    missing = [name for name in REQUIRED if not values.get(name)]
    if missing:
        raise SettingsError(f"Missing from {path.name}: {', '.join(missing)}. {HELP}")
    warnings = []
    if values.get("JIRA_CLIENT_ID") or values.get("JIRA_CLIENT_SECRET"):
        warnings.append(f"{path.name} sets JIRA_CLIENT_ID/JIRA_CLIENT_SECRET, which this app ignores; it uses the API token.")
    return Credentials(
        role=role,
        email=values["JIRA_EMAIL"],
        token=values["JIRA_API_TOKEN"],
        cloud_id=values["JIRA_CLOUD_ID"],
        warnings=tuple(warnings),
    )


def read_config(path: str | Path) -> dict:
    """Read config.json and check it hangs together. Raises SettingsError listing every problem."""
    path = Path(path)
    if not path.is_file():
        raise SettingsError(f"{path.name} not found. Copy config.example.json to {path.name} and edit it.")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))  # tolerates a Windows BOM
    except json.JSONDecodeError as exc:
        raise SettingsError(f"{path.name} is not valid JSON (line {exc.lineno}, column {exc.colno}): {exc.msg}.") from exc
    if not isinstance(cfg, dict):
        raise SettingsError(f"{path.name} must contain a JSON object.")

    catalog = cfg.get("fields", {})
    problems: list[str] = []
    yaml_keys: dict[str, str] = {}
    for name, spec in catalog.items():
        if not spec.get("type"):
            problems.append(f"field '{name}': missing 'type' (Jira field type key)")
        elif spec["type"] not in KNOWN_FIELD_TYPES and not spec.get("searcher"):
            problems.append(f"field '{name}': unknown type, add a 'searcher' key to create it")
        if not spec.get("description"):
            problems.append(f"field '{name}': missing 'description'")
        fmt = spec.get("format")
        if fmt is not None:
            if not str(spec.get("type", "")).endswith(":textarea"):
                problems.append(f"field '{name}': 'format' only applies to multi-line (textarea) fields")
            elif fmt not in FORMATS:
                problems.append(f"field '{name}': unknown format '{fmt}' (use one of: {', '.join(FORMATS)})")
        yk = spec.get("yaml_key")
        if yk is not None:
            if not isinstance(yk, str) or not yk:
                problems.append(f"field '{name}': 'yaml_key' must be a non-empty string")
            elif yk in yaml_keys:
                problems.append(f"field '{name}': yaml_key '{yk}' already used by '{yaml_keys[yk]}'")
            else:
                yaml_keys[yk] = name
    for pkey, proj in cfg.get("projects", {}).items():
        style = proj.get("style")
        if style is not None and style not in PROJECT_STYLES:
            problems.append(f"{pkey}: 'style' must be \"classic\" (company-managed) or \"next-gen\" (team-managed), as Jira names them")
        for issue_type, names in proj.get("issue_types", {}).items():
            problems += [f"{pkey}/{issue_type}: '{n}' is not defined under 'fields'" for n in names if n not in catalog]
    site = cfg.get("site", "")
    if site and not (isinstance(site, str) and site.startswith("https://")):
        problems.append("'site' must be an https:// address such as https://your-site.atlassian.net")
    if problems:
        raise SettingsError(f"{path.name} problems:\n  - " + "\n  - ".join(problems))
    return cfg


class Settings:
    """Everything the app needs from disk. Files are read on use, so edits take effect without a restart.

    `gateway` is a constructor argument (not an environment variable) so tests can
    point at a local fake Jira, and so credentials cannot be redirected by configuration.
    """

    def __init__(self, base_dir: str | Path, gateway: str = GATEWAY):
        self.base_dir = Path(base_dir)
        self.gateway = gateway

    @property
    def database_path(self) -> Path:
        """The SQLite file holding the key map, pending items and snapshots (git-ignored)."""
        return self.base_dir / DATABASE_FILE

    @property
    def field_ids_path(self) -> Path:
        """Where the rebuilt field-ID cache lives (git-ignored; the app can always regenerate it)."""
        return self.base_dir / FIELD_IDS_FILE

    def writer(self) -> Credentials:
        return read_credentials(self.base_dir / WRITER_FILE, "writer")

    def admin(self) -> Credentials | None:
        """None when .env.admin does not exist (setup is optional); raises if it exists but is incomplete."""
        path = self.base_dir / ADMIN_FILE
        return read_credentials(path, "admin") if path.is_file() else None

    def config(self) -> dict:
        return read_config(self.base_dir / CONFIG_FILE)

    def site(self) -> str:
        """The Jira site address for browse links, or '' when config.json does not give one."""
        try:
            return str(self.config().get("site", "")).rstrip("/")
        except SettingsError:
            return ""

    def port(self, default: int = 5000) -> int:
        """Optional PORT from .env.writer (the only non-credential value read from it)."""
        path = self.base_dir / WRITER_FILE
        if not path.is_file():
            return default
        value = (dotenv_values(path, encoding="utf-8-sig").get("PORT") or "").strip()
        return int(value) if value.isdigit() else default

    def status(self) -> dict:
        """What the UI may show: readiness and messages, never a credential value."""

        def attempt(fn):
            try:
                return fn(), ""
            except SettingsError as exc:
                return None, str(exc)

        writer, writer_error = attempt(self.writer)
        admin, admin_error = attempt(self.admin)
        _, config_error = attempt(self.config)
        warnings = list(writer.warnings) if writer else []
        if admin:
            warnings += admin.warnings
        return {
            "writer_ready": writer is not None,
            "writer_error": writer_error,
            "admin_present": admin is not None,
            "admin_error": admin_error,
            "config_error": config_error,
            "warnings": warnings,
        }
