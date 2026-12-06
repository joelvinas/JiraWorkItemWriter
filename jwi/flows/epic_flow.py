"""Creating Epics in Jira, one at a time, and keeping their references to each other correct.

The Epic Generation prompt writes proposed keys (@@Epic-07@@) because it cannot know Jira's. This
module creates each Epic, learns the real key, and swaps it in wherever other Epics mention it:

  creating Epic B
    1. its own text is rendered with every key already known; a mention of an Epic that does not exist yet
       stays as the proposed key and is recorded as a pending reference
    2. Jira is asked whether an Epic with the same summary already exists (a lost database must not turn
       into a duplicate); if so nothing is created unless the operator insists
    3. POST /issue. A failed create is never retried: after an ambiguous answer the next attempt's
       duplicate check finds the Epic if it was made
    4. the key is registered, and Jira's own answer is recorded as the baseline snapshot ("created")
  then, for every earlier Epic whose text was waiting for B
    5. its text is re-rendered from the ORIGINAL text with proposed keys (never from Jira's text)
    6. the overwrite guard looks at only the fields about to be written: if a person changed them in
       Jira since our last write, nothing is written and the difference is shown
    7. otherwise those fields are PUT, and Jira's answer is recorded as a new baseline ("updated")

Only fields whose rendered value changed are written, so a key swap rewrites the description and
leaves everything else alone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import requests

from jwi.core import keys
from jwi.flows import snapshots
from jwi.core.adf import adf_to_text
from jwi.fields.field_discovery import NEXT_GEN, discover, problem_text
from jwi.access.fieldmap import fields_for
from jwi.flows.intake import Epic, EpicFile
from jwi.access.jira_client import JiraClient, JiraError
from jwi.access.jira_payload import StoryFileError, fields_from
from jwi.core.store import Store, StoreError, canonical_json, value_hash

EPIC_TYPE = "Epic"
SHOW_CHARS = 300


# --------------------------------------------------------------------------- helpers
def show(value: Any, limit: int = SHOW_CHARS) -> str:
    """A field value as short readable text, for comparing before and after."""
    if value is None:
        return "(empty)"
    text = adf_to_text(value) if isinstance(value, dict) else str(value)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def items_of(file) -> list:
    """The issues in a loaded file: the Epics of an Epic file, or the Stories of a set of story files."""
    return file.stories if hasattr(file, "stories") else file.epics


def label_for(canonical: str, file=None) -> str:
    """How to show a proposed key: as the file wrote it when the file has that issue, else in the current format."""
    if file:
        for item in items_of(file):
            if item.canonical == canonical:
                return item.proposed
    kind, *numbers = canonical.split(":")
    if kind == "epic":
        return f"@@Epic-{int(numbers[0]):02d}@@"
    if kind == "story":
        return f"@@Story-{int(numbers[0]):02d}-{int(numbers[1]):02d}@@"
    return canonical


def jql_quote(value: str) -> str:
    """A JQL string literal. A project key can be a reserved word (DROP is one), so keys are always quoted."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def find_issues(client: JiraClient, project: str, issue_type_id: str, parent: str | None = None) -> list[dict]:
    """Every issue of one type in a project (under one parent, when given), as {key, id, summary}. (JQL cannot test
    a summary for equality, so we fetch the few candidates and compare exactly.)"""
    jql = f"project = {jql_quote(project)} AND issuetype = {issue_type_id}"
    if parent:
        jql += f" AND parent = {jql_quote(parent)}"
    found: list[dict] = []
    token = None
    while True:
        params: dict[str, Any] = {"jql": jql, "fields": "summary", "maxResults": 100}
        if token:
            params["nextPageToken"] = token
        data = client.get("/search/jql", **params)
        found += [{"key": i["key"], "id": i["id"], "summary": (i.get("fields") or {}).get("summary") or ""} for i in data.get("issues", [])]
        token = data.get("nextPageToken")
        if data.get("isLast", True) or not token:
            return found


