"""`scripts/check_markdown.py`: the layout of Markdown files (ADR-1040), run by `make platform-lint`.

Each rule is shown failing on a small text and passing on its exemptions; the block scanner is shown on every block kind
it knows; the command runs on small repositories in `tmp_path` and on this repository.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "check_markdown.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_markdown", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_markdown"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _script()
LONG = "word " * 90  # 450 characters without a sentence boundary


def kinds(text: str) -> list[str]:
    return [line.kind for line in TOOL.scan(text)]


def found(text: str, path: str = "a.md") -> list[str]:
    return list(TOOL.findings(path, text))


GOOD = (
    """# A title. With two sentences

One sentence per line.
A second one, e.g. with an abbreviation, z. B. so, and on 12. Dezember.
Version 1.2 is fine, `a. B` in code is fine, [a link](https://x.y/a.b "T. X") is fine.
An escaped point\\. Then a capital is fine, and <span title="a. B">a tag</span> is fine.

- A list item.
  Its second sentence.
> A quote.
> Its second sentence.

| Short | Facts |
|---|---|
| a | b |

```
A fenced line. Two sentences and """
    + "x " * 300
    + """
```

    An indented line. Two sentences.

https://example.com/"""
    + "a" * 450
    + """

<div>
An HTML block. Two sentences.
</div>

[ref]: https://example.com "A title. Two sentences"
"""
)


def test_a_good_file_has_no_findings() -> None:
    assert found(GOOD) == []


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        (LONG + "\n", "a.md:1: line-length: 450 characters (at most 400)"),
        ("# " + LONG + "\n", "a.md:1: line-length: 452 characters (at most 400)"),
        ("One. Two.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 6"),
        ("Done! `Two` follows.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 7"),
        ("Why? (Because) so.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 6"),
        ('He said "one." **Two** follows.\n', "a.md:1: one-sentence-per-line: a new sentence starts at column 16"),
        ("- Item one. Item two.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 13"),
        ("> Quote one. Quote two.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 14"),
        ("A first line\nthat ends. Then\n", "a.md:2: one-sentence-per-line: a new sentence starts at column 12"),
        ("in 2026. Then\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 10"),
        # a number of one or two digits ends a sentence unless a German month follows
        ("ADR-027 section 3. Additive only.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 20"),
        ("before Review 1. A commit\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 18"),
        ("exit\n0. Installation defaults\n", "a.md:2: one-sentence-per-line: a new sentence starts at column 4"),
        ("Step **2. Next** one\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 11"),
        ("Im Jahr 2026. Dezember folgt\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 15"),
        # the German closing quote U+201C after the point
        ("Er sagte „Ja.“ Dann ging er.\n", "a.md:1: one-sentence-per-line: a new sentence starts at column 16"),
        (
            "| A | B |\n|---|---|\n| " + "c" * 121 + " | d |\n",
            "a.md:3: table-prose: cell 1 has 121 characters (at most 120)",
        ),
        ("| A | B |\n|---|---|\n| c | One. Two. |\n", "a.md:3: table-prose: cell 2 holds more than one sentence"),
    ],
)
def test_each_rule_fails(text: str, finding: str) -> None:
    assert found(text) == [finding]


@pytest.mark.parametrize(
    "text",
    [
        "e.g. This\n",
        "i.e. That\n",
        "z. B. So\n",
        "A. Smith\n",
        "am 12. Dezember\n",
        "Stand 21. November 2026\n",
        "vom 3. März\n",
        "am 1. Dez. 2026\n",
        "der 12. MAI\n",
        "am 1. *Dezember*\n",
        "**2. Orchestrator-Architektur**\n",
        "> _3. Title_\n",
        "Nr. 5\n",
        "Done.\n",
        "Done.  \n",
        "Done.no space\n",
        "done. lower case\n",
        'Quoted." \n',
        "An escaped \\. Then\n",
        "A double \\\\\\. Then\n",
        "Code `a. B` here\n",
        "Code ``a ` b. C`` here\n",
        "Link [x](<a. B>) here\n",
        "Tag <a title='x. Y'>t</a> here\n",
        "Link [x](https://y/a.b 'T. X') here\n",
    ],
)
def test_no_boundary(text: str) -> None:
    assert found(text) == []


def test_a_code_span_may_continue_on_the_next_line() -> None:
    assert found("A `code\nspan. With` end\n") == []
    assert found("A `code\nspan. With end\n") == ["a.md:2: one-sentence-per-line: a new sentence starts at column 7"]


def test_boundaries_of_a_text() -> None:
    assert TOOL.boundaries("One. Two! Three? (Four.) Five") == [(4, 5), (9, 10), (16, 17), (24, 25)]
    assert TOOL.boundaries("End. ") == []
    assert TOOL.boundaries("End. (") == []
    assert TOOL.boundaries("„Ja.“ Nein") == [(5, 6)]
    # a German date is no boundary, a number before another word is one, also behind opening quotes or brackets
    assert TOOL.boundaries("Am 1. Dezember. Section 2. (The") == [(15, 16), (26, 27)]
    assert TOOL.boundaries("Step 3. `x`") == [(7, 8)]


def test_code_spans() -> None:
    assert TOOL.code_spans("a `b` c") == [False, False, True, True, True, False, False]
    assert TOOL.code_spans("a `b") == [False] * 4
    assert TOOL.code_spans("\\`a` b") == [False, False, False, False, False, False]
    assert TOOL.code_spans("``a`b`` c") == [True] * 7 + [False, False]
    assert TOOL.code_spans("`a\\` b") == [True] * 4 + [False, False]


def test_protected_spans() -> None:
    assert TOOL.protected("[a](b.c 'T. X') d") == [False] * 3 + [True] * 12 + [False] * 2
    assert TOOL.protected("`](x)`") == [True] * 6
    # a tag or a link destination that starts inside a code span protects nothing behind the code span
    assert found("See `<a b` here. Next one c>.\n") == [
        "a.md:1: one-sentence-per-line: a new sentence starts at column 18"
    ]
    assert found("See `](x` 'here. Next one y').\n") == [
        "a.md:1: one-sentence-per-line: a new sentence starts at column 18"
    ]


