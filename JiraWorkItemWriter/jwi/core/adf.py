"""Plain text to Atlassian Document Format (ADF), and back.

Jira REST API v3 takes ADF for rich-text fields (description, comments and the
multi-line custom fields). ADF text nodes are literal, so characters that wiki
markup would interpret (_ * { } |) need no escaping.

Field formats (the "format" key of a field in config.json):
  text               blank-line separated paragraphs; a single newline is a hard break
  gherkin            one code block tagged "gherkin"; whitespace is kept exactly
  markdown           one code block tagged "markdown"; the source is kept character for
                     character, so it can be copied back out verbatim
  markdown-rendered  Markdown tables become real Jira tables and the rest becomes
                     paragraphs; see "What markdown-rendered covers" below

What markdown-rendered covers: pipe tables (header row, separator row, body rows;
`\\|` for a literal pipe; `<br>` for a line break inside a cell) and, inside table
cells and paragraphs, `code` and **bold**. Everything else, including headings,
lists and underscores, is kept as literal text. Use `markdown` when the exact
source matters.

adf_to_text flattens the ADF Jira returns, so what we wrote can be compared with
what Jira stored without depending on how Jira normalises the JSON.
"""

from __future__ import annotations

import re
from typing import Any

TEXT = "text"
GHERKIN = "gherkin"
MARKDOWN = "markdown"
MARKDOWN_RENDERED = "markdown-rendered"
FORMATS = (TEXT, GHERKIN, MARKDOWN, MARKDOWN_RENDERED)

# Older names, kept for callers that think in layouts rather than field formats.
PARAGRAPHS = "paragraphs"
CODEBLOCK = "codeblock"
LAYOUTS = (PARAGRAPHS, CODEBLOCK)


def _clean(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip("\n").rstrip()


def _doc(content: list[dict]) -> dict:
    return {"version": 1, "type": "doc", "content": content}


# --------------------------------------------------------------------------- inline
_INLINE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`|<br\s*/?>)", re.IGNORECASE)


def _inline(text: str) -> list[dict]:
    """Text with `code`, **bold** and <br> turned into ADF inline nodes. Everything else is literal."""
    nodes: list[dict] = []
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            nodes.append({"type": "text", "text": part[2:-2], "marks": [{"type": "strong"}]})
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            nodes.append({"type": "text", "text": part[1:-1], "marks": [{"type": "code"}]})
        elif re.fullmatch(r"<br\s*/?>", part, re.IGNORECASE):
            nodes.append({"type": "hardBreak"})
        else:
            nodes.append({"type": "text", "text": part})
    return nodes


# --------------------------------------------------------------------------- blocks
def _paragraph(block: str, inline: bool = False) -> dict:
    content: list[dict] = []
    for line in block.split("\n"):
        if not line.strip():
            continue
        if content:
            content.append({"type": "hardBreak"})
        content.extend(_inline(line.rstrip()) if inline else [{"type": "text", "text": line.rstrip()}])
    return {"type": "paragraph", "content": content}


def _paragraphs(text: str, inline: bool = False) -> list[dict]:
    blocks = [b for b in re.split(r"\n[ \t]*\n", text) if b.strip()]
    return [_paragraph(b, inline) for b in blocks]


def _code_block(text: str, language: str | None) -> dict:
    block: dict = {"type": "codeBlock", "content": [{"type": "text", "text": text}]}
    if language:
        block["attrs"] = {"language": language}
    return block


# --------------------------------------------------------------------------- markdown tables
_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells = re.split(r"(?<!\\)\|", line)
    return [c.strip().replace("\\|", "|") for c in cells]


def _is_table_start(lines: list[str], i: int) -> bool:
    return (
        i + 1 < len(lines)
        and "|" in lines[i]
        and _SEPARATOR.match(lines[i + 1]) is not None
        and "-" in lines[i + 1]
        and "|" in lines[i + 1]
    )


def _table(header: list[str], rows: list[list[str]]) -> dict:
    width = len(header)

    def cell(kind: str, text: str) -> dict:
        return {"type": kind, "attrs": {}, "content": [{"type": "paragraph", "content": _inline(text)}]}

    body = []
    for row in rows:
        row = (row + [""] * width)[:width]  # pad short rows, drop extra cells
        body.append({"type": "tableRow", "content": [cell("tableCell", c) for c in row]})
    head = {"type": "tableRow", "content": [cell("tableHeader", c) for c in header]}
    return {"type": "table", "attrs": {"isNumberColumnEnabled": False, "layout": "default"}, "content": [head] + body}


def _markdown_rendered(text: str) -> list[dict]:
    lines = text.split("\n")
    blocks: list[dict] = []
    prose: list[str] = []

    def flush():
        if prose:
            blocks.extend(_paragraphs("\n".join(prose), inline=True))
            prose.clear()

    i = 0
    while i < len(lines):
        if _is_table_start(lines, i):
            flush()
            header, rows = _split_row(lines[i]), []
            i += 2
            while i < len(lines) and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_row(lines[i]))
                i += 1
            blocks.append(_table(header, rows))
        else:
            prose.append(lines[i])
            i += 1
    flush()
    return blocks


# --------------------------------------------------------------------------- public
def field_to_adf(text: str, fmt: str = TEXT) -> dict:
    """Build the ADF document for a multi-line field of the given format. Empty text gives an empty document."""
    if fmt not in FORMATS:
        raise ValueError(f"Unknown field format '{fmt}'. Use one of: {', '.join(FORMATS)}.")
    text = _clean(text or "")
    if not text.strip():
        return _doc([])
    if fmt == GHERKIN:
        return _doc([_code_block(text, "gherkin")])
    if fmt == MARKDOWN:
        return _doc([_code_block(text, "markdown")])
    if fmt == MARKDOWN_RENDERED:
        return _doc(_markdown_rendered(text))
    return _doc(_paragraphs(text))


def text_to_adf(text: str, layout: str = PARAGRAPHS) -> dict:
    """Layout-based entry point: 'paragraphs' or 'codeblock' (an untagged code block)."""
    if layout not in LAYOUTS:
        raise ValueError(f"Unknown ADF layout '{layout}'.")
    text = _clean(text or "")
    if not text.strip():
        return _doc([])
    if layout == CODEBLOCK:
        return _doc([_code_block(text, None)])
    return _doc(_paragraphs(text))


# --------------------------------------------------------------------------- back to text
def _flatten(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    children = node.get("content") or []
    if kind in ("bulletList", "orderedList", "table"):
        return "\n".join(_flatten(c) for c in children)
    if kind in ("doc", "blockquote", "panel"):
        return "\n\n".join(t for t in (_flatten(c) for c in children) if t)
    if kind == "tableRow":
        return " | ".join(_flatten(c) for c in children)
    return "".join(_flatten(c) for c in children)


def adf_to_text(adf: Any) -> str:
    """Flatten an ADF document (or a plain string, for single-line fields) to text.

    Table rows come out as 'cell | cell', one row per line.
    """
    return _flatten(adf).strip("\n")


def comparable(text: str) -> str:
    """Normalise text for comparing what we sent with what Jira returned."""
    lines = [ln.rstrip() for ln in _clean(text or "").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def find_nodes(adf: Any, kind: str) -> list[dict]:
    """Every node of the given type, anywhere in the document (used by tests and the overwrite guard)."""
    found: list[dict] = []
    if isinstance(adf, dict):
        if adf.get("type") == kind:
            found.append(adf)
        for child in adf.get("content") or []:
            found.extend(find_nodes(child, kind))
    return found
