"""Proposed keys: finding them in text, recognising them, and swapping in the real Jira keys.

The Epic Generation prompt and the Mise (Story Prep) agent cannot know Jira's keys, so they write
*proposed* keys, and every one of them must be replaced by the real key once the issue exists:

    Epic     @@Epic-03@@          (older files: PROJ-Epic-03)
    Story    @@Story-03-01@@      (older files: PROJ-Story-03-01)      03 = the Epic's number, 01 = the story

The formats are defined in ONE place, FORMATS below. To change a format, change it there (and in the
two agent prompts); nothing else in the app knows what a proposed key looks like.

A key is identified by what it means, not how it is spelled: `@@Epic-3@@`, `@@Epic-03@@` and
`PROJ-Epic-03` are all Epic 3, so a key map built from one file resolves references in another.
Matching is on whole tokens only, so Epic 1 is never found inside Epic 17.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterator

EPIC = "epic"
STORY = "story"


@dataclass(frozen=True)
class KeyFormat:
    name: str
    epic: re.Pattern
    story: re.Pattern


def _legacy(pattern: str) -> re.Pattern:
    # No word character or hyphen on either side, so PROJ-Epic-1 cannot match inside PROJ-Epic-17.
    return re.compile(rf"(?<![\w-]){pattern}(?![\w-])")


# THE one place that says what a proposed key looks like. Group "e" is the Epic number, "n" the story number.
FORMATS: tuple[KeyFormat, ...] = (
    KeyFormat("current",
              epic=re.compile(r"@@Epic-(?P<e>\d+)@@"),
              story=re.compile(r"@@Story-(?P<e>\d+)-(?P<n>\d+)@@")),
    KeyFormat("legacy",
              epic=_legacy(r"PROJ-Epic-(?P<e>\d+)"),
              story=_legacy(r"PROJ-Story-(?P<e>\d+)-(?P<n>\d+)")),
)


@dataclass(frozen=True)
class KeyToken:
    """One proposed key found in text."""

    kind: str  # "epic" or "story"
    numbers: tuple[int, ...]  # (epic,) or (epic, story)
    text: str  # exactly as written

    @property
    def canonical(self) -> str:
        """The same for every spelling of the same key: 'epic:3' or 'story:3:1'."""
        return ":".join([self.kind, *(str(n) for n in self.numbers)])

    @property
    def epic_number(self) -> int:
        return self.numbers[0]


def canonical(kind: str, *numbers: int) -> str:
    return ":".join([kind, *(str(n) for n in numbers)])


def _scan(text: str) -> Iterator[tuple[int, int, KeyToken]]:
    """Every proposed key in the text, in order, as (start, end, token)."""
    found: list[tuple[int, int, KeyToken]] = []
    for fmt in FORMATS:
        for m in fmt.epic.finditer(text):
            found.append((m.start(), m.end(), KeyToken(EPIC, (int(m["e"]),), m.group(0))))
        for m in fmt.story.finditer(text):
            found.append((m.start(), m.end(), KeyToken(STORY, (int(m["e"]), int(m["n"])), m.group(0))))
    found.sort(key=lambda item: item[0])
    last_end = -1
    for start, end, token in found:
        if start >= last_end:  # a token inside another one is not a separate key
            yield start, end, token
            last_end = end


def find_tokens(text: str) -> list[KeyToken]:
    """Every proposed key in the text, in order, repeats included."""
    return [token for _, _, token in _scan(text or "")]


def parse_key(value: Any) -> KeyToken | None:
    """The proposed key that `value` is, exactly, or None. Surrounding whitespace is ignored."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    matches = list(_scan(text))
    if len(matches) == 1 and matches[0][0] == 0 and matches[0][1] == len(text):
        return matches[0][2]
    return None


def render(text: str, key_map: dict[str, str]) -> str:
    """Replace every proposed key that has a real key in `key_map` ({canonical: real key}); leave the rest."""
    if not isinstance(text, str) or not text:
        return text
    out, pos = [], 0
    for start, end, token in _scan(text):
        real = key_map.get(token.canonical)
        if real:
            out += [text[pos:start], real]
            pos = end
    out.append(text[pos:])
    return "".join(out)


def mask(text: str, placeholder: str = "⟦key⟧") -> str:
    """The text with every proposed key replaced by one placeholder, so two texts can be compared
    without caring which issue a mention points at."""
    if not isinstance(text, str) or not text:
        return text
    out, pos = [], 0
    for start, end, _ in _scan(text):
        out += [text[pos:start], placeholder]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def render_value(value: Any, key_map: dict[str, str]) -> Any:
    """render() through nested mappings and lists. Anything that is not text is returned unchanged."""
    if isinstance(value, str):
        return render(value, key_map)
    if isinstance(value, dict):
        return {k: render_value(v, key_map) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(v, key_map) for v in value]
    return value


def references(value: Any) -> list[str]:
    """The canonical keys mentioned anywhere in the value, in first-seen order and without repeats."""
    seen: dict[str, None] = {}

    def walk(v: Any) -> None:
        if isinstance(v, str):
            for token in find_tokens(v):
                seen.setdefault(token.canonical)
        elif isinstance(v, dict):
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)

    walk(value)
    return list(seen)


def unresolved(value: Any, key_map: dict[str, str] | None = None) -> list[str]:
    """The proposed keys, as written, that still have no real key in `key_map`. Each is listed once."""
    key_map = key_map or {}
    left: dict[str, None] = {}

    def walk(v: Any) -> None:
        if isinstance(v, str):
            for token in find_tokens(v):
                if token.canonical not in key_map:
                    left.setdefault(token.text)
        elif isinstance(v, dict):
            for item in v.values():
                walk(item)
        elif isinstance(v, list):
            for item in v:
                walk(item)

    walk(value)
    return list(left)