def test_cells() -> None:
    assert TOOL.cells("| a | b |") == ["a", "b"]
    assert TOOL.cells("a | b") == ["a", "b"]
    assert TOOL.cells("| a \\| b | c \\|") == ["a \\| b", "c \\|"]
    assert TOOL.cells("|") == []


def test_single_token() -> None:
    assert TOOL.single_token("  https://x.y/z")
    assert not TOOL.single_token("a b")
    assert not TOOL.single_token("   ")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("a\n\nb", ["prose", "blank", "prose"]),
        ("# H\nText\n===\n---\n***\n", ["heading", "heading", "heading", "break", "break"]),
        ("a\nb\n---\n", ["heading", "heading", "heading"]),
        ("---\ntitle: x\n---\nText\n", ["front-matter", "front-matter", "front-matter", "prose"]),
        ("---\nno end\n", ["break", "prose"]),
        ("```\ncode\n```\nText\n", ["code", "code", "code", "prose"]),
        ("````\n```\nstill\n````x\n````\nText\n", ["code"] * 5 + ["prose"]),
        ("~~~\n```\n~~~\n", ["code"] * 3),
        ("``` a ` b\n", ["prose"]),
        ("- ```\n  code\n- item\n", ["code", "code", "prose"]),
        ("    code\n\n    more\nText\n", ["code", "blank", "code", "prose"]),
        ("Text\n    lazy\n", ["prose", "prose"]),
        ("> a\nlazy\n> b\n", ["prose", "prose", "prose"]),
        ("> a\n\nb\n", ["prose", "blank", "prose"]),
        ("> - a\n>   b\n", ["prose", "prose"]),
        ("- a\n\n  b\n\nc\n", ["prose", "blank", "prose", "blank", "prose"]),
        ("-\n  b\n", ["blank", "prose"]),
        ("-      wide\n  next\n", ["code", "prose"]),
        ("1. a\n2. b\n", ["prose", "prose"]),
        ("- a\n-\n", ["prose", "blank"]),
        ("Text\n2. not a list\n", ["prose", "prose"]),
        ("| a | b |\n|---|---|\n2. x\n", ["table", "table", "prose"]),
        ("| a | b |\n|---|---|\n-\n", ["table", "table", "blank"]),
        ("Text\n1. a list\n", ["prose", "prose"]),
        ("Text\n-\n", ["heading", "heading"]),
        ("Text\n- - -\n", ["prose", "break"]),
        ("<div>\nx\n\ny\n", ["html", "html", "blank", "prose"]),
        ("<!-- a\nb -->\nText\n", ["html", "html", "prose"]),
        ("<!-- one line -->\nText\n", ["html", "prose"]),
        ("<pre>\nx\n</pre>\nText\n", ["html", "html", "html", "prose"]),
        ("<?php\n?>\n<!DOCTYPE html>\n<![CDATA[\n]]>\n", ["html"] * 5),
        ("<custom-tag>\nx\n\nText\n", ["html", "html", "blank", "prose"]),
        ("Text\n<custom-tag>\n", ["prose", "prose"]),
        ("- <div>\n  x\n- y\n", ["html", "html", "prose"]),
        ("| a | b |\n|---|---|\n| c | d |\nno pipe\n\nText\n", ["table"] * 4 + ["blank", "prose"]),
        ("| a | b |\n|---|---|\n# H\n", ["table", "table", "heading"]),
        ("- | a |\n  |---|\n  | b |\n- c\n", ["table", "table", "table", "prose"]),
        ("| a | b |\n|---|\n", ["prose", "prose"]),
        ("a\n|---|\n", ["prose", "prose"]),
        ("Text\n[x]: https://y\n", ["prose", "prose"]),
        ("[x]: https://y\n[y]: <z> 'T'\n[z]: not a definition\n", ["link-definition"] * 2 + ["prose"]),
    ],
)
def test_scan(text: str, expected: list[str]) -> None:
    assert kinds(text) == expected


def test_scan_starts_and_paragraphs() -> None:
    lines = TOOL.scan("> - a\n>   b\n\nc\n")
    assert [(line.start, line.paragraph) for line in lines] == [(4, 0), (4, 0), (0, -1), (0, 1)]
    # a lazy continuation line belongs to the paragraph of the block quote it continues
    assert [line.paragraph for line in TOOL.scan("> a\nlazy\n> b\n")] == [0, 0, 0]
    assert [line.lazy for line in TOOL.scan("> a\nlazy\n> b\n- c\nd\n  e\n")] == [False, True, False] * 2