def _same_summary(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


# --------------------------------------------------------------------------- the gate
@dataclass
class Gate:
    ok: bool
    reasons: list[str]
    result: dict | None = None


def check_gate(client: JiraClient, config: dict, project: str, issue_type: str = EPIC_TYPE) -> Gate:
    """Ask Jira, now, whether the writer can create `issue_type` issues with every field config.json lists for it.

    Always live: never from field_ids.json. Only this issue type's fields count, so a problem with a Story
    field does not stop Epics.
    """
    result = discover(client, config)
    reasons: list[str] = []
    entry = ((result["projects"].get(project) or {}).get("issue_types") or {}).get(issue_type)
    if entry is None:
        reasons += [p for p in result["problems"] if p.startswith(f"{project}:")] or \
                   [f"{project} has no {issue_type} issue type the app can use. Check config.json and the Field check page."]
    else:
        team = (result["results"].get(project) or {}).get("style") == NEXT_GEN  # its layout message below says what to do
        for name, f in entry["fields"].items():
            if not f.get("id") and not team:
                if f["status"] == "missing":
                    reasons.append(problem_text(name, {"status": "missing"}))
                else:
                    reasons.append(f"field '{name}' cannot be used: it is {f['status'].replace('_', ' ')} in Jira")
        reasons += [p for p in result["problems"] if p.startswith(f"{project}/{issue_type}:")]
        if entry["other_required_on_create"]:
            reasons.append(f"Jira also requires these fields on a new {issue_type}, which this app does not fill: "
                           + ", ".join(entry["other_required_on_create"]))
    return Gate(not reasons, list(dict.fromkeys(reasons)), result)


def gone_message(label: str, jira_key: str) -> str:
    """What to say when a registered issue is not in Jira any more. A 404 can also mean the account cannot see it."""
    return (f"{label} is registered here as {jira_key}, but Jira no longer has {jira_key} (not found, or not visible to the "
            "writer account). Nothing was retried or recreated. If it was deleted on purpose, you can forget this mapping.")


# --------------------------------------------------------------------------- results
@dataclass
class Prepared:
    epic: str  # canonical
    label: str
    status: str  # ready, created, has_key or blocked
    jira_key: str | None = None
    body: dict | None = None  # what would be sent to POST /issue
    report: list[dict] = field(default_factory=list)  # the readable summary of each field
    warnings: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # canonical keys mentioned that have no issue yet
    duplicates: list[dict] = field(default_factory=list)  # existing Epics with the same summary, not registered here
    fixups: list[dict] = field(default_factory=list)  # earlier Epics that will be updated once this one exists
    links: list[str] = field(default_factory=list)  # Stories only: the links this Story queues, in plain words


@dataclass
class Fixup:
    source: str  # canonical key of the Epic whose text was waiting
    label: str
    jira_key: str | None
    status: str  # updated, blocked, no_baseline, nothing, not_in_file, gone or failed
    fields: list[str] = field(default_factory=list)  # names of the fields written
    changes: list[dict] = field(default_factory=list)  # for blocked: what a person changed, and what we would write
    message: str = ""


@dataclass
class CreateResult:
    status: str  # created, duplicate, failed, or the Prepared status when nothing was attempted
    label: str
    jira_key: str | None = None
    jira_id: str | None = None
    message: str = ""
    maybe_created: bool = False  # the answer was ambiguous: the Epic may exist
    duplicates: list[dict] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    fixups: list[Fixup] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- the flow
class EpicFlow:
    def __init__(self, client: JiraClient, store: Store, config: dict, cache: dict, field_map: dict,
                 project: str, issue_type: str = EPIC_TYPE):
        self.client, self.store, self.project, self.issue_type = client, store, project, issue_type
        self.specs = fields_for(config, cache, project, issue_type, field_map)  # FieldMapError says what to fix
        self.issue_type_id = cache["projects"][project]["issue_types"][issue_type]["id"]
        self.custom_ids = [s.jira_field for s in self.specs if s.custom]
        self.read_fields = ",".join(snapshots.managed_field_ids(self.custom_ids))
        self.field_names = {s.jira_field: s.name for s in self.specs}  # Jira field id -> the name people know it by

    # ---- reading
    def _source(self, epic: Epic) -> dict:
        """The text fields of an Epic as the file wrote them, with proposed keys."""
        return {s.yaml_key: epic.data.get(s.yaml_key) for s in self.specs}

    def _rendered(self, epic: Epic) -> dict:
        return keys.render_value(self._source(epic), self.store.key_map())

    def _read_issue(self, key: str) -> dict:
        return self.client.get(f"/issue/{key}", fields=self.read_fields)

    def status_of(self, epic: Epic, file: EpicFile | None = None) -> dict:
        """Where this Epic stands, for the list: not_pushed, created (maybe waiting on others) or has_key."""
        rec = self.store.issue(epic.canonical)
        if rec:
            waiting = self.store.pending_targets_of(epic.canonical)
            first = next(iter(self.store.snapshot_history(rec.jira_id)), None)
            return {"state": "created", "jira_key": rec.jira_key, "waiting_on": [label_for(t, file) for t in waiting],
                    "adopted": first is not None and first.event == "adopted"}
        if epic.jira_key:
            return {"state": "has_key", "jira_key": epic.jira_key, "waiting_on": [], "adopted": False}
        return {"state": "not_pushed", "jira_key": None, "waiting_on": [], "adopted": False}

    def waiting(self, file: EpicFile | None = None) -> list[dict]:
        """Created Epics whose text still holds a proposed key, and for each, which keys and whether they exist now."""
        by_source: dict[str, list[dict]] = {}
        for source, target in self.store.pending_refs():
            if self.store.issue(source):
                by_source.setdefault(source, []).append({"canonical": target, "label": label_for(target, file),
                                                         "exists": self.store.issue(target) is not None})
        return [{"source": s, "label": label_for(s, file), "jira_key": self.store.issue(s).jira_key, "targets": t}
                for s, t in by_source.items()]

    # ---- preparing (the preview; reads Jira, changes nothing)
    def prepare(self, epic: Epic, file: EpicFile | None = None, check_duplicates: bool = True) -> Prepared:
        prep = Prepared(epic.canonical, epic.label, "ready", warnings=list(epic.warnings))
        rec = self.store.issue(epic.canonical)
        if rec:
            prep.status, prep.jira_key = "created", rec.jira_key
            prep.problems.append(f"{epic.proposed} was already created as {rec.jira_key}.")
            return prep
        if epic.jira_key:
            prep.status, prep.jira_key = "has_key", epic.jira_key
            prep.problems.append(f"This Epic already carries the Jira key {epic.jira_key} (it was exported from an earlier run), "
                                 "so it is not created again.")
            return prep

        key_map = self.store.key_map()
        rendered = self._rendered(epic)
        try:
            fields, report, _ = fields_from(rendered, self.specs)
        except StoryFileError as exc:
            prep.status = "blocked"
            prep.problems.append(str(exc))
            return prep
        prep.report = report
        prep.body = {"fields": {"project": {"key": self.project}, "issuetype": {"id": self.issue_type_id}, **fields}}
        prep.pending = [c for c in keys.references(rendered) if c not in key_map]

        if check_duplicates:
            registered = {i.jira_key for i in self.store.issues()}
            declined = self.store.declined_issue_ids(epic.canonical)  # a person said these are not this Epic
            summary = str(rendered.get("summary") or "")
            prep.duplicates = [i for i in find_issues(self.client, self.project, self.issue_type_id)
                               if i["key"] not in registered and i["id"] not in declined and _same_summary(i["summary"], summary)]
        for source in self.store.pending_sources_for(epic.canonical):
            rec_source = self.store.issue(source)
            prep.fixups.append({"source": source, "label": label_for(source, file), "jira_key": rec_source.jira_key if rec_source else None})
        return prep

    # ---- creating
    def create(self, epic: Epic, file: EpicFile, allow_duplicate: bool = False) -> CreateResult:
        prep = self.prepare(epic, file)
        if prep.status != "ready":
            return CreateResult(prep.status, prep.label, prep.jira_key, message=" ".join(prep.problems))
        if prep.duplicates and not allow_duplicate:
            return CreateResult("duplicate", prep.label, duplicates=prep.duplicates,
                                message="An Epic with this summary already exists in Jira. Nothing was created.")
        try:
            made = self.client.post("/issue", prep.body)
        except JiraError as exc:
            return CreateResult("failed", prep.label, message=f"Jira answered {exc.status}: {exc.detail}",
                                maybe_created=exc.status >= 500)
        except requests.RequestException as exc:
            return CreateResult("failed", prep.label, maybe_created=True,
                                message=f"Could not get an answer from Jira ({exc.__class__.__name__}).")

        result = CreateResult("created", prep.label, made["key"], str(made["id"]), pending=prep.pending, warnings=prep.warnings)
        try:
            self.store.register_issue(epic.canonical, epic.proposed, self.issue_type, self.project, made["key"], made["id"])
        except StoreError as exc:  # created in Jira but not recorded: say so loudly
            result.warnings.append(f"Created as {made['key']}, but it could not be recorded: {exc}")
            return result
        try:
            snapshots.record(self.store, self._read_issue(made["key"]), self.custom_ids, "created")
        except (JiraError, requests.RequestException) as exc:
            result.warnings.append(f"Created as {made['key']}, but its baseline could not be recorded ({exc.__class__.__name__}). "
                                   "Later updates to it will ask before writing.")
        for target in prep.pending:
            self.store.add_pending_ref(epic.canonical, target)
        result.fixups = self.update_references(file, targets=[epic.canonical])
        return result

    # ---- updating earlier Epics when a later one appears
    def update_references(self, file: EpicFile, targets: list[str] | None = None, only_sources: list[str] | None = None,
                          force: bool = False) -> list[Fixup]:
        """Update every Epic whose text was waiting for one of `targets` (default: any target that exists now)."""
        pending = [(s, t) for s, t in self.store.pending_refs() if self.store.issue(t)]
        sources = list(dict.fromkeys(s for s, t in pending if targets is None or t in targets))
        if only_sources is not None:
            sources = [s for s in sources if s in only_sources]
        return [self._fixup(source, file, force) for source in sources]

    def _fixup(self, source: str, file: EpicFile, force: bool) -> Fixup:
        rec = self.store.issue(source)
        label = label_for(source, file)
        epic = next((e for e in items_of(file) if e.canonical == source), None)
        if rec is None or epic is None:
            return Fixup(source, label, rec.jira_key if rec else None, "not_in_file",
                         message=f"{label} is waiting for an update, but its text is not in this file. Load the file that has it.")
        try:
            new_fields, _, _ = fields_from(self._rendered(epic), self.specs)
        except StoryFileError as exc:
            return Fixup(source, label, rec.jira_key, "failed", message=str(exc))

        # An adopted Epic may carry notes on how a person's version differs from the file (see reconcile.py):
        # "diverged" fields are the person's and are never written; "formatting" fields keep the person's
        # formatting, so a key swap goes into Jira's own text instead of re-rendering from the file.
        policies = self.store.field_policies(rec.jira_id)
        diverged = [f for f in new_fields if policies.get(f) == "diverged"]
        left_alone = [self.field_names.get(f, f) for f in diverged]
        for field_id in diverged:
            del new_fields[field_id]
        issue = None
        if any(policies.get(f) == "formatting" for f in new_fields):
            try:
                issue = self._read_issue(rec.jira_key)
            except (JiraError, requests.RequestException) as exc:
                return self._read_failed(source, label, rec, exc)
            current = snapshots.managed_values(issue, self.custom_ids)
            key_map = self.store.key_map()
            for field_id in [f for f in new_fields if policies.get(f) == "formatting"]:
                if current.get(field_id) is None:
                    del new_fields[field_id]
                else:
                    new_fields[field_id] = keys.render_value(current[field_id], key_map)
        note = f" Left alone, as a person's version was kept: {', '.join(left_alone)}." if left_alone else ""

        baseline = self.store.latest_snapshot(rec.jira_id, events=snapshots.BASELINE_EVENTS)
        to_write = {fid: v for fid, v in new_fields.items()
                    if baseline is None or fid not in baseline.fields or baseline.fields[fid].value_hash != value_hash(canonical_json(v))}
        if not to_write:  # the references resolved without changing any text
            self._resolve(source)
            return Fixup(source, label, rec.jira_key, "nothing", message="Nothing in its text needed to change." + note)
        try:
            issue = issue or self._read_issue(rec.jira_key)
            guard = snapshots.guard(self.store, issue, self.custom_ids, only=list(to_write))
        except (JiraError, requests.RequestException) as exc:
            return self._read_failed(source, label, rec, exc)

        if baseline is None and not force:
            return Fixup(source, label, rec.jira_key, "no_baseline",
                         message=f"There is no record of what was last written to {rec.jira_key}, so a person's edits cannot be ruled out.",
                         changes=[self._change(fid, None, issue["fields"].get(fid), v) for fid, v in to_write.items()])
        if guard.blocked and not force:
            return Fixup(source, label, rec.jira_key, "blocked",
                         message=f"{rec.jira_key} was changed in Jira after the last write; nothing was overwritten.",
                         changes=[self._change(c.field_id, c.before, c.after, to_write[c.field_id]) for c in guard.comparison.changes])
        try:
            self.client.put(f"/issue/{rec.jira_key}", {"fields": to_write})
        except JiraError as exc:
            if exc.status == 404:
                return self._gone(source, label, rec)
            return Fixup(source, label, rec.jira_key, "failed", message=f"Jira answered {exc.status}: {exc.detail}")
        except requests.RequestException as exc:
            return Fixup(source, label, rec.jira_key, "failed", message=f"Could not get an answer from Jira ({exc.__class__.__name__}).")
        warning = ""
        try:
            snapshots.record(self.store, self._read_issue(rec.jira_key), self.custom_ids, "updated")
        except (JiraError, requests.RequestException):
            warning = " The new baseline could not be recorded."
        self._resolve(source)
        return Fixup(source, label, rec.jira_key, "updated", fields=[self.field_names.get(f, f) for f in to_write],
                     message="Updated." + warning + note)

    def _read_failed(self, source: str, label: str, rec, exc: Exception) -> Fixup:
        if isinstance(exc, JiraError) and exc.status == 404:
            return self._gone(source, label, rec)
        return Fixup(source, label, rec.jira_key, "failed", message=f"Could not read {rec.jira_key} from Jira ({exc.__class__.__name__}).")

    @staticmethod
    def _gone(source: str, label: str, rec) -> Fixup:
        """A registered issue that Jira no longer has. Never retried and never recreated; a person decides."""
        return Fixup(source, label, rec.jira_key, "gone", message=gone_message(label, rec.jira_key))

    def forget(self, canonical: str) -> dict:
        """Forget the mapping of an issue that was deleted in Jira (this database only; Jira is not touched)."""
        return self.store.unregister_issue(canonical)

    def _resolve(self, source: str) -> None:
        for target in self.store.pending_targets_of(source):
            if self.store.issue(target):
                self.store.resolve_pending_ref(source, target)

    def _change(self, field_id: str, before: Any, now: Any, ours: Any) -> dict:
        return {"field": self.field_names.get(field_id, field_id), "recorded": show(before), "in_jira_now": show(now), "ours": show(ours)}
