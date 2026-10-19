"""The app's memory: which proposed keys became which Jira issues, what is waiting on what, and what
Jira held for each issue after every write.

One SQLite file (git-ignored), no ORM. Every operation runs in its own transaction, and several can
be grouped with `Store.tx()`. Nothing here is ever deleted or overwritten except a pending item's
status: a record of what happened is the point.

Tables
  issue_map        proposed key (canonical) -> the Jira issue created for it
  pending_ref      text of one issue that mentions a proposed key whose issue does not exist yet
  pending_link     a link between two issues, waiting until both exist
  snapshot         one record per write (or observation) of an issue: uid, issue id, key, when, why
  snapshot_field   one record per managed field in a snapshot: its value exactly as Jira returned it, and its hash

Keys are stored in the canonical form from keys.py ('epic:3', 'story:3:1'), so `@@Epic-03@@` and
`PROJ-Epic-03` are the same row.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

SCHEMA_VERSION = 1
EVENTS = ("created", "updated", "observed", "adopted")
# The baselines are what we wrote ("created", "updated") or accepted as our starting point ("adopted").
# "observed" is what a person did, and must never become the thing a later write is compared with.
BASELINE_EVENTS = ("created", "updated", "adopted")
POLICIES = ("formatting", "diverged")
LINK_STATUSES = ("pending", "created", "failed")

SCHEMA = """
CREATE TABLE issue_map (
    canonical   TEXT PRIMARY KEY,
    proposed    TEXT NOT NULL,
    issue_type  TEXT NOT NULL,
    project     TEXT NOT NULL,
    jira_key    TEXT NOT NULL UNIQUE,
    jira_id     TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    upload_id   TEXT NOT NULL
);
CREATE TABLE pending_ref (
    source      TEXT NOT NULL,
    target      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'resolved')),
    created_at  TEXT NOT NULL,
    resolved_at TEXT,
    PRIMARY KEY (source, target)
);
CREATE INDEX pending_ref_target ON pending_ref (target, status);
CREATE TABLE pending_link (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    link_type   TEXT NOT NULL,
    inward      TEXT NOT NULL,
    outward     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'created', 'failed')),
    message     TEXT,
    created_at  TEXT NOT NULL,
    done_at     TEXT,
    UNIQUE (link_type, inward, outward)
);
CREATE TABLE snapshot (
    uid         TEXT PRIMARY KEY,
    issue_id    TEXT NOT NULL,
    issue_key   TEXT NOT NULL,
    entry_date  TEXT NOT NULL,
    event       TEXT NOT NULL CHECK (event IN ('created', 'updated', 'observed', 'adopted')),
    UNIQUE (issue_id, entry_date)
);
CREATE TABLE snapshot_field (
    uid         TEXT NOT NULL REFERENCES snapshot (uid) ON DELETE CASCADE,
    field_id    TEXT NOT NULL,
    field_value TEXT NOT NULL,
    value_hash  TEXT NOT NULL,
    PRIMARY KEY (uid, field_id)
);
CREATE TABLE adopted_field (
    issue_id    TEXT NOT NULL,
    field_id    TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('formatting', 'diverged')),
    noted_at    TEXT NOT NULL,
    PRIMARY KEY (issue_id, field_id)
);
CREATE TABLE declined_match (
    canonical   TEXT NOT NULL,
    issue_id    TEXT NOT NULL,
    issue_key   TEXT NOT NULL,
    noted_at    TEXT NOT NULL,
    PRIMARY KEY (canonical, issue_id)
);
"""


class StoreError(Exception):
    """The store refused an operation, with a message that says why."""


class AlreadyRegistered(StoreError):
    """A proposed key already has a different Jira issue."""


# --------------------------------------------------------------------------- values
def canonical_json(value: Any) -> str:
    """One stable text for any JSON value: sorted keys, no extra whitespace, no ASCII escaping."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def value_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    """Fixed-width UTC text, so comparing the text compares the time."""
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


# --------------------------------------------------------------------------- records
@dataclass(frozen=True)
class IssueRecord:
    canonical: str
    proposed: str
    issue_type: str
    project: str
    jira_key: str
    jira_id: str
    created_at: str
    upload_id: str


@dataclass(frozen=True)
class ReadyLink:
    id: int
    link_type: str
    inward: str
    outward: str
    inward_key: str
    outward_key: str


@dataclass(frozen=True)
class StoredField:
    value_text: str  # canonical JSON
    value_hash: str

    @property
    def value(self) -> Any:
        return json.loads(self.value_text)


@dataclass(frozen=True)
class SnapshotRecord:
    uid: str
    issue_id: str
    issue_key: str
    entry_date: str
    event: str
    fields: dict[str, StoredField] = field(default_factory=dict)


# --------------------------------------------------------------------------- operations (inside one transaction)
class Ops:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], datetime]):
        self._c = conn
        self._clock = clock

    def _now(self) -> str:
        return _stamp(self._clock())

    # ---- issue map
    @staticmethod
    def _issue(row: sqlite3.Row | None) -> IssueRecord | None:
        return None if row is None else IssueRecord(**dict(row))

    def register_issue(self, canonical: str, proposed: str, issue_type: str, project: str,
                       jira_key: str, jira_id: str | int, upload_id: str | None = None) -> IssueRecord:
        """Record that a proposed key became a Jira issue. Registering the same pair again changes nothing;
        registering a proposed key that already has a different issue, or an issue that already has a
        different proposed key, is refused (that is how a duplicate would show up)."""
        jira_id = str(jira_id)
        existing = self.issue(canonical)
        if existing:
            if (existing.jira_key, existing.jira_id) == (jira_key, jira_id):
                return existing
            raise AlreadyRegistered(f"{proposed} is already registered as {existing.jira_key}; "
                                    f"refusing to register it as {jira_key}.")
        try:
            self._c.execute(
                "INSERT INTO issue_map (canonical, proposed, issue_type, project, jira_key, jira_id, created_at, upload_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (canonical, proposed, issue_type, project, jira_key, jira_id, self._now(), upload_id or str(uuid.uuid4())))
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"{jira_key} (id {jira_id}) is already registered for a different proposed key.") from exc
        return self.issue(canonical)

    def issue(self, canonical: str) -> IssueRecord | None:
        return self._issue(self._c.execute("SELECT * FROM issue_map WHERE canonical = ?", (canonical,)).fetchone())

    def issue_by_key(self, jira_key: str) -> IssueRecord | None:
        return self._issue(self._c.execute("SELECT * FROM issue_map WHERE jira_key = ?", (jira_key,)).fetchone())

    def issues(self) -> list[IssueRecord]:
        return [self._issue(r) for r in self._c.execute("SELECT * FROM issue_map ORDER BY created_at, canonical")]

    def unregister_issue(self, canonical: str) -> dict:
        """Forget that `canonical` was created (a person deleted it in Jira). Changes only this database.

        Removes the issue_map row, so the proposed key is free again. Its snapshot history is kept (it is keyed by
        Jira's issue id, which never comes back). References its own text was waiting on are dropped; text of other
        issues that was already rewritten with its real key is queued again, so it is rewritten when the issue exists
        again. Links that were still pending keep waiting; links already created are history and stay.
        """
        rec = self.issue(canonical)
        if rec is None:
            raise StoreError(f"{canonical} is not registered here, so there is nothing to forget.")
        dropped = self._c.execute("DELETE FROM pending_ref WHERE source = ?", (canonical,)).rowcount
        requeued = self._c.execute(
            "UPDATE pending_ref SET status = 'pending', resolved_at = NULL WHERE target = ? AND status = 'resolved' "
            "AND source IN (SELECT canonical FROM issue_map)", (canonical,)).rowcount
        waiting = self._c.execute("SELECT COUNT(*) FROM pending_link WHERE status = 'pending' AND (inward = ? OR outward = ?)",
                                  (canonical, canonical)).fetchone()[0]
        self._c.execute("DELETE FROM issue_map WHERE canonical = ?", (canonical,))
        return {"canonical": canonical, "jira_key": rec.jira_key, "jira_id": rec.jira_id, "dropped_references": dropped,
                "requeued_references": requeued, "links_still_waiting": waiting}

    def key_map(self) -> dict[str, str]:
        """{canonical proposed key: real Jira key}, ready for keys.render()."""
        return {r["canonical"]: r["jira_key"] for r in self._c.execute("SELECT canonical, jira_key FROM issue_map")}

    # ---- pending references (an issue's text mentions a key that has no issue yet)
    def add_pending_ref(self, source: str, target: str) -> bool:
        """True if newly recorded. A reference already recorded (pending or resolved) is left as it is."""
        cur = self._c.execute("INSERT OR IGNORE INTO pending_ref (source, target, created_at) VALUES (?, ?, ?)",
                              (source, target, self._now()))
        return cur.rowcount == 1

    def pending_sources_for(self, target: str) -> list[str]:
        """Issues whose text is waiting for `target` to exist, so they can be updated when it does."""
        return [r["source"] for r in self._c.execute(
            "SELECT source FROM pending_ref WHERE target = ? AND status = 'pending' ORDER BY source", (target,))]

    def pending_targets_of(self, source: str) -> list[str]:
        """Keys that `source`'s text mentions which still have no issue."""
        return [r["target"] for r in self._c.execute(
            "SELECT target FROM pending_ref WHERE source = ? AND status = 'pending' ORDER BY target", (source,))]

    def resolve_pending_ref(self, source: str, target: str) -> bool:
        cur = self._c.execute("UPDATE pending_ref SET status = 'resolved', resolved_at = ? "
                              "WHERE source = ? AND target = ? AND status = 'pending'", (self._now(), source, target))
        return cur.rowcount == 1

    def pending_refs(self) -> list[tuple[str, str]]:
        return [(r["source"], r["target"]) for r in self._c.execute(
            "SELECT source, target FROM pending_ref WHERE status = 'pending' ORDER BY source, target")]

    # ---- pending links (a link waits until both ends exist)
    def add_pending_link(self, link_type: str, inward: str, outward: str) -> int:
        """The id of the link record; recording the same link twice returns the first record."""
        self._c.execute("INSERT OR IGNORE INTO pending_link (link_type, inward, outward, created_at) VALUES (?, ?, ?, ?)",
                        (link_type, inward, outward, self._now()))
        return self._c.execute("SELECT id FROM pending_link WHERE link_type = ? AND inward = ? AND outward = ?",
                               (link_type, inward, outward)).fetchone()["id"]

    def ready_links(self) -> list[ReadyLink]:
        """Pending links whose two issues both exist now, with their real keys."""
        rows = self._c.execute(
            "SELECT l.id, l.link_type, l.inward, l.outward, i.jira_key AS inward_key, o.jira_key AS outward_key "
            "FROM pending_link l JOIN issue_map i ON i.canonical = l.inward JOIN issue_map o ON o.canonical = l.outward "
            "WHERE l.status = 'pending' ORDER BY l.id")
        return [ReadyLink(**dict(r)) for r in rows]

    def waiting_links(self) -> list[dict]:
        """Pending links that cannot be created yet because an end has no issue."""
        rows = self._c.execute(
            "SELECT l.id, l.link_type, l.inward, l.outward FROM pending_link l WHERE l.status = 'pending' AND "
            "(l.inward NOT IN (SELECT canonical FROM issue_map) OR l.outward NOT IN (SELECT canonical FROM issue_map)) ORDER BY l.id")
        return [dict(r) for r in rows]

    def mark_link(self, link_id: int, status: str, message: str | None = None) -> None:
        if status not in LINK_STATUSES:
            raise StoreError(f"Unknown link status {status!r}.")
        cur = self._c.execute("UPDATE pending_link SET status = ?, message = ?, done_at = ? WHERE id = ?",
                              (status, message, None if status == "pending" else self._now(), link_id))
        if cur.rowcount != 1:
            raise StoreError(f"There is no link with id {link_id}.")

    def links(self, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM pending_link", ()
        if status:
            sql, args = sql + " WHERE status = ?", (status,)
        return [dict(r) for r in self._c.execute(sql + " ORDER BY id", args)]

    # ---- how an adopted issue differs from the file (so later updates know what to leave alone)
    def set_field_policy(self, issue_id: str | int, field_id: str, kind: str) -> None:
        """`formatting`: a person's formatting stays, key swaps are applied to Jira's own text.
        `diverged`: a person's different value stays; the field is never written."""
        if kind not in POLICIES:
            raise StoreError(f"Unknown field policy {kind!r}; use one of {', '.join(POLICIES)}.")
        self._c.execute("INSERT OR REPLACE INTO adopted_field (issue_id, field_id, kind, noted_at) VALUES (?, ?, ?, ?)",
                        (str(issue_id), field_id, kind, self._now()))

    def field_policies(self, issue_id: str | int) -> dict[str, str]:
        return {r["field_id"]: r["kind"] for r in self._c.execute(
            "SELECT field_id, kind FROM adopted_field WHERE issue_id = ?", (str(issue_id),))}

    def clear_field_policy(self, issue_id: str | int, field_id: str) -> None:
        self._c.execute("DELETE FROM adopted_field WHERE issue_id = ? AND field_id = ?", (str(issue_id), field_id))

    # ---- "never match this one": an Epic in the file is not the Jira issue that looks like it
    def decline_match(self, canonical: str, issue_id: str | int, issue_key: str) -> bool:
        """True if newly recorded. There is deliberately no undo operation: ask the person first."""
        cur = self._c.execute("INSERT OR IGNORE INTO declined_match (canonical, issue_id, issue_key, noted_at) VALUES (?, ?, ?, ?)",
                              (canonical, str(issue_id), issue_key, self._now()))
        return cur.rowcount == 1

    def declined_issue_ids(self, canonical: str) -> set[str]:
        return {r["issue_id"] for r in self._c.execute("SELECT issue_id FROM declined_match WHERE canonical = ?", (canonical,))}

    # ---- snapshots
    def record_snapshot(self, issue_id: str | int, issue_key: str, event: str, fields: Mapping[str, Any]) -> SnapshotRecord:
        """Record what Jira holds for the managed fields of one issue. Never replaces an earlier snapshot.

        `fields` is {field_id: value as Jira returned it}; a field that is empty in Jira is passed as None
        and recorded as null (it is not skipped).
        """
        if event not in EVENTS:
            raise StoreError(f"Unknown snapshot event {event!r}; use one of {', '.join(EVENTS)}.")
        issue_id = str(issue_id)
        when = self._clock().astimezone(timezone.utc)
        last = self._c.execute("SELECT MAX(entry_date) AS d FROM snapshot WHERE issue_id = ?", (issue_id,)).fetchone()["d"]
        if last and _stamp(when) <= last:  # same instant or a clock that went backwards: still strictly later
            when = datetime.fromisoformat(last) + timedelta(microseconds=1)
        uid = str(uuid.uuid4())
        self._c.execute("INSERT INTO snapshot (uid, issue_id, issue_key, entry_date, event) VALUES (?, ?, ?, ?, ?)",
                        (uid, issue_id, issue_key, _stamp(when), event))
        rows = []
        for field_id, value in fields.items():
            text = canonical_json(value)
            rows.append((uid, field_id, text, value_hash(text)))
        self._c.executemany("INSERT INTO snapshot_field (uid, field_id, field_value, value_hash) VALUES (?, ?, ?, ?)", rows)
        return self.snapshot(uid)

    def _snapshot(self, row: sqlite3.Row | None) -> SnapshotRecord | None:
        if row is None:
            return None
        fields = {r["field_id"]: StoredField(r["field_value"], r["value_hash"]) for r in self._c.execute(
            "SELECT field_id, field_value, value_hash FROM snapshot_field WHERE uid = ? ORDER BY field_id", (row["uid"],))}
        return SnapshotRecord(row["uid"], row["issue_id"], row["issue_key"], row["entry_date"], row["event"], fields)

    def snapshot(self, uid: str) -> SnapshotRecord | None:
        return self._snapshot(self._c.execute("SELECT * FROM snapshot WHERE uid = ?", (uid,)).fetchone())

    def latest_snapshot(self, issue_id: str | int, events: tuple[str, ...] | None = None) -> SnapshotRecord | None:
        """The most recent snapshot of this issue, of any event, or only of the given events.

        The baseline for detecting a person's edits is the latest snapshot of our own writes,
        `latest_snapshot(id, events=BASELINE_EVENTS)`: an `observed` snapshot records what a person
        did, and must never become the thing a later write is compared with.
        """
        sql, args = "SELECT * FROM snapshot WHERE issue_id = ?", [str(issue_id)]
        if events:
            sql += f" AND event IN ({', '.join('?' * len(events))})"
            args += list(events)
        return self._snapshot(self._c.execute(sql + " ORDER BY entry_date DESC LIMIT 1", args).fetchone())

    def snapshot_history(self, issue_id: str | int) -> list[SnapshotRecord]:
        """Every snapshot of this issue, oldest first."""
        return [self._snapshot(r) for r in self._c.execute(
            "SELECT * FROM snapshot WHERE issue_id = ? ORDER BY entry_date", (str(issue_id),))]


# --------------------------------------------------------------------------- the store
class Store:
    """The SQLite file. `store.some_operation(...)` runs one operation in its own transaction;
    `with store.tx() as t:` groups several operations so they all happen or none do."""

    def __init__(self, path: str | Path, clock: Callable[[], datetime] = utc_now):
        self.path = Path(path)
        self._clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._prepare()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)  # we manage transactions ourselves
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _connect(self) -> sqlite3.Connection:
        """A connection to a database that has its tables. If the file has been deleted (or emptied) since
        the app started, a fresh one is built first; what was in it is gone, but nothing fails."""
        if not self.path.exists() or self.path.stat().st_size == 0:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._prepare()
        return self._open()

    def _prepare(self) -> None:
        conn = self._open()
        try:
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise StoreError(f"{self.path.name} was made by a newer version of this app (schema {version}); "
                                 f"this one understands up to {SCHEMA_VERSION}.")
            if version == 0:
                for statement in SCHEMA.split(";"):  # no statement contains a semicolon
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    @contextmanager
    def tx(self) -> Iterator[Ops]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield Ops(conn, self._clock)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def __getattr__(self, name: str):
        """Every public Ops operation, run in its own transaction."""
        if name.startswith("_") or not callable(getattr(Ops, name, None)):
            raise AttributeError(name)

        def run(*args, **kwargs):
            with self.tx() as t:
                return getattr(t, name)(*args, **kwargs)

        run.__name__ = name
        return run

    @property
    def schema_version(self) -> int:
        conn = self._connect()
        try:
            return conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()

    def counts(self) -> dict[str, int]:
        """How many rows each table holds (for the self-check)."""
        conn = self._connect()
        try:
            return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                    for t in ("issue_map", "pending_ref", "pending_link", "snapshot", "snapshot_field")}
        finally:
            conn.close()