@pytest.mark.parametrize(
    ("text", "starts"),
    [
        # CommonMark: only the item that interrupts a paragraph must be non-empty and, if ordered, start at 1; `2.`
        # after the paragraph of item `1.` (or of a bullet item, or of a block quote) leaves that container: an item
        ("1. First item.\n2. Second item.\n", [3, 3]),
        ("1. a\n\n2. b\n3. c\n", [3, 0, 3, 3]),
        ("- a\n2. b\n", [2, 3]),
        ("> a\n2. b\n", [2, 3]),
        ("1. a\n   2) b\n", [3, 3]),  # continues every container: interrupts the paragraph itself, so no item
        ("Text\n2. b\n", [0, 0]),
    ],
)
def test_a_later_list_item_after_a_paragraph(text: str, starts: list[int]) -> None:
    assert [line.start for line in TOOL.scan(text)] == starts


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # an ordered item interrupts a paragraph at the number 1, written in any number of digits (CommonMark)
        ("Text\n01. item\n", [0, 4]),
        ("1) a\n2) b\n", [3, 3]),
        # one to four spaces after the marker are the content indent; five or more start indented code behind one
        ("-    four\n", [5]),
        ("-     five\n", [2]),
        ("-    # h\n", [5]),
        ("Text\n- b\n", [0, 2]),
        # at most nine digits make an ordered marker
        ("1234567890. x\n", [0]),
    ],
)
def test_list_item_content_starts(text: str, expected: list[int]) -> None:
    assert [line.start for line in TOOL.scan(text)] == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # four spaces of indentation: indented code or paragraph text, never a block marker
        ("    - a\n", ["code"]),
        ("a\n    ```\nb\n", ["prose"] * 3),
        ("####### x\n", ["prose"]),
        ("a\n    ***\n", ["prose", "prose"]),
        ("a\n    ===\n", ["prose", "prose"]),
        ("| a |\n    |---|\n", ["prose", "prose"]),
        ("a\n    <?x?>\n", ["prose", "prose"]),
        ("a\n    <!-- c -->\n", ["prose", "prose"]),
        ("a\n    <!X>\n", ["prose", "prose"]),
        ("a\n    <![CDATA[x]]>\n", ["prose", "prose"]),
        ("a\n    # b\n", ["prose", "prose"]),
        ("a\n    <pre>\n", ["prose", "prose"]),
        ("    > a\n", ["code"]),
        ("___\n", ["break"]),
        ("a\n    <div>\n", ["prose", "prose"]),
        # comments, processing instructions, declarations and CDATA interrupt a paragraph
        ("a\n<!-- c -->\n", ["prose", "html"]),
        ("a\n<?x ?>\n", ["prose", "html"]),
        ("a\n<!DOCTYPE html>\n", ["prose", "html"]),
        ("a\n<![CDATA[x]]>\n", ["prose", "html"]),
        # a tag alone on its line (with digits in its name) starts an HTML block outside a paragraph
        ("<x9>\nText\n", ["html", "html"]),
        ("</x9>\nText\n", ["html", "html"]),
        # five spaces after the marker: the item's content is indented code, its content indent is two
        ("-     five\n\n      y\n", ["code", "blank", "code"]),
        # a line without a delimiter row makes no table
        ("a | b\nc | d\n", ["prose", "prose"]),
        ("---\n---\nText\n", ["front-matter", "front-matter", "prose"]),
    ],
)
def test_block_markers(text: str, expected: list[str]) -> None:
    assert kinds(text) == expected


def test_lines_the_scanner_builds_again() -> None:
    # a setext heading and front matter are rebuilt as lines of no paragraph, not lazy, numbered from 1, at column 0
    lines = TOOL.scan("---\na\n---\nb\n===\n")
    assert [(line.number, line.start, line.paragraph, line.lazy) for line in lines] == [
        (1, 0, -1, False),
        (2, 0, -1, False),
        (3, 0, -1, False),
        (4, 0, -1, False),
        (5, 0, -1, False),
    ]


def test_code_spans_after_an_unmatched_run() -> None:
    assert TOOL.code_spans("`a ``b`` c") == [False] * 3 + [True] * 5 + [False] * 2
    assert TOOL.code_spans("`a` `b`") == [True] * 3 + [False] + [True] * 3


def test_boundaries_go_on_after_a_point_that_is_none() -> None:
    assert TOOL.boundaries("a.b Two. Three") == [(8, 9)]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[One.] Two", [(6, 7)]),
        ("'One.' Two", [(6, 7)]),
        ("*One.* Two", [(6, 7)]),
        ("_One._ Two", [(6, 7)]),
        ("“One.” Two", [(6, 7)]),
        ("«One.» Two", [(6, 7)]),
        ("One. 'Two'", [(4, 5)]),
        ("One. _Two_", [(4, 5)]),
        ('One. "Two"', [(4, 5)]),
        ("One. [Two](x)", [(4, 5)]),
        ("One. “Two”", [(4, 5)]),
        ("One. \u2018Two\u2019", [(4, 5)]),
        ("One. «Two»", [(4, 5)]),
        # the word of an abbreviation behind an opening mark
        ("(e.g. This)", []),
        ("[e.g. This]", []),
        ('"e.g. This"', []),
        ("'e.g. This'", []),
        ("“e.g. This”", []),
        ("„e.g. This“", []),
        ("\u2018e.g. This\u2019", []),
        ("«e.g. This»", []),
        # a tag whose name has a digit protects its attributes
        ("A <h2 title='Done. Begin'>t</h2> here", []),
    ],
)
def test_closing_and_opening_marks(text: str, expected: list[tuple[int, int]]) -> None:
    assert TOOL.boundaries(text) == expected


def test_the_bounds_are_inclusive() -> None:
    assert found(("x " * 200)[:400] + "\n") == []
    assert found("| A | B |\n|---|---|\n| " + "c" * 120 + " | d |\n") == []


def test_main_help_and_default_root(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        TOOL.main(["--help"])
    assert "\nThe layout of Markdown files (ADR-1040).\n" in capsys.readouterr().out
    assert TOOL.main(["CONTRIBUTING.md"]) == 0
    assert capsys.readouterr().out == "markdown: 1 files, 0 findings (ADR-1040)\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("#\tTitle\n", ["heading"]),
        # four spaces after the marker are its content indent, so a line indented by one more is text, not code
        ("-    four\n\n      x\n", ["prose", "blank", "prose"]),
        ("---\na: 1\n...\nText\n", ["front-matter"] * 3 + ["prose"]),
        # a fence closes only with its own character
        ("```\n~~~\nx\n```\nText\n", ["code"] * 4 + ["prose"]),
        # a fence and a thematic break end a block quote's paragraph: no lazy continuation
        ("> a\n```\nx\n```\n", ["prose", "code", "code", "code"]),
        ("> a\n***\n", ["prose", "break"]),
        # a comment that closes on its first line (`<!-->` is a whole comment) leaves no HTML block open
        ("<!-->\nText\n", ["html", "prose"]),
    ],
)
def test_more_block_kinds(text: str, expected: list[str]) -> None:
    assert kinds(text) == expected


