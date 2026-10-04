"""Turn a story YAML file into the JSON body for Jira's edit-issue call.

PUT /rest/api/2/issue/{key}

API v2 is used on purpose: it accepts wiki markup strings for the description
and for textarea custom fields, which is how the existing issues are stored.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Iterator

import yaml

ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
PLACEHOLDER_RE = re.compile(r"\b[A-Z][A-Z0-9]*-TBD-\d+\b")
STORY_PLACEHOLDER_RE = re.compile(r"atomic story\s+([A-Z][A-Z0-9]*-TBD-\d+)")
FENCE_RE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n\s*```\s*$", re.DOTALL)

FORMATS = ("plain", "noformat", "monospace")


class StoryFileError(ValueError):
    """The uploaded file or the requested options cannot produce a payload."""


def load_field_map(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def resolve_field_ids(field_map: dict, ids: dict[str, str]) -> dict:
    """Return a copy of the field map with every custom field's Jira id filled in.

    `ids` is {yaml_key: customfield_id} from the field check. Built-in fields name
    their Jira field in field_map.json already and are left alone.
    """
    resolved = copy.deepcopy(field_map)
    unknown = []
    for yaml_key, cfg in resolved["fields"].items():
        if "jira_field" in cfg:
            continue
        if yaml_key in ids:
            cfg["jira_field"] = ids[yaml_key]
        else:
            unknown.append(yaml_key)
    if unknown:
        raise StoryFileError(
            "The field check has no Jira field for: " + ", ".join(unknown)
            + ". Check that config.json declares them (with a yaml_key) and that the Field check page passes."
        )
    return resolved


def load_yaml(text: str) -> Any:
    """Parse YAML text. Tolerates a BOM and a ```yaml fence (the story files are .md)."""
    text = text.lstrip("\ufeff")
    fenced = FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        problem = getattr(exc, "problem", None) or "invalid YAML"
        raise StoryFileError(f"Could not read the YAML{where}: {problem}.") from exc


def parse_story(text: str) -> dict:
    """Parse the YAML and return the mapping under jira_fields."""
    data = load_yaml(text)
    if not isinstance(data, dict):
        raise StoryFileError("The file must contain a YAML mapping with a jira_fields key.")
    story = data.get("jira_fields", data)
    if not isinstance(story, dict):
        raise StoryFileError("jira_fields must be a mapping of field names to values.")
    return story


def _iter_strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from _iter_strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from _iter_strings(value)


def detect_placeholder(story: dict) -> str | None:
    """Find the story's own placeholder id, for example ICE-TBD-4."""
    blob = "\n".join(_iter_strings(story))
    own = STORY_PLACEHOLDER_RE.search(blob)
    if own:
        return own.group(1)
    found = PLACEHOLDER_RE.findall(blob)
    if not found:
        return None
    return max(set(found), key=found.count)


def _replace(obj: Any, old: str, new: str) -> Any:
    if isinstance(obj, str):
        return re.sub(rf"(?<![\w-]){re.escape(old)}(?![\w-])", new, obj)
    if isinstance(obj, dict):
        return {k: _replace(v, old, new) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace(v, old, new) for v in obj]
    return obj


def format_text(text: str, fmt: str, label: str, warnings: list[str]) -> str:
    """Normalise line endings and wrap the text in the requested wiki markup."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n").rstrip()
    if fmt == "plain":
        return text
    if fmt == "noformat":
        if "{noformat}" in text:
            warnings.append(
                f"{label} contains the text {{noformat}}, which will end the preformatted block early in Jira."
            )
        return f"{{noformat}}\n{text}\n{{noformat}}"
    if fmt == "monospace":
        if "\n" in text or "}}" in text:
            warnings.append(
                f"{label} spans several lines or contains '}}}}', so it was sent as plain text instead of {{{{...}}}}."
            )
            return text
        return "{{" + text + "}}"
    raise StoryFileError(f"Unknown format '{fmt}' for {label}.")


def _link_entry(dep: dict, issue_key: str, warnings: list[str]) -> dict | None:
    link_type = str(dep.get("link_type") or "").strip()
    inward = str(dep.get("inward_issue") or "").strip()
    outward = str(dep.get("outward_issue") or "").strip()
    if not (link_type and inward and outward):
        warnings.append("A dependency needs link_type, inward_issue and outward_issue, so it was skipped.")
        return None
    # The edit call describes the link from the edited issue's point of view.
    # If this issue is the inward end (for example "is blocked by"), the other
    # issue appears under inwardIssue, exactly as in the issue's own JSON.
    if issue_key == inward:
        side, other = "inwardIssue", outward
    elif issue_key == outward:
        side, other = "outwardIssue", inward
    else:
        warnings.append(
            f"Dependency {link_type} {inward} / {outward} does not involve {issue_key}, so it was skipped."
        )
        return None
    return {"add": {"type": {"name": link_type}, side: {"key": other}}}


def build_payload(
    story: dict,
    field_map: dict,
    issue_key: str,
    placeholder: str | None = None,
    include_links: bool = True,
    format_overrides: dict[str, str] | None = None,
) -> dict:
    """Return {payload, fields, warnings, placeholder} for the given story."""
    issue_key = (issue_key or "").strip().upper()
    if not ISSUE_KEY_RE.match(issue_key):
        raise StoryFileError("Enter an issue key such as RTFD-12.")

    warnings: list[str] = []
    placeholder = (placeholder or "").strip() or detect_placeholder(story)
    if placeholder:
        story = _replace(story, placeholder, issue_key)

    overrides = format_overrides or {}
    mapped = field_map["fields"]
    dep_cfg = field_map.get("dependencies", {})
    dep_key = dep_cfg.get("yaml_key", "dependencies")

    fields: dict[str, str] = {}
    report: list[dict] = []
    for yaml_key, cfg in mapped.items():
        if "jira_field" not in cfg:
            raise StoryFileError(f"{yaml_key} has no Jira field id yet (call resolve_field_ids with the field check's ids).")
        fmt = overrides.get(yaml_key, cfg["format"])
        if fmt not in FORMATS:
            raise StoryFileError(f"Unknown format '{fmt}' for {yaml_key}.")
        value = story.get(yaml_key)
        if value is None or (isinstance(value, str) and not value.strip()):
            warnings.append(f"{yaml_key} is missing or empty in the file, so Jira's value is left unchanged.")
            continue
        if not isinstance(value, str):
            raise StoryFileError(f"{yaml_key} must be text (use a | block for multi-line values).")
        fields[cfg["jira_field"]] = format_text(value, fmt, yaml_key, warnings)
        report.append(
            {
                "yaml_key": yaml_key,
                "jira_field": cfg["jira_field"],
                "format": fmt,
                "chars": len(fields[cfg["jira_field"]]),
            }
        )

    payload: dict[str, Any] = {}
    if fields:
        payload["fields"] = fields

    deps = story.get(dep_key)
    if include_links and deps:
        if not isinstance(deps, list):
            raise StoryFileError("dependencies must be a list.")
        entries = [e for e in (_link_entry(d, issue_key, warnings) for d in deps if isinstance(d, dict)) if e]
        if entries:
            payload.setdefault("update", {})[dep_cfg.get("jira_field", "issuelinks")] = entries
            report.append(
                {
                    "yaml_key": dep_key,
                    "jira_field": dep_cfg.get("jira_field", "issuelinks"),
                    "format": f"{len(entries)} link" + ("s" if len(entries) != 1 else ""),
                    "chars": None,
                }
            )

    known = set(mapped) | {dep_key}
    extra = sorted(k for k in story if k not in known)
    if extra:
        warnings.append("Not in field_map.json, so ignored: " + ", ".join(map(str, extra)) + ".")

    leftover = sorted({m for s in _iter_strings(payload) for m in PLACEHOLDER_RE.findall(s)})
    if leftover:
        warnings.append("Placeholders still present: " + ", ".join(leftover) + ". Replace them before sending.")

    if not payload:
        raise StoryFileError("Nothing to send: none of the mapped fields were found in the file.")

    return {"payload": payload, "fields": report, "warnings": warnings, "placeholder": placeholder}
