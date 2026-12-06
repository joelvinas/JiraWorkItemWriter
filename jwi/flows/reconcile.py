"""Matching the Epics in a file with Epics that already exist in Jira, and registering the ones that are ours.

When the database does not know an Epic (it was deleted, or the Epic was made by another run or copy of the
app) but Jira has one that looks like it, creating it again would make a duplicate. This module compares
them, field by field, and lets a person decide what to do. Nothing here writes to Jira: adopting an Epic
only records it in the database, with Jira's current values as the baseline (a snapshot of event "adopted").

How a file Epic is matched
  * The candidate is an Epic in the same project, not registered here, with the same summary (whitespace
    ignored). An Epic exported earlier names its Jira key and is matched with that issue directly.
  * Epics mention each other, and Jira's text says TRASH-22 where the file says @@Epic-02@@. So the
    candidates are matched first, giving a tentative key map, and each Epic's text is compared after
    rendering with that map.
  * Each field is classified:
        same             identical
        formatting only  the same words, different formatting (a person tidied it up): counts as a match
        references only  the same words except for which issue a mention points at: counts as a match, and
                         the references are queued to be updated
        different        the words differ
  * An Epic whose fields are all same, formatting only or references only is a MATCH. Any different field
    makes it DIFFERS, and a person decides: merge it (register it as ours, leaving the different fields
    alone from then on), create a new Epic, skip it for now, or never match it (asked for twice).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from jwi.core import keys
from jwi.flows import snapshots
from jwi.core.adf import adf_to_text, comparable
from jwi.flows.epic_flow import EpicFlow, _same_summary, find_issues, label_for, show
from jwi.flows.intake import Epic, EpicFile
from jwi.access.jira_client import JiraError
from jwi.access.jira_payload import StoryFileError, fields_from
from jwi.core.store import canonical_json

SAME, FORMATTING, REFERENCES, DIFFERENT = "same", "formatting only", "references only", "different"
MATCHABLE = (SAME, FORMATTING, REFERENCES)
SHOW_CHARS = 1500  # long enough to read a whole description


# --------------------------------------------------------------------------- classifying one field
def classify(ours: Any, theirs: Any, project: str) -> str:
    """How a field of the file compares with what Jira holds."""
    if canonical_json(ours) == canonical_json(theirs):
        return SAME
    if isinstance(ours, dict) and isinstance(theirs, dict):
        a, b = comparable(adf_to_text(ours)), comparable(adf_to_text(theirs))
        if a == b:
            return FORMATTING
        return REFERENCES if _abstract(a, project) == _abstract(b, project) else DIFFERENT
    if isinstance(ours, str) and isinstance(theirs, str) and _abstract(ours, project) == _abstract(theirs, project):
        return REFERENCES
    return DIFFERENT


def _abstract(text: str, project: str) -> str:
    """Mentions of other issues (proposed keys, and keys of this project) made indistinguishable."""
    return re.sub(rf"\b{re.escape(project)}-\d+\b", "⟦key⟧", keys.mask(text))


# --------------------------------------------------------------------------- results
@dataclass
class FieldCompare:
    name: str
    field_id: str
    status: str
    ours: str  # what the file would write, as text
    jira: str  # what Jira holds, as text


@dataclass
class Candidate:
    key: str
    id: str
    summary: str
    created: str | None = None
    updated: str | None = None
    creator: str | None = None
    creator_is_app: bool = False
    changes: list[dict] = field(default_factory=list)  # who changed which field, when, from what to what


@dataclass
class Match:
    epic: str  # canonical
    label: str
    status: str  # match, differs, ambiguous, no_match, registered or has_key
    candidates: list[Candidate] = field(default_factory=list)
    fields: list[FieldCompare] = field(default_factory=list)
    jira_key: str | None = None  # for registered
    note: str = ""


@dataclass
class Reconciliation:
    project: str
    matches: list[Match]
    unregistered: list[dict]  # every Epic in Jira that this database does not know: for choosing one by hand
    tentative: dict[str, str] = field(default_factory=dict)  # canonical -> Jira key assumed while comparing
    issues: dict[str, dict] = field(default_factory=dict, repr=False)  # Jira key -> the issue as read (not serialised)

    def match_for(self, canonical: str) -> Match | None:
        return next((m for m in self.matches if m.epic == canonical), None)


@dataclass
class AdoptResult:
    epic: str
    label: str
    status: str  # adopted or refused
    jira_key: str | None = None
    message: str = ""
    policies: dict[str, str] = field(default_factory=dict)  # field name -> formatting / diverged


# --------------------------------------------------------------------------- reading Jira
def _account_id(flow: EpicFlow) -> str | None:
    try:
        return flow.client.get("/myself").get("accountId")
    except JiraError:
        return None


def _read_candidate(flow: EpicFlow, key: str) -> dict:
    return flow.client.get(f"/issue/{key}", fields=flow.read_fields + ",created,updated,creator")


def _candidate(flow: EpicFlow, issue: dict, me: str | None, with_history: bool) -> Candidate:
    f = issue.get("fields") or {}
    creator = f.get("creator") or {}
    cand = Candidate(issue["key"], str(issue["id"]), f.get("summary") or "", f.get("created"), f.get("updated"),
                     creator.get("displayName"), bool(me and creator.get("accountId") == me))
    if with_history:
        for entry in flow.client.paged(f"/issue/{issue['key']}/changelog", keys=("values",)):
            who = entry.get("author") or {}
            for item in entry.get("items", []):
                if item.get("fieldId") in flow.field_names:
                    cand.changes.append({"when": entry.get("created"), "who": who.get("displayName"),
                                         "by_app": bool(me and who.get("accountId") == me),
                                         "field": flow.field_names[item["fieldId"]],
                                         "from": item.get("fromString") or "", "to": item.get("toString") or ""})
    return cand


# --------------------------------------------------------------------------- reconciling
def reconcile(flow: EpicFlow, file: EpicFile, choices: dict[str, str] | None = None) -> Reconciliation:
    """Compare every Epic of the file that the database does not know with the Epics Jira has. Reads only.

    `choices` ({canonical: Jira key}) pins an Epic to a chosen issue (a person's merge decision), even when
    the summaries differ.
    """
    choices = choices or {}
    project, store = flow.project, flow.store
    issues = find_issues(flow.client, project, flow.issue_type_id)
    registered = {i.jira_key for i in store.issues()}
    pool = [i for i in issues if i["key"] not in registered]
    by_key = {i["key"]: i for i in pool}

    # 1. candidates by summary (or by the key an export names, or by a person's choice)
    candidates: dict[str, list[dict]] = {}
    for epic in file.epics:
        if store.issue(epic.canonical):
            continue
        declined = store.declined_issue_ids(epic.canonical)
        if epic.canonical in choices:
            candidates[epic.canonical] = [by_key[choices[epic.canonical]]] if choices[epic.canonical] in by_key else []
        elif epic.jira_key:
            candidates[epic.canonical] = [by_key[epic.jira_key]] if epic.jira_key in by_key else []
        else:
            candidates[epic.canonical] = [i for i in pool if _same_summary(i["summary"], epic.summary) and i["id"] not in declined]
    claimed: dict[str, list[str]] = {}
    for canonical, found in candidates.items():
        for issue in found:
            claimed.setdefault(issue["key"], []).append(canonical)
    unique = {c: found[0]["key"] for c, found in candidates.items()
              if len(found) == 1 and len(claimed[found[0]["key"]]) == 1}

    # 2. read the unique candidates, then compare each Epic's text rendered with the tentative map
    me = _account_id(flow)
    issues_read = {key: _read_candidate(flow, key) for key in unique.values()}
    key_map = {**store.key_map(), **unique}
    matches: list[Match] = []
    for epic in file.epics:
        rec = store.issue(epic.canonical)
        if rec:
            matches.append(Match(epic.canonical, epic.label, "registered", jira_key=rec.jira_key))
            continue
        found = candidates.get(epic.canonical, [])
        if not found:
            matches.append(Match(epic.canonical, epic.label, "no_match",
                                 note="Jira has no Epic with this summary." if not epic.jira_key else
                                      f"The file names {epic.jira_key}, but that is not an Epic here that this database lacks."))
            continue
        if epic.canonical not in unique:
            cands = [_candidate(flow, _read_candidate(flow, i["key"]), me, with_history=True) for i in found]
            matches.append(Match(epic.canonical, epic.label, "ambiguous", cands,
                                 note="More than one Epic could be this one; choose which, or none."))
            continue
        issue = issues_read[unique[epic.canonical]]
        compared = _compare(flow, epic, issue, key_map)
        status = "match" if all(c.status in MATCHABLE for c in compared) else "differs"
        matches.append(Match(epic.canonical, epic.label, status,
                             [_candidate(flow, issue, me, with_history=(status == "differs"))], compared))
    return Reconciliation(project, matches, [{"key": i["key"], "id": i["id"], "summary": i["summary"]} for i in pool],
                          unique, {i["key"]: i for i in issues_read.values()})


def _compare(flow: EpicFlow, epic: Epic, issue: dict, key_map: dict[str, str]) -> list[FieldCompare]:
    source = {s.yaml_key: epic.data.get(s.yaml_key) for s in flow.specs}
    try:
        ours, _, _ = fields_from(keys.render_value(source, key_map), flow.specs)
    except StoryFileError:
        ours = {}
    theirs = snapshots.managed_values(issue, flow.custom_ids)
    out = []
    for spec in flow.specs:
        a, b = ours.get(spec.jira_field), theirs.get(spec.jira_field)
        out.append(FieldCompare(spec.name, spec.jira_field, classify(a, b, flow.project), show(a, SHOW_CHARS), show(b, SHOW_CHARS)))
    return out




# --------------------------------------------------------------------------- deciding
def _adopt(flow: EpicFlow, file: EpicFile, rec: Reconciliation, match: Match, t) -> AdoptResult:
    """Record one Epic as ours, inside the caller's transaction `t`. Writes nothing to Jira."""
    epic = next(e for e in file.epics if e.canonical == match.epic)
    cand = match.candidates[0]
    policies: dict[str, str] = {}
    for fc in match.fields:
        if fc.status == FORMATTING:
            policies[fc.field_id] = "formatting"  # a person's formatting stays; key swaps go into Jira's own text
        elif fc.status == DIFFERENT:
            policies[fc.field_id] = "diverged"  # a person's different value stays; never written
    t.register_issue(epic.canonical, epic.proposed, flow.issue_type, flow.project, cand.key, cand.id)
    t.record_snapshot(cand.id, cand.key, "adopted", snapshots.managed_values(rec.issues[cand.key], flow.custom_ids))
    for field_id, kind in policies.items():
        t.set_field_policy(cand.id, field_id, kind)
    return AdoptResult(epic.canonical, epic.label, "adopted", cand.key,
                       policies={flow.field_names[f]: k for f, k in policies.items()})


def _queue_references(flow: EpicFlow, file: EpicFile, rec: Reconciliation, results: list[AdoptResult], t) -> None:
    """Mentions of Epics that still have no issue (or whose reference differs in Jira) must be revisited later."""
    key_map = t.key_map()
    for result in results:
        if result.status != "adopted":
            continue
        epic = next(e for e in file.epics if e.canonical == result.epic)
        references_differ = any(c.status == REFERENCES for c in rec.match_for(result.epic).fields)
        for target in keys.references({s.yaml_key: epic.data.get(s.yaml_key) for s in flow.specs}):
            if target not in key_map or references_differ:
                t.add_pending_ref(result.epic, target)


def adopt_matches(flow: EpicFlow, file: EpicFile, canonicals: list[str]) -> list[AdoptResult]:
    """Register the Epics Jira already has that match the file. Each is re-checked now, and only a real MATCH is
    adopted: a person's tidying of the formatting counts as a match, a different wording does not."""
    rec = reconcile(flow, file)
    refused: list[AdoptResult] = []
    todo: list[Match] = []
    for canonical in canonicals:
        match = rec.match_for(canonical)
        label = match.label if match else label_for(canonical, file)
        if match is not None and match.status == "match":
            todo.append(match)
            continue
        reason = {"registered": "is already registered", "differs": "is no longer an exact match; look at it and decide",
                  "ambiguous": "could be more than one Epic; choose which", "no_match": "has no matching Epic in Jira"}
        refused.append(AdoptResult(canonical, label, "refused", message=f"{label} {reason.get(match.status if match else '', 'is not in the file')}."))
    adopted: list[AdoptResult] = []
    with flow.store.tx() as t:  # all of them, or none
        for match in todo:
            adopted.append(_adopt(flow, file, rec, match, t))
        _queue_references(flow, file, rec, adopted, t)
    return adopted + refused


def merge(flow: EpicFlow, file: EpicFile, canonical: str, issue_key: str) -> AdoptResult:
    """A person's decision: this Jira Epic is the file's Epic, even though some fields differ.

    The fields that differ are never written by later updates (the person's version stays); a field that differs
    only in formatting keeps its formatting. Nothing is written to Jira.
    """
    epic = next((e for e in file.epics if e.canonical == canonical), None)
    if epic is None:
        return AdoptResult(canonical, label_for(canonical, file), "refused", message="That Epic is not in the file.")
    if flow.store.issue(canonical):
        return AdoptResult(canonical, epic.label, "refused", message=f"{epic.label} is already registered.")
    rec = reconcile(flow, file, choices={canonical: issue_key})
    match = rec.match_for(canonical)
    if match is None or match.status not in ("match", "differs"):
        return AdoptResult(canonical, epic.label, "refused",
                           message=f"{issue_key} is not an Epic in {flow.project} that this database lacks, or another Epic claims it.")
    with flow.store.tx() as t:
        result = _adopt(flow, file, rec, match, t)
        _queue_references(flow, file, rec, [result], t)
    return result


def decline(flow: EpicFlow, file: EpicFile, canonical: str, issue_key: str, confirm: Any) -> AdoptResult:
    """A person's decision: this Jira Epic is NOT the file's Epic, and must not be offered again.

    Permanent: the app has no undo. Refused unless `confirm` is exactly True. (Removing the Epic from the
    Epics file is the easier way to stop seeing it, and cannot go wrong.)
    """
    epic = next((e for e in file.epics if e.canonical == canonical), None)
    label = epic.label if epic else label_for(canonical, file)
    if confirm is not True:
        return AdoptResult(canonical, label, "refused", message="Never matching an Epic must be confirmed.")
    issues = {i["key"]: i for i in find_issues(flow.client, flow.project, flow.issue_type_id)}
    if epic is None or issue_key not in issues:
        return AdoptResult(canonical, label, "refused", message=f"{issue_key} is not an Epic in {flow.project}, or {label} is not in the file.")
    flow.store.decline_match(canonical, issues[issue_key]["id"], issue_key)
    return AdoptResult(canonical, label, "declined", issue_key, message=f"{issue_key} will no longer be offered as a match for {label}.")
