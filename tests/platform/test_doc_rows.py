"""`tests/platform/doc_rows.py`: the tests read a table of the documentation as rows, in its list form (ADR-1040) or
still as a table."""

from __future__ import annotations

from tests.platform import doc_rows

LIST = """Intro.

- Code: `a`
  - Where: here,
    and there
  - Class: option
  - Other: left out
    and its continuation too
- Code: `b`
  continued first cell
  - Class:
    rights
- Codex: not an entry
  - Class: x

- Code: `c`
Text after the list.
"""


def test_entries_of_a_list() -> None:
    assert doc_rows.entries(LIST, "Code", ("Where", "Class")) == [
        {"Code": "`a`", "Where": "here, and there", "Class": "option"},
        {"Code": "`b` continued first cell", "Class": "rights"},
        {"Code": "`c`"},
    ]


def test_entries_of_a_table_and_of_a_nested_list() -> None:
    text = "| Code | Class |\n|---|---|\n| `a` \\| `b` | option |\n| `c` | |\n\n- x\n  - Code: `d`\n    - Class: y\n"
    found = doc_rows.entries(text, "Code", ("Class",))
    assert found == [{"Code": "`a` | `b`", "Class": "option"}, {"Code": "`c`"}, {"Code": "`d`", "Class": "y"}]
    assert [doc_rows.cells(entry, ("Code", "Class")) for entry in found] == [
        ["`a` | `b`", "option"],
        ["`c`", ""],
        ["`d`", "y"],
    ]


def test_listed_keeps_everything_else() -> None:
    assert doc_rows.listed("a\n\n| X |\n|---|\n| y |\n\nb") == "a\n\n- X: y\n\nb"
