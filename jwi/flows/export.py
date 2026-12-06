"""Export the Epics that exist in Jira as files for the Mise agent.

One bare Epic block per Epic (`TRASH-12.epic.yaml`): `key` is the real Jira key, `proposed_key` is what the
Epic Generation file called it, and every mention of another Epic that has a real key is swapped for it.
A combined `epics.resolved.yaml` holds the same Epics as one `epics:` list. The text comes from the Epics
file, with keys swapped; Jira is not read. Epics that do not exist yet are not exported and are listed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from jwi.core import keys
from jwi.flows.intake import EpicFile
from jwi.core.store import Store

OUTPUT_DIR = "output"
EPICS_DIR = "epics"
COMBINED_NAME = "epics.resolved.yaml"
_SAFE_KEY = re.compile(r"^[A-Z][A-Z0-9]+-\d+$")
IDENTITY = ("key", "proposed_key", "jira_id")


class _Dumper(yaml.SafeDumper):
    """Multi-line text is written as a `|` block so the long Epic text stays readable."""

    def ignore_aliases(self, data):  # never write &id001 anchors
        return True


def _str(dumper, value):
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    # PyYAML falls back to a quoted string when a block cannot hold the text exactly (e.g. trailing spaces).
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style="|" if "\n" in value else None)


_Dumper.add_representer(str, _str)


def dump(data) -> str:
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=10_000, default_flow_style=False)


@dataclass
class ExportedFile:
    name: str  # file name only, e.g. TRASH-12.epic.yaml
    text: str
    jira_key: str | None = None
    proposed: str | None = None
    unresolved: list[str] = field(default_factory=list)  # proposed keys still in the text, as written


@dataclass
class Export:
    files: list[ExportedFile]
    combined: ExportedFile | None
    not_created: list[str]  # proposed keys of Epics in the file that have no Jira issue yet
    written: list[str] = field(default_factory=list)


def epic_block(epic, record, key_map: dict[str, str]) -> dict:
    """The Epic as a mapping: identity first, then its own fields in the order the file had them."""
    block = {"key": record.jira_key, "proposed_key": epic.proposed, "jira_id": record.jira_id}
    rest = {k: v for k, v in epic.data.items() if k not in IDENTITY}
    block.update(keys.render_value(rest, key_map))
    return block


def build(file: EpicFile, store: Store) -> Export:
    key_map = store.key_map()
    blocks, files, missing = [], [], []
    for epic in file.epics:
        record = store.issue(epic.canonical)
        if record is None:
            missing.append(epic.proposed)
            continue
        if not _SAFE_KEY.match(record.jira_key):
            raise ValueError(f"Not a usable file name: {record.jira_key!r}")
        block = epic_block(epic, record, key_map)
        blocks.append(block)
        files.append(ExportedFile(f"{record.jira_key}.epic.yaml", dump(block), record.jira_key, epic.proposed,
                                  keys.unresolved({k: v for k, v in block.items() if k not in IDENTITY}, key_map)))
    combined = ExportedFile(COMBINED_NAME, dump({"epics": blocks})) if blocks else None
    return Export(files, combined, missing)


def write(export: Export, base_dir: Path) -> list[str]:
    """Write the files under `<base_dir>/output/`; returns the paths written, relative to `base_dir`."""
    out = Path(base_dir) / OUTPUT_DIR
    (out / EPICS_DIR).mkdir(parents=True, exist_ok=True)
    written = []
    for f in export.files:
        path = out / EPICS_DIR / f.name
        path.write_text(f.text, encoding="utf-8", newline="\n")
        written.append(path.relative_to(base_dir).as_posix())
    if export.combined:
        path = out / export.combined.name
        path.write_text(export.combined.text, encoding="utf-8", newline="\n")
        written.append(path.relative_to(base_dir).as_posix())
    export.written = written
    return written
