"""Creating Stories in Jira under an Epic, and the links between them.

A Story file set is the Stories of one Epic. Each Story names its parent: the Epic's real Jira key (the Mise
agent was given it in the exported Epic file), or a proposed Epic key that this database maps to a real one.

  gate (live, per target project, before any create)
    * the Story issue type accepts every configured field (the same live check the Epics use) and offers `parent`
    * the parent exists in Jira, is in this project, and is this project's Epic. "Epic" is decided by the issue
      type id, compared with the Epic type id read from THIS project's own create metadata; `hierarchyLevel`
      (1 for an Epic) is only a cross-check, and is skipped when Jira leaves it out
    * every dependency's link type exists (GET /issueLinkType)
  creating one Story
    1. its text is rendered with the keys already known; mentions of Stories that do not exist yet stay as
       proposed keys and are recorded as pending references
    2. Jira is asked for Stories with the same summary under the same parent (a lost database must not turn into
       a duplicate); if so, or if that search cannot run, nothing is created unless the operator insists
    3. POST /issue with `parent`. A failed create is never retried; Jira's own error text is shown as it is
    4. the key is registered, Jira's answer is recorded as the baseline ("created")
    5. its dependencies are queued, and every queued link whose two ends exist now is created
       (POST /issueLink, never retried, never duplicated)
    6. earlier Stories whose text was waiting for this one are updated, after the overwrite guard (as for Epics)
  "Create all remaining" does this in file order and stops at the first problem of any kind, including an answer
  that leaves it unclear whether the Story was made. Starting again relies on the duplicate check.

A registered Story that Jira no longer has (a person deleted it) is reported, never retried or recreated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import requests

from jwi.core import keys
from jwi.flows import snapshots
from jwi.flows.epic_flow import (
    EpicFlow,
    Gate,
    CreateResult,
    Prepared,
    _same_summary,
    check_gate,
    find_issues,
    gone_message,
    label_for,
)
from jwi.flows.intake import Story, StorySet
from jwi.access.jira_client import JiraClient, JiraError
from jwi.access.jira_payload import StoryFileError, fields_from
from jwi.core.store import Store, StoreError

STORY_TYPE = "Story"
EPIC_TYPE = "Epic"
EPIC_LEVEL = 1  # Jira's hierarchy level of an Epic

# The wording of Jira's standard link types, used to show a link in plain words when Jira has not been asked (the page's
# list reads only our database). When a flow has asked Jira (GET /issueLinkType), Jira's own wording is used instead.
# (inward wording, outward wording)
STANDARD_WORDS = {"Blocks": ("is blocked by", "blocks"), "Cloners": ("is cloned by", "clones"),
                  "Duplicate": ("is duplicated by", "duplicates"), "Relates": ("relates to", "relates to")}


def describe_link(link_type: str, dependent: str, dependency: str, words: dict | None = None) -> str:
    """A link in plain words, in the Mise spec's meaning: the story that "is blocked by" its dependency is the
    `inward_issue` of the file, and the dependency is the `outward_issue`. So "DROP-7 is blocked by DROP-6"."""
    inward = (words or STANDARD_WORDS).get(link_type, STANDARD_WORDS.get(link_type, (None, None)))[0]
    return f"{dependent} {inward or 'is linked (' + link_type + ') to'} {dependency}"


def link_body(link_type: str, dependent_key: str, dependency_key: str) -> dict:
    """The body of POST /issueLink for one dependency, from the file's meaning: `dependent_key` is the file's
    inward_issue (the story that "is blocked by" its dependency) and `dependency_key` its outward_issue.

    The two ends are swapped here, and only here (pending_link keeps the file's meaning). Jira's convention is the
    reverse of the Mise spec's wording: the issue sent as `inwardIssue` is the one that gets the OUTWARD wording
    ("blocks"). Found live (3b(c)): sending the dependent DROP-7 as `inwardIssue` and the dependency DROP-6 as
    `outwardIssue` made Jira show "DROP-7 blocks DROP-6" and "DROP-6 is blocked by DROP-7", the reverse of the spec.
    So the dependency goes in `inwardIssue` and the dependent in `outwardIssue`. Observed live for Blocks only;
    applied to every link type on the assumption that Jira treats all types the same way.
    """
    return {"type": {"name": link_type}, "inwardIssue": {"key": dependency_key}, "outwardIssue": {"key": dependent_key}}


# --------------------------------------------------------------------------- the gate
@dataclass
class StoryGate:
    ok: bool
    reasons: list[str]
    parent: dict | None = None  # key, id, summary, type, hierarchy_level of the parent Epic, when it could be read
    parent_gone: bool = False  # registered here, but Jira no longer has it
    parent_canonical: str | None = None
    link_types: list[str] = field(default_factory=list)  # the names Jira knows
    notes: list[str] = field(default_factory=list)
    result: dict | None = None


def parent_key_of(story: Story, store: Store) -> tuple[str | None, str | None]:
    """(the parent's Jira key, its canonical key when it was written as a proposed key). The key is None when the
    parent was written as a proposed key that has no issue yet."""
    if story.parent_jira_key:
        rec = store.issue_by_key(story.parent_jira_key)
        return story.parent_jira_key, rec.canonical if rec else None
    rec = store.issue(story.parent_token.canonical)
    return (rec.jira_key if rec else None), story.parent_token.canonical


def check_story_gate(client: JiraClient, store: Store, config: dict, project: str, sset: StorySet) -> StoryGate:
    """Ask Jira, now, whether this set of Stories can be created in `project`. Reads only."""
    base: Gate = check_gate(client, config, project, STORY_TYPE)
    reasons = list(base.reasons)
    notes: list[str] = []
    result = base.result
    projects = (result or {}).get("projects", {})
    story_entry = ((projects.get(project) or {}).get("issue_types") or {}).get(STORY_TYPE)
    epic_entry = ((projects.get(project) or {}).get("issue_types") or {}).get(EPIC_TYPE)
    if story_entry is not None and story_entry["parent_available"] is False:
        reasons.append(f"Jira does not offer `parent` when creating a Story in {project}, so a Story cannot be put under an Epic there.")
    if epic_entry is None:
        reasons.append(f"config.json lists no Epic issue type for {project}, so the parent's type cannot be checked. "
                       "Add Epic to that project in config.json.")

    gate = StoryGate(False, reasons, notes=notes, result=result)
    parent_key, canonical = parent_key_of(sset.stories[0], store)
    gate.parent_canonical = canonical
    if parent_key is None:
        reasons.append(f"The parent {sset.stories[0].parent} has not been created in Jira yet. Create that Epic on the Epics page first.")
    else:
        _check_parent(client, store, project, parent_key, canonical, epic_entry, gate)
    _check_link_types(client, sset, gate)
    gate.ok = not gate.reasons
    return gate


def _check_parent(client, store: Store, project: str, parent_key: str, canonical: str | None, epic_entry, gate: StoryGate) -> None:
    reasons = gate.reasons
    if parent_key.rsplit("-", 1)[0] != project:
        reasons.append(f"The parent {parent_key} is not in project {project}; a Story is created in the same project as its Epic.")
        return
    try:
        issue = client.get(f"/issue/{parent_key}", fields="summary,issuetype,project")
    except JiraError as exc:
        if exc.status == 404:
            rec = store.issue(canonical) if canonical else store.issue_by_key(parent_key)
            if rec:
                gate.parent_gone, gate.parent_canonical = True, rec.canonical
                reasons.append(gone_message(rec.proposed, rec.jira_key))
            else:
                reasons.append(f"The parent {parent_key} was not found, or is not visible to the writer account.")
        else:
            reasons.append(f"Could not read the parent {parent_key} from Jira: {exc}")
        return
    except requests.RequestException as exc:
        reasons.append(f"Could not reach Jira to read the parent {parent_key} ({exc.__class__.__name__}).")
        return
    fields = issue.get("fields") or {}
    itype = fields.get("issuetype") or {}
    level = itype.get("hierarchyLevel")
    gate.parent = {"key": parent_key, "id": str(issue.get("id")), "summary": fields.get("summary") or "",
                   "type": itype.get("name"), "hierarchy_level": level}
    epic_type_id = epic_entry["id"] if epic_entry else None
    if epic_type_id is None:
        return  # already reported above
    if str(itype.get("id")) != str(epic_type_id):
        reasons.append(f"The parent {parent_key} is a {itype.get('name') or 'different issue type'}, not an Epic of {project} "
                       f"(its issue type id is {itype.get('id')}; {project}'s Epic is {epic_type_id}).")
    elif level is None:
        gate.notes.append("Jira did not say the parent's hierarchy level, so the Epic check rests on its issue type id alone.")
    elif level != EPIC_LEVEL:
        reasons.append(f"The parent {parent_key} has the Epic issue type but hierarchy level {level}, not {EPIC_LEVEL}; "
                       "Jira would not accept it as a parent.")


def _check_link_types(client: JiraClient, sset: StorySet, gate: StoryGate) -> None:
    wanted = sorted({d.link_type for s in sset.stories for d in s.dependencies})
    if not wanted:
        return
    try:
        known = [t["name"] for t in client.get("/issueLinkType").get("issueLinkTypes", [])]
    except (JiraError, requests.RequestException) as exc:
        gate.notes.append(f"Could not read Jira's link types ({exc.__class__.__name__}), so {', '.join(wanted)} was not checked; "
                          "each link will be tried and any refusal shown.")
        return
    gate.link_types = known
    for name in wanted:
        if name not in known:
            gate.reasons.append(f"The link type '{name}' used by a dependency does not exist in Jira. It has: {', '.join(known) or 'none'}.")


# --------------------------------------------------------------------------- results
@dataclass
class LinkResult:
    link_type: str
    inward: str  # real keys, in the file's meaning: the story that "is blocked by" its dependency
    outward: str  # the dependency
    status: str  # created, exists, conflict (an existing link says the opposite; nothing was created) or failed
    message: str = ""
    text: str = ""  # in plain words, for example "DROP-7 is blocked by DROP-6"
    request: dict | None = None  # the body of POST /issueLink (with the ends swapped, see link_body)


@dataclass
class StoryCreate(CreateResult):
    links: list[LinkResult] = field(default_factory=list)
    duplicate_unchecked: bool = False  # the duplicate search could not run


@dataclass
class BatchResult:
    results: list[StoryCreate]
    stopped: str | None  # why it stopped, or None when every Story was created
    remaining: list[str]  # proposed keys not attempted because of the stop


# --------------------------------------------------------------------------- the flow
class StoryFlow(EpicFlow):
    """Stories reuse the Epic machinery: the field specs, the baseline snapshots, the overwrite guard and the
    "update the earlier ones when a later one appears" fix-ups."""

    def __init__(self, client: JiraClient, store: Store, config: dict, cache: dict, field_map: dict, project: str):
        super().__init__(client, store, config, cache, field_map, project, STORY_TYPE)
        self._words: dict | None = None  # Jira's own link wording, read once when needed

    def link_words(self, ask_jira: bool = True) -> dict:
        """{link type: (inward wording, outward wording)}: Jira's, once it has been asked; the standard wording otherwise."""
        if self._words is None and ask_jira:
            try:
                self._words = {t["name"]: (t["inward"], t["outward"]) for t in self.client.get("/issueLinkType").get("issueLinkTypes", [])}
            except (JiraError, requests.RequestException):
                self._words = {}
        return {**STANDARD_WORDS, **(self._words or {})}

    # ---- reading
    def status_of(self, story: Story, sset: StorySet | None = None) -> dict:
        rec = self.store.issue(story.canonical)
        if rec:
            waiting = self.store.pending_targets_of(story.canonical)
            return {"state": "created", "jira_key": rec.jira_key, "waiting_on": [label_for(t, sset) for t in waiting]}
        return {"state": "not_pushed", "jira_key": None, "waiting_on": []}

    def waiting(self, sset: StorySet | None = None) -> list[dict]:
        return [w for w in super().waiting(sset) if w["source"].startswith("story:")]

    def link_report(self, sset: StorySet | None = None) -> dict:
        """Links created, failed, and still waiting, for the end-of-set report."""
        mine = {s.canonical for s in sset.stories} if sset else None

        words = self.link_words(ask_jira=False)  # the page's list reads only our database

        def show(row: dict) -> dict:
            ends = [self.store.issue(row["inward"]), self.store.issue(row["outward"])]
            inward, outward = label_for(row["inward"], sset), label_for(row["outward"], sset)
            inward_key, outward_key = (ends[0].jira_key if ends[0] else None), (ends[1].jira_key if ends[1] else None)
            return {"id": row["id"], "link_type": row["link_type"], "message": row.get("message") or "",
                    "inward": inward, "outward": outward, "inward_key": inward_key, "outward_key": outward_key,
                    "text": describe_link(row["link_type"], inward_key or inward, outward_key or outward, words)}

        rows = [r for r in self.store.links() if r["inward"].startswith("story:") and (mine is None or r["inward"] in mine or r["outward"] in mine)]
        out = {"created": [], "failed": [], "ready": [], "waiting": []}
        ready_ids = {r.id for r in self.store.ready_links()}
        for row in rows:
            if row["status"] == "created":
                out["created"].append(show(row))
            elif row["status"] == "failed":
                out["failed"].append(show(row))
            elif row["id"] in ready_ids:
                out["ready"].append(show(row))
            else:
                out["waiting"].append(show(row))
        return out

    # ---- preparing (the preview; reads Jira, changes nothing)
    def prepare(self, story: Story, sset: StorySet | None = None, check_duplicates: bool = True) -> Prepared:
        prep = Prepared(story.canonical, story.label, "ready", warnings=list(story.warnings))
        rec = self.store.issue(story.canonical)
        if rec:
            prep.status, prep.jira_key = "created", rec.jira_key
            prep.problems.append(f"{story.proposed} was already created as {rec.jira_key}.")
            return prep
        parent_key, _ = parent_key_of(story, self.store)
        if parent_key is None:
            prep.status = "blocked"
            prep.problems.append(f"The parent {story.parent} has not been created in Jira yet.")
            return prep
        rendered = keys.render_value({s.yaml_key: story.data.get(s.yaml_key) for s in self.specs}, self.store.key_map())
        try:
            fields, report, _ = fields_from(rendered, self.specs)
        except StoryFileError as exc:
            prep.status = "blocked"
            prep.problems.append(str(exc))
            return prep
        prep.report = report
        prep.body = {"fields": {"project": {"key": self.project}, "issuetype": {"id": self.issue_type_id},
                                "parent": {"key": parent_key}, **fields}}
        key_map = self.store.key_map()
        prep.pending = [c for c in keys.references(rendered) if c not in key_map]
        if check_duplicates:
            # The duplicate search comes only after the parent is known to exist: a search under a parent that is not
            # there returns nothing, which cannot be told apart from "no duplicates".
            problem = self._parent_problem(parent_key)
            if problem:
                prep.status = "blocked"
                prep.problems.append(problem)
                return prep
            try:
                registered = {i.jira_key for i in self.store.issues()}
                summary = str(rendered.get("summary") or "")
                prep.duplicates = [i for i in find_issues(self.client, self.project, self.issue_type_id, parent=parent_key)
                                   if i["key"] not in registered and _same_summary(i["summary"], summary)]
            except (JiraError, requests.RequestException) as exc:
                prep.status = "duplicate_unchecked"
                prep.problems.append("The search for a Story with the same summary could not run "
                                     f"({exc if isinstance(exc, JiraError) else exc.__class__.__name__}), so a duplicate cannot be ruled out.")
        for source in self.store.pending_sources_for(story.canonical):
            rec_source = self.store.issue(source)
            prep.fixups.append({"source": source, "label": label_for(source, sset), "jira_key": rec_source.jira_key if rec_source else None})
        words = self.link_words()
        for d in story.dependencies:
            ends = [self.store.issue(d.inward_token.canonical), self.store.issue(d.outward_token.canonical)]
            both = all(ends) or d.inward_token.canonical == story.canonical or d.outward_token.canonical == story.canonical
            prep.links.append(describe_link(d.link_type, ends[0].jira_key if ends[0] else d.inward, ends[1].jira_key if ends[1] else d.outward, words)
                              + ("" if all(ends) else " (created when both Stories exist)"))
        return prep

    def refused(self, story: Story, reasons: list[str]) -> Prepared:
        """What prepare returns while the live gate refuses: the gate's refusal and a `blocked` status, never `ready`,
        never a request body. (A Story this app already created still says so.)"""
        rec = self.store.issue(story.canonical)
        if rec:
            prep = Prepared(story.canonical, story.label, "created", rec.jira_key, warnings=list(story.warnings))
            prep.problems.append(f"{story.proposed} was already created as {rec.jira_key}.")
            return prep
        return Prepared(story.canonical, story.label, "blocked", problems=list(reasons), warnings=list(story.warnings))

    def _parent_problem(self, parent_key: str) -> str | None:
        """Why the parent cannot be used right now, or None when Jira has it. Reads one issue."""
        try:
            self.client.get(f"/issue/{parent_key}", fields="summary")
            return None
        except JiraError as exc:
            if exc.status == 404:
                rec = self.store.issue_by_key(parent_key)
                return gone_message(rec.proposed, rec.jira_key) if rec else                     f"The parent {parent_key} was not found, or is not visible to the writer account."
            return f"Could not read the parent {parent_key} from Jira: {exc}"
        except requests.RequestException as exc:
            return f"Could not reach Jira to read the parent {parent_key} ({exc.__class__.__name__})."

    # ---- creating
    def create(self, story: Story, sset: StorySet, allow_duplicate: bool = False) -> StoryCreate:
        prep = self.prepare(story, sset)
        unchecked = prep.status == "duplicate_unchecked"
        if prep.status not in ("ready", "duplicate_unchecked"):
            return StoryCreate(prep.status, prep.label, prep.jira_key, message=" ".join(prep.problems))
        if unchecked and not allow_duplicate:
            return StoryCreate("duplicate_unchecked", prep.label, message=" ".join(prep.problems) + " Nothing was created.",
                               duplicate_unchecked=True)
        if prep.duplicates and not allow_duplicate:
            return StoryCreate("duplicate", prep.label, duplicates=prep.duplicates,
                               message="A Story with this summary already exists under this Epic. Nothing was created.")
        try:
            made = self.client.post("/issue", prep.body)
        except JiraError as exc:  # Jira's own words, as they are
            return StoryCreate("failed", prep.label, message=f"Jira answered {exc.status}: {exc.detail}", maybe_created=exc.status >= 500)
        except requests.RequestException as exc:
            return StoryCreate("failed", prep.label, maybe_created=True,
                               message=f"Could not get an answer from Jira ({exc.__class__.__name__}).")

        result = StoryCreate("created", prep.label, made["key"], str(made["id"]), pending=prep.pending, warnings=list(prep.warnings))
        try:
            self.store.register_issue(story.canonical, story.proposed, self.issue_type, self.project, made["key"], made["id"])
        except StoreError as exc:  # created in Jira but not recorded: say so loudly
            result.warnings.append(f"Created as {made['key']}, but it could not be recorded: {exc}")
            return result
        try:
            snapshots.record(self.store, self._read_issue(made["key"]), self.custom_ids, "created")
        except (JiraError, requests.RequestException) as exc:
            result.warnings.append(f"Created as {made['key']}, but its baseline could not be recorded ({exc.__class__.__name__}). "
                                   "Later updates to it will ask before writing.")
        for target in prep.pending:
            self.store.add_pending_ref(story.canonical, target)
        for dep in story.dependencies:
            self.store.add_pending_link(dep.link_type, dep.inward_token.canonical, dep.outward_token.canonical)
        result.links = self.make_links()
        result.fixups = self.update_references(sset, targets=[story.canonical])
        return result

    def create_all(self, sset: StorySet) -> BatchResult:
        """Create every Story that does not exist yet, in file order. Stops at the first one that is not created,
        for any reason (a refusal, a duplicate, an answer that leaves it unclear whether it was made)."""
        results: list[StoryCreate] = []
        todo = [s for s in sset.stories if self.store.issue(s.canonical) is None]
        for n, story in enumerate(todo):
            result = self.create(story, sset)
            results.append(result)
            if result.status != "created":
                why = f"{story.proposed}: " + (result.message or result.status)
                if result.maybe_created:
                    why += " Jira may have created it anyway; check Jira, then start again (the duplicate check will find it)."
                return BatchResult(results, why, [s.proposed for s in todo[n + 1:]])
        return BatchResult(results, None, [])

    # ---- links
    def link_requests(self) -> list[dict]:
        """The links that would be created now, each with the exact body of its POST /issueLink. Reads only our database."""
        words = self.link_words(ask_jira=False)
        out = []
        for link in self.store.ready_links():
            if link.inward.startswith("story:"):
                out.append({"id": link.id, "link_type": link.link_type, "dependent": link.inward_key, "dependency": link.outward_key,
                            "text": describe_link(link.link_type, link.inward_key, link.outward_key, words),
                            "body": link_body(link.link_type, link.inward_key, link.outward_key)})
        return out

    def make_links(self) -> list[LinkResult]:
        """Create every queued link whose two Stories exist now. Never retried by itself, never made twice."""
        out: list[LinkResult] = []
        words = self.link_words()
        for link in self.store.ready_links():
            if not link.inward.startswith("story:"):
                continue
            body = link_body(link.link_type, link.inward_key, link.outward_key)
            ref = dict(link_type=link.link_type, inward=link.inward_key, outward=link.outward_key,
                       text=describe_link(link.link_type, link.inward_key, link.outward_key, words), request=body)
            try:
                state = self._existing_link(link.inward_key, link.outward_key, link.link_type, words)
            except (JiraError, requests.RequestException) as exc:
                out.append(self._link_failed(link.id, ref, f"Could not check the existing links ({exc.__class__.__name__}); nothing was created."))
                continue
            if state == "same":
                self.store.mark_link(link.id, "created", "Already linked in Jira; nothing was created.")
                out.append(LinkResult(status="exists", message="Already linked in Jira.", **ref))
                continue
            if state == "reverse":
                outward = words.get(link.link_type, ("", ""))[1]
                message = (f"{link.inward_key} already {outward} {link.outward_key}; this file says the opposite "
                           f"({ref['text']}). Nothing was created and nothing was removed.")
                self.store.mark_link(link.id, "failed", message)
                out.append(LinkResult(status="conflict", message=message, **ref))
                continue
            try:
                self.client.post("/issueLink", body)
            except JiraError as exc:
                out.append(self._link_failed(link.id, ref, f"Jira answered {exc.status}: {exc.detail}"))
                continue
            except requests.RequestException as exc:
                out.append(self._link_failed(link.id, ref, f"Could not get an answer from Jira ({exc.__class__.__name__}); it may exist."))
                continue
            self.store.mark_link(link.id, "created")
            out.append(LinkResult(status="created", **ref))
        return out

    def _link_failed(self, link_id: int, ref: dict, message: str) -> LinkResult:
        self.store.mark_link(link_id, "failed", message)
        return LinkResult(status="failed", message=message, **ref)

    def _existing_link(self, dependent_key: str, dependency_key: str, link_type: str, words: dict) -> str:
        """What Jira already has between the two Stories for this link type: "none", "same" (the file's meaning: the
        dependent "is blocked by" its dependency) or "reverse" (the opposite). Read from the dependent's own links: an entry
        that carries `inwardIssue` is shown there with the inward wording ("is blocked by"), one that carries
        `outwardIssue` with the outward wording ("blocks").

        A type with no direction (its inward and outward wording are the same, like Relates) has no "reverse": a link
        either way is the link.
        """
        inward_word, outward_word = words.get(link_type, (None, None))
        directional = not (inward_word and inward_word == outward_word)
        found = "none"
        issue = self.client.get(f"/issue/{dependent_key}", fields="issuelinks")
        for entry in (issue.get("fields") or {}).get("issuelinks") or []:
            if (entry.get("type") or {}).get("name") != link_type:
                continue
            if "inwardIssue" in entry and entry["inwardIssue"].get("key") == dependency_key:
                return "same"
            if "outwardIssue" in entry and entry["outwardIssue"].get("key") == dependency_key:
                found = "reverse" if directional else "same"
        if found == "same":
            return "same"
        return found

    def retry_failed_links(self) -> list[LinkResult]:
        """A person's explicit choice: queue the failed links again, then create the ready ones."""
        for row in self.store.links("failed"):
            if row["inward"].startswith("story:"):
                self.store.mark_link(row["id"], "pending")
        return self.make_links()
