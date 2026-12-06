"""Record what Jira holds for the fields we manage, and compare it with Jira later, field by field.

The record is built from `GET /rest/api/3/issue/{key}`: Jira's own answer after our write, not what we
sent. Only the *managed fields* are ever recorded or compared: `summary`, `description`, `parent` and
the custom fields configured for the issue type. Comments, labels, status, assignee and any field
added to Jira that is out of scope are not managed, so changing them can never look like drift.

Values are compared exactly (as canonical JSON), so a change of formatting counts as a change. When a
field has changed, both values are flattened to text on the spot to say whether the *words* changed or
only the formatting; that label is never stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from jwi.core.adf import adf_to_text, comparable
from jwi.core.store import BASELINE_EVENTS, SnapshotRecord, Store, canonical_json, value_hash

SYSTEM_FIELDS = ("summary", "description", "parent")

# What a comparison can say about one field
SAME, CHANGED, NOT_TRACKED = "same", "changed", "not tracked yet"
# What kind of change
WORDS, FORMATTING, VALUE = "words changed", "formatting only", "value changed"


def managed_field_ids(custom_field_ids: Mapping[str, str] | Iterable[str]) -> list[str]:
    """summary, description, parent, then the configured custom fields (given as ids, or as {yaml_key: id})."""
    custom = list(custom_field_ids.values()) if isinstance(custom_field_ids, Mapping) else list(custom_field_ids)
    return [*SYSTEM_FIELDS, *sorted(set(custom))]


def managed_values(issue: Mapping[str, Any], custom_field_ids: Mapping[str, str] | Iterable[str]) -> dict[str, Any]:
    """The managed fields of a `GET /issue/{key}` response: {field_id: value as Jira returned it}.

    `parent` is recorded as the parent's key. A managed field that Jira leaves out or returns empty is
    recorded as None, so a person filling it in later is seen as a change.
    """
    fields = issue.get("fields") or {}
    out: dict[str, Any] = {}
    for field_id in managed_field_ids(custom_field_ids):
        value = fields.get(field_id)
        if field_id == "parent":
            value = (value or {}).get("key") if isinstance(value, Mapping) else None
        out[field_id] = value
    return out


@dataclass(frozen=True)
class FieldChange:
    field_id: str
    status: str  # SAME, CHANGED or NOT_TRACKED
    before: Any = None  # what we recorded (None for NOT_TRACKED)
    after: Any = None  # what Jira holds now
    kind: str | None = None  # WORDS, FORMATTING or VALUE, for CHANGED

    @property
    def drifted(self) -> bool:
        return self.status == CHANGED


@dataclass(frozen=True)
class Comparison:
    baseline: SnapshotRecord | None
    fields: list[FieldChange]

    @property
    def has_baseline(self) -> bool:
        return self.baseline is not None

    @property
    def changes(self) -> list[FieldChange]:
        return [f for f in self.fields if f.drifted]

    @property
    def drifted(self) -> bool:
        return bool(self.changes)

    def get(self, field_id: str) -> FieldChange | None:
        return next((f for f in self.fields if f.field_id == field_id), None)


def _kind(before: Any, after: Any) -> str:
    """What sort of change is it?

    Only rich-text (ADF) fields have a difference between the words and their formatting: flatten both to
    text and see whether the words survived. A plain value (a summary, a short text field, a parent key)
    just changed value.
    """
    if not (isinstance(before, dict) or isinstance(after, dict)):
        return VALUE
    if isinstance(before, dict) and isinstance(after, dict):
        return FORMATTING if comparable(adf_to_text(before)) == comparable(adf_to_text(after)) else WORDS
    return WORDS  # an empty rich field was filled in, or emptied


def compare(baseline: SnapshotRecord | None, current: Mapping[str, Any], only: Iterable[str] | None = None) -> Comparison:
    """Compare Jira's current managed values with the baseline snapshot, field by field.

    `only` limits the comparison to those fields (the overwrite guard asks only about the fields it is
    about to overwrite). A field with no record in the baseline is NOT_TRACKED, which is not drift.
    """
    wanted = list(current) if only is None else [f for f in only if f in current]
    changes: list[FieldChange] = []
    for field_id in wanted:
        now = current[field_id]
        stored = baseline.fields.get(field_id) if baseline else None
        if stored is None:
            changes.append(FieldChange(field_id, NOT_TRACKED, None, now))
        elif stored.value_hash == value_hash(canonical_json(now)):
            changes.append(FieldChange(field_id, SAME, stored.value, now))
        else:
            changes.append(FieldChange(field_id, CHANGED, stored.value, now, _kind(stored.value, now)))
    return Comparison(baseline, changes)


# --------------------------------------------------------------------------- with the store
def record(store: Store, issue: Mapping[str, Any], custom_field_ids: Mapping[str, str] | Iterable[str], event: str) -> SnapshotRecord:
    """Record the issue's managed fields as Jira returned them. Call it right after a write, with a fresh GET."""
    return store.record_snapshot(issue["id"], issue["key"], event, managed_values(issue, custom_field_ids))


def check(store: Store, issue: Mapping[str, Any], custom_field_ids: Mapping[str, str] | Iterable[str],
          only: Iterable[str] | None = None) -> Comparison:
    """Compare Jira's current answer with what we last wrote to that issue. Records nothing.

    The baseline is the latest `created` or `updated` snapshot, never an `observed` one: an observed
    snapshot is a person's edit, and comparing against it would let the next write overwrite that edit.
    """
    baseline = store.latest_snapshot(issue["id"], events=BASELINE_EVENTS)
    return compare(baseline, managed_values(issue, custom_field_ids), only)


@dataclass(frozen=True)
class Guard:
    comparison: Comparison
    observed: SnapshotRecord | None  # the snapshot recorded because something had changed

    @property
    def blocked(self) -> bool:
        return self.comparison.drifted


def guard(store: Store, issue: Mapping[str, Any], custom_field_ids: Mapping[str, str] | Iterable[str],
          only: Iterable[str] | None = None) -> Guard:
    """The overwrite guard: has anyone changed the fields we are about to overwrite?

    If so, an `observed` snapshot of what Jira holds now is recorded first, so the history shows the
    person's edit instead of the next write quietly absorbing it, and the caller shows the difference
    and asks. Nothing is recorded when nothing changed. A missing baseline blocks nothing.
    """
    comparison = check(store, issue, custom_field_ids, only)
    if not comparison.drifted:
        return Guard(comparison, None)
    # Already on record? If the latest snapshot is an observation that matches Jira exactly, asking again
    # (a retry) must not add the same observation twice.
    latest = store.latest_snapshot(issue["id"])
    if latest is not None and latest.event == "observed" and not compare(latest, managed_values(issue, custom_field_ids)).drifted:
        return Guard(comparison, latest)
    return Guard(comparison, record(store, issue, custom_field_ids, "observed"))
