"""Reading Epic files and Story files into records, with every check that does not need Jira.

Epic files (from the Epic Generation prompt, or exported by this app) come in three shapes:
    epics:            a mapping with an `epics:` list
    - key: ...        a list of Epic mappings (what samples/proj-epic-01.yaml is)
    key: ...          a single, bare Epic mapping (one exported Epic)
An Epic's `key` is a proposed key (@@Epic-03@@). An exported Epic instead carries the real Jira key in
`key`, with the proposed one kept in `proposed_key` (and the issue id in `jira_id`).

Story files (from the Mise agent) have everything under `jira_fields:`. Its `parent` is the Epic's key:
the real Jira key when the Mise agent was given the exported Epic, or a proposed Epic key.

Problems that make a file unusable are raised together as one IntakeError. Things worth knowing but
not fatal are kept as warnings on the records.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from jwi.core import keys
from jwi.access.jira_payload import ISSUE_KEY_RE, StoryFileError, load_yaml
from jwi.core.keys import KeyToken

EPIC_TEXT_FIELDS = ("summary", "description", "phase", "document_section_reference", "relative_complexity_note")
EPIC_FIELDS = ("key", "proposed_key", "jira_id", *EPIC_TEXT_FIELDS)
# Expected from the Epic Generation prompt. Missing ones are warnings: the Epic is still created, with those fields empty.
EPIC_EXPECTED = ("description", "phase", "document_section_reference", "relative_complexity_note")

STORY_TEXT_FIELDS = ("summary", "description", "acceptance_criteria", "technical_architectural_guardrails",
                     "unit_integration_test_specifications", "implementation_prompt")
STORY_FIELDS = ("key", "parent", "dependencies", *STORY_TEXT_FIELDS)
STORY_EXPECTED = ("description", "acceptance_criteria", "technical_architectural_guardrails",
                  "unit_integration_test_specifications", "implementation_prompt")
STORY_SUMMARY_LIMIT = 30  # the Mise spec keeps titles short so branch names stay clean


class IntakeError(StoryFileError):
    """A file cannot be used. The message lists every problem found."""


def _problems(title: str, problems: list[str]) -> IntakeError:
    return IntakeError(title + ":\n  - " + "\n  - ".join(problems))


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


# --------------------------------------------------------------------------- level detection
def detect_level(text: str) -> str | None:
    """'epic' or 'story' by the shape of the file, or None when it is neither. YAML errors are raised."""
    data = load_yaml(text)
    if isinstance(data, dict) and "jira_fields" in data:
        return "story"
    if isinstance(data, dict) and "key" in data:
        token = keys.parse_key(data["key"])
        return "story" if token and token.kind == keys.STORY else "epic"  # a flat story is still a story
    if isinstance(data, list) or (isinstance(data, dict) and ("epics" in data or "proposed_key" in data)):
        return "epic"
    return None


# --------------------------------------------------------------------------- epics
@dataclass
class Epic:
    index: int  # position in the file, from 0
    proposed: str  # the proposed key as written, e.g. @@Epic-01@@
    token: KeyToken
    jira_key: str | None  # set when the file is an export of an Epic already created
    jira_id: str | None
    data: dict  # the whole mapping, in file order
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return str(self.data.get("summary") or "").strip()

    @property
    def canonical(self) -> str:
        return self.token.canonical

    @property
    def label(self) -> str:
        return f'{self.proposed} "{self.summary[:50]}"' if self.summary else self.proposed


@dataclass
class EpicFile:
    shape: str  # "epics", "list" or "single"
    epics: list[Epic]
    warnings: list[str] = field(default_factory=list)

    def all_warnings(self) -> list[str]:
        out = list(self.warnings)
        for epic in self.epics:
            out += [f"{epic.label}: {w}" for w in epic.warnings]
        return out


def _epic_items(data: Any) -> tuple[str, list]:
    if isinstance(data, dict) and "jira_fields" in data:
        raise IntakeError("This is a story file (it has jira_fields), not an Epic file. "
                          "Switch to Story level, or choose a file with the Epics.")
    if isinstance(data, dict) and "epics" in data:
        if not isinstance(data["epics"], list):
            raise IntakeError("`epics:` must be a list of Epics, one `- key: ...` entry each.")
        return "epics", data["epics"]
    if isinstance(data, list):
        return "list", data
    if isinstance(data, dict) and ("key" in data or "proposed_key" in data):
        return "single", [data]
    raise IntakeError("An Epic file must be an `epics:` list, a list of Epics, or a single Epic with a `key`. "
                      "This file is none of those.")


def _read_epic(index: int, item: Any, problems: list[str]) -> Epic | None:
    where = f"Epic {index + 1}"
    if not isinstance(item, dict):
        problems.append(f"{where}: must be a mapping of fields (key, summary, description, ...)")
        return None
    summary = str(item.get("summary") or "").strip()
    if summary:
        where += f' "{summary[:40]}"'
    found: list[str] = []

    key, proposed_key = item.get("key"), item.get("proposed_key")
    key_token, proposed_token = keys.parse_key(key), keys.parse_key(proposed_key)
    token = proposed_text = jira_key = None
    if _blank(key) and _blank(proposed_key):
        found.append("has no key. Every Epic needs one, such as @@Epic-01@@")
    elif key_token:
        token, proposed_text = key_token, str(key).strip()
        if not _blank(proposed_key) and (proposed_token is None or proposed_token.canonical != key_token.canonical):
            found.append(f"has the key {key_token.text} but a different proposed_key {proposed_key!r}")
    elif isinstance(key, str) and ISSUE_KEY_RE.match(key.strip()):
        if proposed_token:
            token, proposed_text, jira_key = proposed_token, str(proposed_key).strip(), key.strip()
        else:
            found.append(f"has the Jira key {key.strip()} but no proposed_key, so it cannot be matched to the Epic list")
    else:
        found.append(f"key {key!r} is not a proposed Epic key such as @@Epic-01@@ (or PROJ-Epic-01)")
    if token is not None and token.kind != keys.EPIC:
        found.append(f"key {token.text} is a Story key, not an Epic key")
        token = None

    if not summary:
        found.append("has no summary")
    for name in EPIC_TEXT_FIELDS:
        if not _blank(item.get(name)) and not isinstance(item[name], str):
            found.append(f"{name} must be text; put it in quotes (it is {type(item[name]).__name__})")
    if found:
        problems += [f"{where}: {message}" for message in found]
        return None

    warnings = [f"{name} is missing, so that field is left empty in Jira" for name in EPIC_EXPECTED if _blank(item.get(name))]
    unknown = [k for k in item if k not in EPIC_FIELDS]
    if unknown:
        warnings.append("these keys are not used and will be ignored: " + ", ".join(map(str, unknown)))
    jira_id = item.get("jira_id")
    if not _blank(jira_id) and not str(jira_id).strip().isdigit():
        warnings.append(f"jira_id {jira_id!r} is not a number")
    return Epic(index, proposed_text, token, jira_key, None if _blank(jira_id) else str(jira_id).strip(), dict(item), warnings)


def parse_epics(text: str) -> EpicFile:
    """Read an Epic file (any of the three shapes) and check it. Raises IntakeError listing every problem."""
    shape, items = _epic_items(load_yaml(text))
    if not items:
        raise IntakeError("The file has no Epics in it.")
    problems: list[str] = []
    epics = [e for e in (_read_epic(i, item, problems) for i, item in enumerate(items)) if e is not None]
    seen: dict[str, Epic] = {}
    for epic in epics:
        if epic.canonical in seen:
            problems.append(f"{epic.label} uses the same key as {seen[epic.canonical].label}; each Epic needs its own")
        seen.setdefault(epic.canonical, epic)
    if problems:
        raise _problems("This Epic file has problems", problems)

    warnings: list[str] = []
    if len(epics) > 1:
        numbers = [e.token.epic_number for e in epics]
        if numbers != list(range(1, len(epics) + 1)):
            warnings.append("The Epic keys are not numbered 01 to "
                            f"{len(epics):02d} in order; the Epic Generation prompt asks for that")
        for epic in epics:  # a typo in a cross-reference is easy to miss: check every one points at an Epic in the file
            for ref in keys.references({k: v for k, v in epic.data.items() if k not in ("key", "proposed_key")}):
                if ref not in seen:
                    token = next(t for t in keys.find_tokens(str(epic.data)) if t.canonical == ref)
                    epic.warnings.append(f"refers to {token.text}, which is not in this file")
    return EpicFile(shape, epics, warnings)


# --------------------------------------------------------------------------- stories
@dataclass
class Dependency:
    link_type: str
    inward: str
    outward: str
    inward_token: KeyToken
    outward_token: KeyToken


@dataclass
class Story:
    proposed: str
    token: KeyToken
    parent: str  # as written: a real Jira key, or a proposed Epic key
    parent_token: KeyToken | None  # set when the parent is a proposed key
    parent_jira_key: str | None  # set when the parent is a real Jira key
    data: dict
    dependencies: list[Dependency]
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return str(self.data.get("summary") or "").strip()

    @property
    def canonical(self) -> str:
        return self.token.canonical

    @property
    def epic_number(self) -> int:
        return self.token.epic_number

    @property
    def parent_id(self) -> str:
        """What identifies the parent, however it was written: its canonical key or its Jira key."""
        return self.parent_token.canonical if self.parent_token else str(self.parent_jira_key)

    @property
    def label(self) -> str:
        return f'{self.proposed} "{self.summary[:50]}"' if self.summary else self.proposed


def _read_dependencies(story_token: KeyToken, raw: Any, found: list[str], warnings: list[str]) -> list[Dependency]:
    if raw is None:
        warnings.append("dependencies is missing; the Mise spec asks for `dependencies: []` when there are none")
        return []
    if not isinstance(raw, list):
        found.append("dependencies must be a list (use [] for none)")
        return []
    out: list[Dependency] = []
    for n, entry in enumerate(raw, 1):
        here = f"dependency {n}"
        if not isinstance(entry, dict):
            found.append(f"{here} must be a mapping with link_type, inward_issue and outward_issue")
            continue
        missing = [k for k in ("link_type", "inward_issue", "outward_issue") if _blank(entry.get(k))]
        if missing:
            found.append(f"{here} is missing {', '.join(missing)}")
            continue
        ends = []
        for side in ("inward_issue", "outward_issue"):
            token = keys.parse_key(entry[side])
            if token is None or token.kind != keys.STORY:
                found.append(f"{here}: {side} {entry[side]!r} is not a proposed Story key; dependencies may only cite "
                             "stories of the same Epic by their proposed keys")
            elif token.epic_number != story_token.epic_number:
                found.append(f"{here}: {side} {token.text} belongs to Epic {token.epic_number}, not Epic "
                             f"{story_token.epic_number}; dependencies stay inside one Epic")
            ends.append(token)
        if None in ends or any(t is None or t.kind != keys.STORY or t.epic_number != story_token.epic_number for t in ends):
            continue
        if story_token.canonical not in (ends[0].canonical, ends[1].canonical):
            warnings.append(f"{here} ({ends[0].text} / {ends[1].text}) does not involve this story")
        out.append(Dependency(str(entry["link_type"]).strip(), str(entry["inward_issue"]).strip(),
                              str(entry["outward_issue"]).strip(), ends[0], ends[1]))
    return out


def parse_story_file(text: str) -> Story:
    """Read one story file (everything under `jira_fields:`) and check it. Raises IntakeError listing every problem."""
    data = load_yaml(text)
    if isinstance(data, list) or (isinstance(data, dict) and "epics" in data):
        raise IntakeError("This looks like an Epic file, not a story file. Switch to Epic level, or choose a story file "
                          "(its fields are under jira_fields:).")
    if not isinstance(data, dict):
        raise IntakeError("A story file must be a YAML mapping with a jira_fields key.")
    if "jira_fields" not in data:
        hint = " Its fields look like they are missing the jira_fields: heading." if "key" in data and "summary" in data else ""
        raise IntakeError("A story file needs its fields under jira_fields:." + hint)
    item = data["jira_fields"]
    if not isinstance(item, dict):
        raise IntakeError("jira_fields must be a mapping of field names to values.")

    found: list[str] = []
    warnings: list[str] = []
    token = keys.parse_key(item.get("key"))
    if _blank(item.get("key")):
        found.append("has no key. Every story needs one, such as @@Story-03-01@@")
    elif token is None or token.kind != keys.STORY:
        found.append(f"key {item.get('key')!r} is not a proposed Story key such as @@Story-03-01@@ (or PROJ-Story-03-01)")
        token = None

    parent = item.get("parent")
    parent_token = parent_key = None
    if _blank(parent):
        found.append("has no parent. Every story needs its Epic's key (the real Jira key, or a proposed Epic key)")
    elif isinstance(parent, str) and ISSUE_KEY_RE.match(parent.strip()):
        parent_key = parent.strip()
    else:
        parent_token = keys.parse_key(parent)
        if parent_token is None or parent_token.kind != keys.EPIC:
            found.append(f"parent {parent!r} is neither a Jira key such as TRASH-12 nor a proposed Epic key such as @@Epic-03@@")
            parent_token = None
        elif token is not None and parent_token.epic_number != token.epic_number:
            found.append(f"parent {parent_token.text} is Epic {parent_token.epic_number}, but the key {token.text} "
                         f"says this story belongs to Epic {token.epic_number}")

    if _blank(item.get("summary")):
        found.append("has no summary")
    elif len(str(item["summary"]).strip()) > STORY_SUMMARY_LIMIT:
        warnings.append(f"summary is longer than {STORY_SUMMARY_LIMIT} characters, which makes clumsy branch names")
    for name in STORY_TEXT_FIELDS:
        if not _blank(item.get(name)) and not isinstance(item[name], str):
            found.append(f"{name} must be text (use a | block for several lines); it is {type(item[name]).__name__}")

    deps = _read_dependencies(token, item.get("dependencies"), found, warnings) if token is not None else []
    if found:
        label = str(item.get("key") or "Story")
        raise _problems(f"The story file {label} has problems", found)

    warnings += [f"{name} is missing, so that field is left empty in Jira" for name in STORY_EXPECTED if _blank(item.get(name))]
    unknown = [k for k in item if k not in STORY_FIELDS]
    if unknown:
        warnings.append("these keys are not used and will be ignored: " + ", ".join(map(str, unknown)))
    return Story(str(item["key"]).strip(), token, str(parent).strip(), parent_token, parent_key, dict(item), deps, warnings)


def check_story_set(stories: list[Story]) -> list[str]:
    """Checks across the story files of one Epic. Raises IntakeError on a conflict; returns warnings."""
    problems: list[str] = []
    seen: dict[str, Story] = {}
    for story in stories:
        if story.canonical in seen:
            problems.append(f"{story.label} has the same key as {seen[story.canonical].label}")
        seen.setdefault(story.canonical, story)
    epics = {s.epic_number for s in stories}
    if len(epics) > 1:
        problems.append("these stories belong to different Epics (" + ", ".join(f"Epic {n}" for n in sorted(epics))
                        + "); process one Epic's stories at a time")
    parents = {s.parent_id for s in stories}
    if len(parents) > 1:
        problems.append("these stories name different parents (" + ", ".join(sorted(parents)) + ")")
    if problems:
        raise _problems("These story files conflict", problems)

    warnings = []
    for story in stories:
        for dep in story.dependencies:
            for end in (dep.inward_token, dep.outward_token):
                if end.canonical not in seen:
                    warnings.append(f"{story.label} depends on {end.text}, which is not among these files; "
                                    "that link will wait until the story exists")
    return warnings


@dataclass
class StorySet:
    """The story files of one Epic, read together."""
    stories: list[Story]
    warnings: list[str] = field(default_factory=list)  # about the set; each Story also has its own

    @property
    def parent_id(self) -> str:
        return self.stories[0].parent_id

    def all_warnings(self) -> list[str]:
        out = list(self.warnings)
        for story in self.stories:
            out += [f"{story.label}: {w}" for w in story.warnings]
        return out


def parse_story_set(files: list[tuple[str, str]]) -> StorySet:
    """Read one or many story files (name, text) as the set for one Epic. Raises IntakeError listing every problem,
    with the file name beside each."""
    if not files:
        raise IntakeError("Choose one or more story files.")
    stories: list[Story] = []
    problems: list[str] = []
    for name, text in files:
        try:
            stories.append(parse_story_file(text))
        except StoryFileError as exc:
            problems.append(f"{name}: " + " ".join(str(exc).split()))
    if problems:
        raise _problems("These story files have problems", problems)
    return StorySet(stories, check_story_set(stories))
