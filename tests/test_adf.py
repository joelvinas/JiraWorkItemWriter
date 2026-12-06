"""ADF conversion. No network."""

import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jwi.core.adf import (  # noqa: E402
    CODEBLOCK,
    FORMATS,
    PARAGRAPHS,
    adf_to_text,
    comparable,
    field_to_adf,
    find_nodes,
    text_to_adf,
)

EPIC_TEXT = yaml.safe_load((ROOT / "samples" / "proj-epic-01.yaml").read_text(encoding="utf-8"))[0]["description"]

TABLE = "| # | Scenario | Test |\n|---|---|---|\n| 1 | Null key | assert dropped |"


class Paragraphs(unittest.TestCase):
    def test_document_shape(self):
        doc = text_to_adf("one")
        self.assertEqual(doc, {"version": 1, "type": "doc",
                               "content": [{"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]})

    def test_blank_lines_split_paragraphs_and_newlines_become_hard_breaks(self):
        doc = text_to_adf("a\nb\n\nc")
        first, second = doc["content"]
        self.assertEqual([n["type"] for n in first["content"]], ["text", "hardBreak", "text"])
        self.assertEqual(second["content"], [{"type": "text", "text": "c"}])

    def test_wiki_markup_characters_stay_literal(self):
        text = "schema_object and *not bold* with {{braces}} and {noformat} | pipes"
        (para,) = text_to_adf(text)["content"]
        self.assertEqual(para["content"], [{"type": "text", "text": text}])  # no marks, no escaping

    def test_leading_indentation_is_kept(self):
        (para,) = text_to_adf("  indented")["content"]
        self.assertEqual(para["content"][0]["text"], "  indented")

    def test_crlf_and_surrounding_blank_lines_are_normalised(self):
        self.assertEqual(adf_to_text(text_to_adf("\r\na\r\nb\r\n\r\n")), "a\nb")

    def test_no_empty_text_nodes(self):
        def texts(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    yield node["text"]
                for child in node.get("content", []):
                    yield from texts(child)
        self.assertTrue(all(t for t in texts(text_to_adf("a\n   \nb\n\n\n\n  \nc"))))

    def test_empty_text_gives_an_empty_document(self):
        for empty in ("", "   ", "\n\n", None):
            self.assertEqual(text_to_adf(empty)["content"], [])

    def test_unknown_layout_is_refused(self):
        with self.assertRaises(ValueError):
            text_to_adf("x", "wiki")


class CodeBlock(unittest.TestCase):
    def test_whole_text_is_one_code_block(self):
        doc = text_to_adf(TABLE, CODEBLOCK)
        (block,) = doc["content"]
        self.assertEqual(block["type"], "codeBlock")
        self.assertEqual(block["content"], [{"type": "text", "text": TABLE}])

    def test_blank_lines_and_indentation_survive(self):
        text = "Feature: x\n\n  Scenario: y\n    Given z"
        self.assertEqual(adf_to_text(text_to_adf(text, CODEBLOCK)), text)


class RoundTrip(unittest.TestCase):
    def test_real_epic_description_round_trips(self):
        for layout in (PARAGRAPHS, CODEBLOCK):
            back = adf_to_text(text_to_adf(EPIC_TEXT, layout))
            self.assertEqual(comparable(back), comparable(EPIC_TEXT), layout)

    def test_epic_text_keeps_its_proposed_keys_intact(self):
        self.assertIn("PROJ-Epic-17", adf_to_text(text_to_adf(EPIC_TEXT)))

    def test_plain_strings_pass_through_for_single_line_fields(self):
        self.assertEqual(adf_to_text("Phase 1"), "Phase 1")


class FlattenWhatJiraReturns(unittest.TestCase):
    def test_marks_and_lists_and_extra_attributes_are_tolerated(self):
        doc = {"version": 1, "type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "bold", "marks": [{"type": "strong"}]},
                                              {"type": "text", "text": " plain"}]},
            {"type": "bulletList", "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "a"}]}]},
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "b"}]}]}]},
            {"type": "codeBlock", "attrs": {"language": "text"}, "content": [{"type": "text", "text": "x = 1"}]},
        ]}
        self.assertEqual(adf_to_text(doc), "bold plain\n\na\nb\n\nx = 1")

    def test_missing_or_odd_input_is_empty_text(self):
        for odd in (None, 5, [], {}):
            self.assertEqual(adf_to_text(odd), "")