def test_a_closed_comment_leaves_the_next_paragraph_checked() -> None:
    assert found("<!-->\nOne. Two.\n") == ["a.md:2: one-sentence-per-line: a new sentence starts at column 6"]


def test_more_boundaries() -> None:
    # the closing U+2019, the opening U+201E and a tab after the point
    assert TOOL.boundaries("\u2018One.\u2019 Two") == [(6, 7)]
    assert TOOL.boundaries("One. „Zwei“") == [(4, 5)]
    assert TOOL.boundaries("One.\tTwo") == [(4, 5)]
    # a number of three digits is no German date and no numbering
    assert TOOL.boundaries("**100. Title**") == [(6, 7)]
    assert TOOL.boundaries("am 100. Dezember") == [(7, 8)]


HTML_FINDING = (
    "html-in-paragraph: a block-level HTML tag starts the line and ends the paragraph before it; the rest up to the"
    " next blank line is raw HTML (put the tag on the line before or in a code span)"
)


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("a `text\n<h2>Notes</h2>` b\n", 2),
        ("- `--dir\n  <dir>` reads it\n", 2),
        ("Text\n<pre>\n", 2),
        ("> Text\n> <div>\n", 2),
        ("> Text\n<div>\n", 2),  # also where it leaves the paragraph's block quote
    ],
)
def test_a_block_tag_that_interrupts_a_paragraph_is_a_finding(text: str, number: int) -> None:
    assert found(text) == [f"a.md:{number}: {HTML_FINDING}"]


@pytest.mark.parametrize(
    "text",
    [
        "<details>\n<summary>A</summary>\n\nText.\n</details>\n",
        'Text\n<a id="a-1"></a>\n',
        "Text\n\n<div>\nx\n</div>\n",
        "Text\n<!-- a comment -->\n",
        "Text\n</div>\n",
        "# Title\n<div>\n",
    ],
)
def test_real_html_blocks_are_no_finding(text: str) -> None:
    assert found(text) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # the first and the last of the block tags interrupt a paragraph
        ("a\n<address>\n", ["prose", "html"]),
        ("a\n<ul>\n", ["prose", "html"]),
        # a tag with attributes alone on its line starts an HTML block
        ('<x9 a="1" b>\nText\n', ["html", "html"]),
        # a heading ends the paragraph before it: the next line starts a new one, which the underline makes a heading
        ("a\n# H\nb\n===\n", ["prose", "heading", "heading", "heading"]),
        # a delimiter row under a heading makes no table
        ("# a | b\n|---|---|\n", ["heading", "prose"]),
        # a line that leaves a table's block quote is no row of that table
        ("> | a | b |\n> |---|---|\nc | d\n", ["table", "table", "prose"]),
        # a list item ends the paragraph it interrupts: its content is no setext underline of it
        ("Text\n- ===\n", ["prose", "prose"]),
        # each HTML block kind ends with its own end mark, also over several lines and across a blank line
        ("a\n<!- x -->\n", ["prose", "prose"]),
        ("<!--\na -> b\n-->\nText\n", ["html", "html", "html", "prose"]),
        ("<!--\n\n-->\nText\n", ["html", "html", "html", "prose"]),
        ("<!-- c -->\nText\n", ["html", "prose"]),
        ("<?x\na > b\n?>\nText\n", ["html", "html", "html", "prose"]),
        ("<?x ?>\nText\n", ["html", "prose"]),
        ("<!X\ny>\nText\n", ["html", "html", "prose"]),
        ("<!X>\nText\n", ["html", "prose"]),
        ("<![CDATA[\nx ]> y ]]\n]]>\nText\n", ["html", "html", "html", "prose"]),
        ("<![CDATA[x]]>\nText\n", ["html", "prose"]),
        # a tag alone on its line cannot interrupt a paragraph, so it is a lazy line of a block quote's paragraph
        ("> a\n<x9>\n", ["prose", "prose"]),
        # fences: indented by up to three spaces, opening and closing; a backtick in the info string only of a backtick
        # fence ends it
        ("```\nx\n  ```\nText\n", ["code", "code", "code", "prose"]),
        (" ```\nx\n```\nText\n", ["code", "code", "code", "prose"]),
        # a closing fence counts its characters without its indentation
        ("````\nx\n  ```\nText\n", ["code", "code", "code", "code"]),
        (" ```a`b\n", ["prose"]),
        ("~~~a`b\nx\n~~~\n", ["code", "code", "code"]),
        # three spaces are no indented code
        ("   x\n", ["prose"]),
        # an empty item's content indent is the marker and one space: a line indented by five is text behind three
        ("-\n     code\n", ["blank", "prose"]),
    ],
)
def test_where_a_block_ends(text: str, expected: list[str]) -> None:
    assert kinds(text) == expected


def test_paragraphs_and_starts() -> None:
    # a block quote ends the paragraph it interrupts
    assert [line.paragraph for line in TOOL.scan("a\n> b\n")] == [0, 1]
    # a line that starts with an `X` starts at its first character
    assert TOOL.scan("Xa\n")[0].start == 0


def test_the_column_is_that_of_the_first_new_sentence() -> None:
    assert found("One. Two. Three.\n") == ["a.md:1: one-sentence-per-line: a new sentence starts at column 6"]


def test_a_delimiter_row_is_no_prose() -> None:
    assert found("| a |\n|" + "-" * 130 + "|\n| b |\n") == []


def test_a_kept_table_header_is_read_behind_its_own_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    # the header line's block quote marker has no space, the body rows' have one
    monkeypatch.setattr(TOOL, "DATA_TABLES", {("d.md", "| A | B |"): "ADR-001: tests/test_d.py"})
    assert found(">| A | B |\n> |---|---|\n> | One. Two. | b |\n", "d.md") == []


