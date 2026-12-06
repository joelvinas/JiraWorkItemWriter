"""Which Jira field each YAML key goes to, and in what format, for one project and issue type.

  * Built-in fields (summary, description) come from field_map.json.
  * Custom fields come from config.json (the field's yaml_key, type and format, and which issue types
    use it) and their Jira ids from the field check's cache (field_ids.json).

Nothing here knows a customfield id: they are looked up, per project and issue type, from what the
field check found in Jira.

A field's format is "plain" (a one-line string: summary, a short text field) or one of the ADF formats
from adf.py (text, gherkin, markdown, markdown-rendered) for multi-line fields.
"""

from __future__ import annotations

from dataclasses import dataclass

from jwi.core.adf import FORMATS as ADF_FORMATS
from jwi.core.adf import TEXT

PLAIN = "plain"
FORMATS = (PLAIN, *ADF_FORMATS)
TEXTFIELD = ":textfield"
TEXTAREA = ":textarea"


class FieldMapError(Exception):
    """The field map cannot be built, with a message that says what to fix."""


@dataclass(frozen=True)
class FieldSpec:
    yaml_key: str  # the key in the YAML file
    jira_field: str  # "summary", "description" or a customfield id
    name: str  # a human name, for messages
    format: str  # PLAIN or an ADF format
    custom: bool

    @property
    def rich(self) -> bool:
        """True when Jira stores this field as ADF rather than a plain string."""
        return self.format != PLAIN


def builtin_specs(field_map: dict) -> list[FieldSpec]:
    """summary and description, as field_map.json describes them."""
    specs = []
    for yaml_key, cfg in (field_map.get("fields") or {}).items():
        if not isinstance(cfg, dict) or not cfg.get("jira_field"):
            raise FieldMapError(f"field_map.json: '{yaml_key}' needs a jira_field. Only built-in Jira fields belong "
                                "there; custom fields are declared in config.json.")
        fmt = cfg.get("format", PLAIN)
        if fmt not in FORMATS:
            raise FieldMapError(f"field_map.json: '{yaml_key}' has an unknown format '{fmt}' (use one of: {', '.join(FORMATS)}).")
        specs.append(FieldSpec(yaml_key, cfg["jira_field"], yaml_key, fmt, custom=False))
    return specs


def fields_for(config: dict, cache: dict, project: str, issue_type: str, field_map: dict) -> list[FieldSpec]:
    """The fields a `project` / `issue_type` issue can be filled from YAML: built-ins first, then the custom
    fields config.json lists for that issue type, in the order it lists them.

    `issue_type` is the name as written in config.json. `cache` is the field check's field_ids.json.
    """
    try:
        ids = cache["projects"][project]["issue_types"][issue_type]["fields"]
    except (KeyError, TypeError):
        raise FieldMapError(f"{project} / {issue_type} is not in field_ids.json. Check that config.json lists "
                            f"project {project} with a {issue_type} issue type, and that the Field check page passes.") from None
    try:
        names = config["projects"][project]["issue_types"][issue_type]
    except (KeyError, TypeError):
        raise FieldMapError(f"config.json does not list project {project} with a {issue_type} issue type.") from None

    specs = builtin_specs(field_map)
    for name in names:
        declared = config.get("fields", {}).get(name)
        if declared is None:
            raise FieldMapError(f"config.json lists '{name}' for {project} / {issue_type} but does not declare it under fields.")
        yaml_key = declared.get("yaml_key")
        if not yaml_key:
            raise FieldMapError(f"config.json: field '{name}' has no yaml_key, so no YAML key can fill it.")
        if name not in ids:
            raise FieldMapError(f"field_ids.json has no id for '{name}' on {project} / {issue_type}; run the Field check page.")
        type_key = str(declared.get("type", ""))
        if type_key.endswith(TEXTFIELD):
            fmt = PLAIN  # a one-line field takes a plain string
        elif type_key.endswith(TEXTAREA):
            fmt = declared.get("format", TEXT)  # a multi-line field takes ADF, in the format config.json declares
        else:
            raise FieldMapError(f"config.json: field '{name}' has the type {type_key!r}, which the app cannot fill from YAML.")
        specs.append(FieldSpec(yaml_key, ids[name], name, fmt, custom=True))

    seen: dict[str, str] = {}
    for spec in specs:
        if spec.yaml_key in seen:
            raise FieldMapError(f"The YAML key '{spec.yaml_key}' is used by both '{seen[spec.yaml_key]}' and '{spec.name}'.")
        seen[spec.yaml_key] = spec.name
    return specs