class Comparable(unittest.TestCase):
    def test_ignores_trailing_spaces_line_endings_and_extra_blank_lines(self):
        self.assertEqual(comparable("a  \r\n\r\n\r\n\r\nb\n"), comparable("a\n\nb"))

    def test_still_notices_real_differences(self):
        self.assertNotEqual(comparable("a b"), comparable("a  b"))


SPEC_TABLE = """\
| # | Scenario Mapped | Level | Test Case |
|---|---|---|---|
| 1 | Null key is dropped | Unit + PySpark job | Row with null `complaint_id` is **absent** from output |
| 2 | Unexpected value flagged | Integration + Postgres | `pending_value` has one row per distinct value, count = 3 |
| 3 | Pipe in a cell | Unit | Value `a\\|b` is kept |"""


def table_of(doc):
    (table,) = find_nodes(doc, "table")
    return table


class FieldFormats(unittest.TestCase):
    def test_gherkin_and_markdown_are_tagged_code_blocks_with_exact_text(self):
        for fmt in ("gherkin", "markdown"):
            (block,) = field_to_adf(SPEC_TABLE, fmt)["content"]
            self.assertEqual(block["type"], "codeBlock")
            self.assertEqual(block["attrs"], {"language": fmt})
            self.assertEqual(block["content"], [{"type": "text", "text": SPEC_TABLE}])

    def test_markdown_format_keeps_a_table_as_raw_text_not_a_grid(self):
        doc = field_to_adf(SPEC_TABLE, "markdown")
        self.assertEqual(find_nodes(doc, "table"), [])
        self.assertEqual(adf_to_text(doc), SPEC_TABLE)

    def test_text_format_is_paragraphs(self):
        self.assertEqual(field_to_adf("a\n\nb", "text"), text_to_adf("a\n\nb"))

    def test_unknown_format_is_refused_and_names_the_choices(self):
        with self.assertRaises(ValueError) as cm:
            field_to_adf("x", "html")
        self.assertIn("markdown-rendered", str(cm.exception))

    def test_empty_text_gives_an_empty_document_in_every_format(self):
        for fmt in FORMATS:
            self.assertEqual(field_to_adf("  \n", fmt)["content"], [], fmt)