SENTENCE_AT_6 = ["a.md:1: one-sentence-per-line: a new sentence starts at column 6"]
CELL_PROSE = ["a.md:3: table-prose: cell 1 holds more than one sentence"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # the one space after `>` belongs to the marker: four more are text, not indented code
        (">    One. Two.\n", ["a.md:1: one-sentence-per-line: a new sentence starts at column 11"]),
        # a `#` alone is an empty heading, so the `---` below it is a thematic break and no underline
        ("One. Two.\n#\n---\n", SENTENCE_AT_6),
        # trailing whitespace after a setext underline
        ("One. Two.\n===  \n", []),
        # alignment colons on either side of any cell of the delimiter row
        ("| A | B |\n|:--|---|\n| One. Two | b |\n", CELL_PROSE),
        ("| A | B |\n|---|:-:|\n| One. Two | b |\n", CELL_PROSE),
        # an attribute value in single quotes
        ("<span class='a'>\nOne. Two.\n", []),
        # balanced parentheses inside a link destination
        ("[link](https://x.org/a_(b).) Next words\n", []),
        # an HTML comment inside a line protects its text
        ("Text <!-- one. Two --> more\n", []),
        # a self-closing block tag and a start tag at the end of its line interrupt a paragraph
        ("Para line\n<hr/>\nOne. Two.\n", [f"a.md:2: {HTML_FINDING}"]),
        ("Para\n<pre\nOne. Two.\n</pre>\n", [f"a.md:2: {HTML_FINDING}"]),
    ],
)
def test_regular_expression_witnesses(text: str, expected: list[str]) -> None:
    assert found(text) == expected


ABBREVIATIONS = (
    *("e.g", "i.e", "vs", "cf", "approx", "incl", "excl", "resp", "no", "nr", "fig", "ca", "al", "inc", "ltd"),
    *("co", "bzw", "ggf", "inkl", "vgl", "sog", "abs", "art", "ziff", "lit", "kap"),
    *("mr", "mrs", "ms", "dr", "prof", "st"),
    *("jan", "feb", "mär", "apr", "jun", "jul", "aug", "sep", "sept", "okt", "oct", "nov", "dez", "dec"),
)
MONTHS = (
    *("januar", "jänner", "februar", "märz", "april", "mai", "juni", "juli", "august", "september", "oktober"),
    *("november", "dezember", "jan", "feb", "mär", "apr", "jun", "jul", "aug", "sep", "sept", "okt", "nov", "dez"),
)


@pytest.mark.parametrize("word", ABBREVIATIONS)
def test_every_abbreviation(word: str) -> None:
    assert TOOL.boundaries(f"See {word}. Next") == []


@pytest.mark.parametrize("word", MONTHS)
def test_every_month(word: str) -> None:
    assert TOOL.boundaries(f"Am 12. {word.capitalize()} kam er") == []


def test_a_line_after_a_heading_in_a_block_quote_is_no_lazy_line() -> None:
    lines = TOOL.scan("> # H\nText\n")
    assert [(line.kind, line.paragraph, line.lazy) for line in lines] == [("heading", -1, False), ("prose", 0, False)]
    assert [line.paragraph for line in TOOL.scan("Text\n- b\n")] == [0, 1]


def test_a_pipe_after_an_escaped_backslash_separates_cells() -> None:
    assert TOOL.cells("a \\\\| b") == ["a \\\\", "b"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # an `X` after the point closes nothing, and a word that starts with `X` is a new sentence
        ("file.X Then", []),
        ("One. Xylophone", [(4, 5)]),
        # an abbreviation is read only before a `.`, and a single character only when it is a letter
        ("Who is Dr? Nobody", [(10, 11)]),
        ("Rate of 5 %. Next", [(12, 13)]),
        # an `X` before the point escapes nothing, and a numbering opens the text behind emphasis only
        ("aX. Then", [(3, 4)]),
        ("X**2. Next", [(5, 6)]),
    ],
)
def test_marks_abbreviations_and_letters(text: str, expected: list[tuple[int, int]]) -> None:
    assert TOOL.boundaries(text) == expected


def test_long_lines_that_are_exempt() -> None:
    assert found("- " + "x" * 450 + "\n") == []
    assert found("1. a\n2. https://example.com/" + "x" * 420 + "\n") == []
    assert found("```\n" + LONG + "\n```\n") == []
    assert found("    " + LONG + "\n") == []


def test_data_tables_keep_their_form(monkeypatch: pytest.MonkeyPatch) -> None:
    table = "| A | B |\n|---|---|\n| One. Two. | " + "x " * 220 + "|\n"
    assert len(found(table, "d.md")) == 3
    monkeypatch.setattr(TOOL, "DATA_TABLES", {("d.md", "| A | B |"): "ADR-001: tests/test_d.py"})
    # a kept table skips `table-prose` only: its lines still keep the bound
    assert found(table, "d.md") == ["d.md:3: line-length: 455 characters (at most 400)"]
    assert found("Text\n", "d.md") == [
        "d.md:1: data-table: no table has the header '| A | B |'; remove its entry from DATA_TABLES"
    ]
    assert len(found(table, "e.md")) == 3


# The exemptions as they stand; the lists may lose entries, a new entry needs a change of this test and its review.
KEPT_TABLES = frozenset(
    {
        ("DESIGN.md", "| Type | Tag | Who writes | Who executes |"),
        ("DESIGN.md", "| Draft idea | Why refused |"),
    }
)
KEPT_FILES = frozenset(
    {
        *("KEY-PROTOCOL.md", "PROTOCOL.md", "README.md", "RECORD-PROTOCOL.md"),
        *("docs/a38-job-adapters.md", "docs/conflict-mandate.md", "docs/device-protocol.md"),
        *("docs/github-accounts.md", "docs/github-app-company-identity.md", "docs/team-record.md"),
        "skills/session-store/SKILL.md",
        *(f"src/agent_cli/skills/{name}/SKILL.md" for name in ("conflicts", "error-fix", "review-loop", "spine")),
        "src/agent_cli/skills/session-store/SKILL.md",
    }
)


