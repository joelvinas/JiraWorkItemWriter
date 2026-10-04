"""Turn a story or Epic YAML mapping into the fields of a Jira v3 request.

Jira REST API v3 takes plain strings for one-line fields (summary, short text fields) and Atlassian
Document Format (ADF) for rich text (the description and the multi-line custom fields). Which Jira
field a YAML key fills, and in which format, comes from fieldmap.py; the conversion to ADF is adf.py.

build_payload makes the body of the edit call for an existing issue (PUT /rest/api/3/issue/{key}).
fields_from is the part that makes the `fields` for any issue type, and is what a create call uses too.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator

import yaml

import keys
from adf import adf_to_text, field_to_adf
from fieldmap import FieldSpec

ISSUE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
PLACEHOLDER_RE = re.compile(r"\b[A-Z][A-Z0-9]*-TBD-\d+\b")
STORY_PLACEHOLDER_RE = re.compile(r"atomic story\s+([A-Z][A-Z0-9]*-TBD-\d+)")
FENCE_RE = re.compile(r"^\s*```[a-zA-Z]*\s*\n(.*?)\n\s*```\s*$", re.DOTALL)

SUMMARY_LIMIT = 255  # Jira refuses a longer summary
PREVIEW_CHARS = 100
# Identity keys the Mise agent writes into every story. They say which issue this is; they are not pushed as fields.
IDENTITY_KEYS = ("key", "parent")


class StoryFileError(ValueError):
    """The uploaded file or the requested options cannot produce a payload."""


def load_field_map(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_yaml(text: str) -> Any:
    """Parse YAML text. Tolerates a BOM and a ```yaml fence (the story files are .md)."""
    text = text.lstrip("﻿")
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


# --------------------------------------------------------------------------- fields
def _one_line(text: str) -> str:
    """A one-line field: line breaks become single spaces, and the ends are trimmed."""
    return re.sub(r"\s*\n\s*", " ", text.replace("\r\n", "\n").replace("\r", "\n")).strip()


def _preview(text: str) -> str:
    """The first non-blank line, shortened, for the readable summary of a field."""
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first if len(first) <= PREVIEW_CHARS else first[: PREVIEW_CHARS - 1].rstrip() + "…"


def fields_from(data: dict, specs: list[FieldSpec]) -> tuple[dict[str, Any], list[dict], list[str]]:
    """Make the `fields` of a Jira request from a YAML mapping.

    Returns (fields, report, warnings). A key that is missing or empty in the YAML is left out of the
    request, so Jira's current value is untouched. One-line fields become strings; rich fields become ADF
    in the format their spec says. `report` describes each field that was filled, for the preview.
    """
    fields: dict[str, Any] = {}
    report: list[dict] = []
    warnings: list[str] = []
    for spec in specs:
        value = data.get(spec.yaml_key)
        if value is None or (isinstance(value, str) and not value.strip()):
            warnings.append(f"{spec.yaml_key} is missing or empty in the file, so Jira's value is left unchanged.")
            continue
        if not isinstance(value, str):
            raise StoryFileError(f"{spec.yaml_key} must be text (use a | block for multi-line values).")
        if spec.rich:
            fields[spec.jira_field] = field_to_adf(value, spec.format)
            shown = adf_to_text(fields[spec.jira_field])
        else:
            fields[spec.jira_field] = shown = _one_line(value)
            if spec.jira_field == "summary" and len(shown) > SUMMARY_LIMIT:
                raise StoryFileError(f"summary is {len(shown)} characters; Jira limits it to {SUMMARY_LIMIT}.")
        report.append({"yaml_key": spec.yaml_key, "jira_field": spec.jira_field, "name": spec.name,
                       "format": spec.format, "chars": len(value.strip()), "preview": _preview(shown)})
    return fields, report, warnings


# --------------------------------------------------------------------------- the edit call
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
    specs: list[FieldSpec],
    field_map: dict,
    issue_key: str,
    placeholder: str | None = None,
    include_links: bool = True,
) -> dict:
    """Return {payload, fields, warnings, placeholder} for editing an existing issue from a story mapping.

    `specs` says which YAML keys fill which Jira fields (fieldmap.fields_for); `field_map` supplies the
    dependencies mapping.
    """
    issue_key = (issue_key or "").strip().upper()
    if not ISSUE_KEY_RE.match(issue_key):
        raise StoryFileError("Enter an issue key such as RTFD-12.")

    placeholder = (placeholder or "").strip() or detect_placeholder(story)
    if placeholder:
        story = _replace(story, placeholder, issue_key)

    dep_cfg = field_map.get("dependencies", {})
    dep_key = dep_cfg.get("yaml_key", "dependencies")

    fields, report, warnings = fields_from(story, specs)
    payload: dict[str, Any] = {}
    if fields:
        payload["fields"] = fields

    deps = story.get(dep_key)
    if include_links and deps:
        if not isinstance(deps, list):
            raise StoryFileError("dependencies must be a list.")
        entries = [e for e in (_link_entry(d, issue_key, warnings) for d in deps if isinstance(d, dict)) if e]
        if entries:
            link_field = dep_cfg.get("jira_field", "issuelinks")
            payload.setdefault("update", {})[link_field] = entries
            report.append({"yaml_key": dep_key, "jira_field": link_field, "name": "Issue links",
                           "format": f"{len(entries)} link" + ("s" if len(entries) != 1 else ""),
                           "chars": None, "preview": ", ".join(f"{e['add']['type']['name']} {next(iter(v['key'] for k, v in e['add'].items() if k != 'type'))}" for e in entries)})

    known = {s.yaml_key for s in specs} | {dep_key, *IDENTITY_KEYS}
    extra = sorted(k for k in story if k not in known)
    if extra:
        warnings.append("Not mapped for this issue type, so ignored: " + ", ".join(map(str, extra)) + ".")

    leftover = sorted({m for s in _iter_strings(payload) for m in PLACEHOLDER_RE.findall(s)})
    if leftover:
        warnings.append("Placeholders still present: " + ", ".join(leftover) + ". Replace them before sending.")
    proposed = keys.unresolved(payload)
    if proposed:
        warnings.append("Proposed keys still present: " + ", ".join(proposed)
                        + ". They have no Jira issue yet; replace them before sending.")

    if not payload:
        raise StoryFileError("Nothing to send: none of the mapped fields were found in the file.")

    return {"payload": payload, "fields": report, "warnings": warnings, "placeholder": placeholder}