class MarkdownRendered(unittest.TestCase):
    def test_a_pipe_table_becomes_a_real_table(self):
        doc = field_to_adf(SPEC_TABLE, "markdown-rendered")
        self.assertEqual([n["type"] for n in doc["content"]], ["table"])
        table = table_of(doc)
        rows = table["content"]
        self.assertEqual(len(rows), 4)  # header + 3 body rows; the |---| line is not a row
        self.assertEqual([c["type"] for c in rows[0]["content"]], ["tableHeader"] * 4)
        self.assertEqual([c["type"] for c in rows[1]["content"]], ["tableCell"] * 4)

    def test_cell_text_flattens_back_to_the_rows(self):
        text = adf_to_text(field_to_adf(SPEC_TABLE, "markdown-rendered"))
        self.assertEqual(text.splitlines()[0], "# | Scenario Mapped | Level | Test Case")
        self.assertEqual(text.splitlines()[1], "1 | Null key is dropped | Unit + PySpark job | Row with null complaint_id is absent from output")
        self.assertEqual(len(text.splitlines()), 4)

    def test_inline_code_and_bold_become_marks(self):
        row = table_of(field_to_adf(SPEC_TABLE, "markdown-rendered"))["content"][1]
        nodes = row["content"][3]["content"][0]["content"]
        self.assertIn({"type": "text", "text": "complaint_id", "marks": [{"type": "code"}]}, nodes)
        self.assertIn({"type": "text", "text": "absent", "marks": [{"type": "strong"}]}, nodes)

    def test_an_escaped_pipe_stays_inside_its_cell(self):
        row = table_of(field_to_adf(SPEC_TABLE, "markdown-rendered"))["content"][3]
        self.assertEqual(len(row["content"]), 4)
        self.assertIn("a|b", adf_to_text(row))

    def test_snake_case_and_asterisks_in_prose_stay_literal(self):
        doc = field_to_adf("max_reviewable_distinct_values and a * b * c", "markdown-rendered")
        (para,) = doc["content"]
        self.assertEqual(para["content"], [{"type": "text", "text": "max_reviewable_distinct_values and a * b * c"}])

    def test_prose_before_and_after_a_table_is_kept_in_order(self):
        text = "Coverage plan:\n\n" + SPEC_TABLE + "\n\nEdge cases are listed above."
        kinds = [n["type"] for n in field_to_adf(text, "markdown-rendered")["content"]]
        self.assertEqual(kinds, ["paragraph", "table", "paragraph"])

    def test_two_tables_in_one_field(self):
        second = "| a | b |\n|---|---|\n| 1 | 2 |"
        doc = field_to_adf(SPEC_TABLE + "\n\n" + second, "markdown-rendered")
        self.assertEqual(len(find_nodes(doc, "table")), 2)

    def test_alignment_markers_and_missing_outer_pipes_are_accepted(self):
        text = "a | b\n:--- | ---:\n1 | 2"
        rows = table_of(field_to_adf(text, "markdown-rendered"))["content"]
        self.assertEqual([len(r["content"]) for r in rows], [2, 2])

    def test_short_rows_are_padded_and_long_rows_trimmed(self):
        text = "| a | b |\n|---|---|\n| only |\n| 1 | 2 | 3 |"
        rows = table_of(field_to_adf(text, "markdown-rendered"))["content"]
        self.assertEqual([len(r["content"]) for r in rows], [2, 2, 2])

    def test_an_empty_cell_is_valid_adf(self):
        rows = table_of(field_to_adf("| a | b |\n|---|---|\n| | x |", "markdown-rendered"))["content"]
        self.assertEqual(rows[1]["content"][0]["content"][0]["content"], [])

    def test_br_in_a_cell_is_a_line_break(self):
        row = table_of(field_to_adf("| a |\n|---|\n| one<br>two |", "markdown-rendered"))["content"][1]
        self.assertEqual([n["type"] for n in row["content"][0]["content"][0]["content"]], ["text", "hardBreak", "text"])

    def test_text_with_a_pipe_but_no_separator_row_is_not_a_table(self):
        doc = field_to_adf("a | b\nc | d", "markdown-rendered")
        self.assertEqual([n["type"] for n in doc["content"]], ["paragraph"])

    def test_no_empty_text_nodes_anywhere(self):
        def texts(node):
            if isinstance(node, dict):
                if node.get("type") == "text":
                    yield node["text"]
                for child in node.get("content", []):
                    yield from texts(child)
        self.assertTrue(all(texts(field_to_adf(SPEC_TABLE + "\n\n| a |\n|---|\n| |", "markdown-rendered"))))


class ImplementationPromptStaysRaw(unittest.TestCase):
    """The prompt is pasted alone into an IDE agent, so a table inside it must stay raw Markdown text."""

    PROMPT = "You are a Senior Engineer.\n\nTest Specifications (the plan must address each of these):\n" + SPEC_TABLE + "\n\nRequired Plan Contents:\n1. Files"

    def test_markdown_format_leaves_the_embedded_table_untouched(self):
        doc = field_to_adf(self.PROMPT, "markdown")
        self.assertEqual(find_nodes(doc, "table"), [])
        self.assertEqual(adf_to_text(doc), self.PROMPT)

    def test_the_same_table_in_its_own_field_is_a_grid(self):
        self.assertEqual(len(find_nodes(field_to_adf(SPEC_TABLE, "markdown-rendered"), "table")), 1)


if __name__ == "__main__":
    unittest.main()