def test_the_exemptions_only_shrink() -> None:
    assert set(TOOL.DATA_TABLES) <= KEPT_TABLES
    assert TOOL.EXEMPT_FILES <= KEPT_FILES
    assert set(TOOL.EXEMPT_PREFIXES) <= {"pilots/browser_use/"}
    assert set(TOOL.EXEMPT_NAMES) <= {"agents.md"}


def test_a_kept_table_header_is_read_from_its_own_line(monkeypatch: pytest.MonkeyPatch) -> None:
    # the header line's block quote marker has no space, the delimiter row's has one
    monkeypatch.setattr(TOOL, "DATA_TABLES", {("d.md", "| A | B |"): "ADR-001: tests/test_d.py"})
    assert found(">| A | B |\n> |---|---|\n>| One. Two. | b |\n", "d.md") == []


def test_the_kept_tables_name_their_rule() -> None:
    assert set(TOOL.DATA_TABLES.values()) == {"ADR-001: tests/test_order_docs.py"}


def test_every_kept_table_names_the_rule_and_an_existing_file() -> None:
    for reason in TOOL.DATA_TABLES.values():
        rule, _, path = reason.partition(": ")
        assert rule.startswith("ADR-"), reason
        assert (REPO_ROOT / path).is_file(), reason


@pytest.mark.parametrize(
    ("path", "exempt"),
    [
        ("AGENTS.md", True),
        ("deep/dir/Agents.md", True),
        ("pilots/browser_use/bench/prompts/table-baseline.md", True),
        ("README.md", True),
        ("src/agent_cli/skills/spine/SKILL.md", True),
        ("docs/platform/KONZEPT.md", False),
        ("CONTRIBUTING.md", False),
    ],
)
def test_exempt_files(path: str, exempt: bool) -> None:
    assert TOOL.exempt(path) is exempt


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_tracked_reads_git_and_falls_back_to_the_tree(tmp_path: Path) -> None:
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.md").write_text("x\n")
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "c.md").write_text("c\n")
    (tmp_path / "a.md").write_text("a\n")
    # neither a file whose name only ends in `md` nor one below a `.git` directory (here no repository yet)
    (tmp_path / "bmd").write_text("b\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x.md").write_text("x\n")
    assert TOOL.tracked(tmp_path) == ["a.md", "b/c.md"]
    (tmp_path / ".git" / "x.md").unlink()
    (tmp_path / ".git").rmdir()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "a.md", "bmd")
    assert TOOL.tracked(tmp_path) == ["a.md"]


def test_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "good.md").write_text("One.\nTwo.\n")
    (tmp_path / "bad.md").write_text("One. Two.\n")
    (tmp_path / "AGENTS.md").write_text("One. Two.\n")
    assert TOOL.main(["--root", str(tmp_path), "good.md", "missing.md", "AGENTS.md"]) == 0
    assert capsys.readouterr() == ("markdown: 1 files, 0 findings (ADR-1040)\n", "")
    assert TOOL.main(["--root", str(tmp_path)]) == 1
    assert capsys.readouterr() == (
        "markdown: 2 files, 1 findings (ADR-1040)\n",
        "bad.md:1: one-sentence-per-line: a new sentence starts at column 6\n",
    )


def test_the_script_runs_as_make_runs_it(tmp_path: Path) -> None:
    (tmp_path / "bad.md").write_text("One. Two.\n")
    bad = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path)], capture_output=True, text=True, check=False
    )
    assert (bad.returncode, bad.stdout) == (1, "markdown: 1 files, 1 findings (ADR-1040)\n")


def test_make_platform_lint_runs_the_check() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nplatform-lint:\n", 1)[1].split("\n\n", 1)[0]
    assert "\t$(PYTHON) scripts/check_markdown.py" in recipe.splitlines()


def test_the_required_check_runs_it_on_every_pull_request() -> None:
    """`platform-pr-check` is dispatched for every pull request after Review 1, Markdown-only ones included; the gate
    dispatches `platform-static` only for its paths."""
    workflow = (REPO_ROOT / ".github" / "workflows" / "platform-pr-check.yml").read_text(encoding="utf-8")
    assert "\n        run: python3 -I scripts/check_markdown.py\n" in workflow


def test_this_repository_passes() -> None:
    assert TOOL.main(["--root", str(REPO_ROOT)]) == 0


# The block tags of CommonMark (HTML block kind 6): each one alone at the start of a line interrupts a paragraph.
BLOCK_TAGS = (
    "address",
    "article",
    "aside",
    "base",
    "basefont",
    "blockquote",
    "body",
    "caption",
    "center",
    "col",
    "colgroup",
    "dd",
    "details",
    "dialog",
    "dir",
    "div",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "frame",
    "frameset",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "head",
    "header",
    "hr",
    "html",
    "iframe",
    "legend",
    "li",
    "link",
    "main",
    "menu",
    "menuitem",
    "nav",
    "noframes",
    "ol",
    "optgroup",
    "option",
    "p",
    "param",
    "search",
    "section",
    "summary",
    "table",
    "tbody",
    "td",
    "tfoot",
    "th",
    "thead",
    "title",
    "tr",
    "track",
    "ul",
)


@pytest.mark.parametrize("tag", BLOCK_TAGS)
def test_every_block_tag_interrupts_a_paragraph(tag: str) -> None:
    assert kinds(f"a\n<{tag}\n") == ["prose", "html"]
    assert kinds(f"a\n<{tag.upper()}>\n") == ["prose", "html"]


def _pattern(name: str) -> re.Pattern[str]:
    block = re.fullmatch(r"HTML_BLOCKS\[(\d)\]\.(start|end)", name)
    if block is not None:
        pattern: re.Pattern[str] = getattr(TOOL.HTML_BLOCKS[int(block.group(1))], block.group(2))
        return pattern
    named: re.Pattern[str] = getattr(TOOL, name)
    return named


def _use(name: str, text: str) -> object:
    """What the scripts read from the pattern: every match of an inline span, whether the end of an HTML block is in
    the line, or the text a line starts with."""
    pattern = _pattern(name)
    if name in ("TAG_RE", "DESTINATION_RE"):
        return [found.group() for found in pattern.finditer(text)]
    if name.endswith(".end"):
        return pattern.search(text) is not None
    found = pattern.match(text)
    return None if found is None else found.group()


# For every regular expression of the check: inputs on which a change of one of its parts (a quantifier, an alternative,
# an optional part, an anchor or a member of a character class) changes what it matches, with what it matches. Each
# input is the shortest one found for at least one such change (the mutation pass of ADR-1040's pull request).
PATTERN_CASES = [
    ("DELIMITER_ROW_RE", "\t-", "\t-"),
    ("DELIMITER_ROW_RE", "- |", "- |"),
    ("DELIMITER_ROW_RE", "-|:", None),
    ("DELIMITER_ROW_RE", "--| ", "--| "),
    ("DELIMITER_ROW_RE", "-:|\t", "-:|\t"),
    ("DELIMITER_ROW_RE", "-|\t-", "-|\t-"),
    ("DELIMITER_ROW_RE", "| --", "| --"),
    ("DELIMITER_ROW_RE", "|-\t|", "|-\t|"),
    ("DELIMITER_ROW_RE", "   |-", "   |-"),
    ("DELIMITER_ROW_RE", "-| - |", "-| - |"),
    ("DELIMITER_ROW_RE", "|:-|--\t|", "|:-|--\t|"),
    ("DESTINATION_RE", "](\t)", ["](\t)"]),
    ("DESTINATION_RE", '](\t"")', ['](\t"")']),
    ("DESTINATION_RE", "]((\n))", []),
    ("DESTINATION_RE", "]((())", []),
    ("DESTINATION_RE", "](()))", ["](())"]),
    ("DESTINATION_RE", "](<\n>)", []),
    ("DESTINATION_RE", "](\t()))", ["](\t())"]),
    ("DESTINATION_RE", "](\n ())", ["](\n ())"]),
    ("DESTINATION_RE", '](\n"t")', ['](\n"t")']),
    ("DESTINATION_RE", "]( (t))", ["]( (t))"]),
    ("DESTINATION_RE", "](a '')", ["](a '')"]),
    ("DESTINATION_RE", "](<> b>)", []),
    ("DESTINATION_RE", "](a (())", []),
    ("FENCE_RE", "``", None),
    ("FENCE_RE", "~~", None),
    ("FENCE_RE", "   ```", "   ```"),
    ("FIRST_WORD_RE", "", None),
    ("HEADING_RE", "   #", "   #"),
    ("HEADING_RE", "######", "######"),
    ("ITEM_RE", ")", None),
    ("ITEM_RE", "*", "*"),
    ("ITEM_RE", "+", "+"),
    ("ITEM_RE", "   -", "   -"),
    ("ITEM_RE", "123456890.", "123456890."),
    ("LINK_DEFINITION_RE", "[]:b", None),
    ("LINK_DEFINITION_RE", "[\n]:b\t", "[\n]:b\t"),
    ("LINK_DEFINITION_RE", "[a]:\tb", "[a]:\tb"),
    ("LINK_DEFINITION_RE", "[a]:<>", "[a]:<>"),
    ("LINK_DEFINITION_RE", "[a]:b ", "[a]:b "),
    ("LINK_DEFINITION_RE", "   [a]:$", "   [a]:$"),
    ("LINK_DEFINITION_RE", "[Z]:b ()", "[Z]:b ()"),
    ("LINK_DEFINITION_RE", "[a]: <\n>", None),
    ("LINK_DEFINITION_RE", "[a]: <>>", None),
    ("LINK_DEFINITION_RE", "[a]:< <>", None),
    ("LINK_DEFINITION_RE", '[a]:b ""', '[a]:b ""'),
    ("LINK_DEFINITION_RE", "[a]:b ''", "[a]:b ''"),
    ("LINK_DEFINITION_RE", "    [a]:b", None),
    ("LINK_DEFINITION_RE", "[Aa]: b'\n'", None),
    ("LINK_DEFINITION_RE", "[a]: b (()", None),
    ("LINK_DEFINITION_RE", "[a]:b \t(t)", "[a]:b \t(t)"),
    ("LINK_DEFINITION_RE", "[a]:b (u))", None),
    ("QUOTE_RE", "   >", "   >"),
    ("SETEXT_RE", "", None),
    ("SETEXT_RE", "-\t", "-\t"),
    ("SETEXT_RE", "   =", "   ="),
    ("TAG_RE", "<Z>", ["<Z>"]),
    ("TAG_RE", "</A>", ["</A>"]),
    ("TAG_RE", "<a\t>", ["<a\t>"]),
    ("TAG_RE", "<a->", ["<a->"]),
    ("TAG_RE", "<a/>", ["<a/>"]),
    ("TAG_RE", "<hA>", ["<hA>"]),
    ("TAG_RE", "<hz>", ["<hz>"]),
    ("TAG_RE", "<x:>", []),
    ("TAG_RE", "< @b>", []),
    ("TAG_RE", "</a\t>", ["</a\t>"]),
    ("TAG_RE", "</a->", ["</a->"]),
    ("TAG_RE", "</a9>", ["</a9>"]),
    ("TAG_RE", "</aA>", ["</aA>"]),
    ("TAG_RE", "</aa>", ["</aa>"]),
    ("TAG_RE", "<<@a>", []),
    ("TAG_RE", "<>@b>", []),
    ("TAG_RE", "<@@a>", []),
    ("TAG_RE", "<Ax:>", ["<Ax:>"]),
    ("TAG_RE", "<a <>", []),
    ("TAG_RE", "<a >>", ["<a >"]),
    ("TAG_RE", "<a-:>", ["<a-:>"]),
    ("TAG_RE", "<a@\n>", []),
    ("TAG_RE", "<a@>>", []),
    ("TAG_RE", "<h1:>", ["<h1:>"]),
    ("TAG_RE", "<~@@>", []),
    ("TAG_RE", "<a@b)>", ["<a@b)>"]),
    ("TAG_RE", "<a{@/>", ["<a{@/>"]),
    ("TAG_RE", "<x.:y>", ["<x.:y>"]),
    ("TAG_RE", "<xA:>>", ["<xA:>"]),
    ("TAG_RE", "<x|@<>", []),
    ("TAG_RE", "<!---->", ["<!---->"]),
    ("TAG_RE", "<Ax:=<>", []),
    ("TAG_RE", "<x+:y>A", ["<x+:y>"]),
    ("TAG_RE", "<a-:( b>", []),
    ("TAG_RE", "<!-- --> <-- b -->", ["<!-- -->"]),
    ("TAG_RE", "<aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:x>", ["<aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:x>"]),
    ("TAG_RE", "<aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa:x>", []),
    ("THEMATIC_RE", "**", None),
    ("THEMATIC_RE", "--", None),
    ("THEMATIC_RE", "__", None),
    ("THEMATIC_RE", "*\t**", "*\t**"),
    ("THEMATIC_RE", "*** ", "*** "),
    ("THEMATIC_RE", "***a", None),
    ("THEMATIC_RE", "--\t-", "--\t-"),
    ("THEMATIC_RE", "_\t__", "_\t__"),
    ("THEMATIC_RE", "__ _", "__ _"),
    ("THEMATIC_RE", "   ***", "   ***"),
    ("HTML_BLOCKS[0].end", "</style>", True),
    ("HTML_BLOCKS[0].end", "</script>", True),
    ("HTML_BLOCKS[0].end", "</textarea>", True),
    ("HTML_BLOCKS[0].start", "<pre\t", "<pre\t"),
    ("HTML_BLOCKS[0].start", "<prei", None),
    ("HTML_BLOCKS[0].start", "<style", "<style"),
    ("HTML_BLOCKS[0].start", "   <pre", "   <pre"),
    ("HTML_BLOCKS[0].start", "<script", "<script"),
    ("HTML_BLOCKS[0].start", "<textarea", "<textarea"),
    ("HTML_BLOCKS[1].start", "   <!--", "   <!--"),
    ("HTML_BLOCKS[2].start", "   <?", "   <?"),
    ("HTML_BLOCKS[3].start", "<!a", "<!a"),
    ("HTML_BLOCKS[3].start", "   <!X", "   <!X"),
    ("HTML_BLOCKS[4].start", "   <![CDATA[", "   <![CDATA["),
    ("HTML_BLOCKS[5].start", "<p\t", "<p\t"),
    ("HTML_BLOCKS[6].start", "<a\n>", "<a\n>"),
    ("HTML_BLOCKS[6].start", "<a/>", "<a/>"),
    ("HTML_BLOCKS[6].start", "<a>\t", "<a>\t"),
    ("HTML_BLOCKS[6].start", "<a>b", None),
    ("HTML_BLOCKS[6].start", "<aZ>", "<aZ>"),
    ("HTML_BLOCKS[6].start", "<a_>", None),
    ("HTML_BLOCKS[6].start", "</A\t>", "</A\t>"),
    ("HTML_BLOCKS[6].start", "</a->", "</a->"),
    ("HTML_BLOCKS[6].start", "</aZ>", "</aZ>"),
    ("HTML_BLOCKS[6].start", "</za>", "</za>"),
    ("HTML_BLOCKS[6].start", "<a :>", "<a :>"),
    ("HTML_BLOCKS[6].start", "<a _>", "<a _>"),
    ("HTML_BLOCKS[6].start", "   <a>", "   <a>"),
    ("HTML_BLOCKS[6].start", "<a\tb:>", "<a\tb:>"),
    ("HTML_BLOCKS[6].start", "<a \nb>", "<a \nb>"),
    ("HTML_BLOCKS[6].start", "<a b->", "<a b->"),
    ("HTML_BLOCKS[6].start", "<a b.>", "<a b.>"),
    ("HTML_BLOCKS[6].start", "    <a>", None),
    ("HTML_BLOCKS[6].start", "<a b= >", None),
    ("HTML_BLOCKS[6].start", '<a b=">', None),
    ("HTML_BLOCKS[6].start", "<a b='>", None),
    ("HTML_BLOCKS[6].start", "<a b=<>", None),
    ("HTML_BLOCKS[6].start", "<a b==>", None),
    ("HTML_BLOCKS[6].start", "<a b=>>", None),
    ("HTML_BLOCKS[6].start", "<a b=`>", None),
    ("HTML_BLOCKS[6].start", "<A B\t=C>", "<A B\t=C>"),
    ("HTML_BLOCKS[6].start", "<a b=\tc>", "<a b=\tc>"),
    ("HTML_BLOCKS[6].start", '<a b="">', '<a b="">'),
    ("HTML_BLOCKS[6].start", "<a b=''>", "<a b=''>"),
    ("HTML_BLOCKS[6].start", "<a b=@c>", "<a b=@c>"),
    ("HTML_BLOCKS[5].start", "   <div", "   <div"),
    ("HTML_BLOCKS[5].start", "</h1", "</h1"),
]


@pytest.mark.parametrize(("name", "text", "expected"), PATTERN_CASES)
def test_what_each_pattern_matches(name: str, text: str, expected: object) -> None:
    assert _use(name, text) == expected
