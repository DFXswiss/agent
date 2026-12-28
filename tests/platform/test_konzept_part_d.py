"""U-DOC-konzept-d (ADR-835, ADR-1040): the open deviations of KONZEPT.md part D (`#d-offen`) are one list.

A squash merge of #835 lost three rows of the former table and left a blank line between two rows, which ends a
Markdown table: the rows after it render as text and no reader sees them as open deviations. Since ADR-1040 the
deviations are a list with one entry per deviation (its former first cell `Regel / Stelle`, the other cells nested
under it). This test checks that (a) the entries follow each other without a blank or foreign line in between, (b)
every row a spec or ADR names as "KONZEPT part D, row E-NN <name>" exists, and (c) every rule of part B whose
implementation sends the reader to the open deviations (a link to `#d-offen` in its item `Umsetzung`) has an entry of
its own.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.platform import doc_rows

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs" / "platform"
KONZEPT = DOCS / "KONZEPT.md"

DASH = "\N{EN DASH}"
TABLE_ANCHOR = '<a id="d-offen"></a>'
FIRST = "Regel / Stelle"
ENTRY = f"- {FIRST}:"
RULE_HEADING_RE = re.compile(r"^### (E-\d{2,3}) " + DASH + r" \S", re.MULTILINE)
# "KONZEPT part D, row E-62 Telegram-Brücke)" - the name runs up to the closing parenthesis, comma, semicolon, table
# cell or end of the line. A mention wrapped over lines of one paragraph is matched after `unwrap`, so the name is the
# same on one line or on several, and never runs on into the next paragraph, list item, heading or table row.
NAMED_ROW_RE = re.compile(r"KONZEPT part D, row (E-\d{2,3}) ([^);,|\n]+)")
# A line break inside a paragraph: the next line is no blank line and starts no list item, heading, quote or table row.
WRAP_RE = re.compile(r"(?<=\S)[ \t]*\n[ \t]*(?![\s|#>*+-]|\d+\. )")
ROW_RULE_RE = re.compile(r"\[(E-\d{2,3})\]\(#e-\d{2,3}\)")
UMSETZUNG = "\n- **Umsetzung:**"


def table_rows(text: str) -> tuple[list[str], list[str]]:
    """(first cells, problems) of the open deviations below the `d-offen` anchor, one list entry per deviation
    (ADR-1040; `doc_rows`): every line from the first entry up to the next heading or anchor; a line between two
    entries that belongs to none (a blank line, an unindented line) is a problem, as a blank line between two rows ended
    the former table."""
    start = text.index(TABLE_ANCHOR)
    lines = text[start:].split("\n")
    first = next(index for index, line in enumerate(lines) if line.startswith(ENTRY))
    block: list[str] = []
    for line in lines[first:]:
        if line.startswith(("#", "<a ")):
            break
        block.append(line)
    while block and not block[-1].startswith((ENTRY, " ")):
        block.pop()
    problems = [
        f"line {index + 1} of the list is no part of an entry: {line!r}"
        for index, line in enumerate(block)
        if not line.startswith((ENTRY, "  "))
    ]
    return [entry[FIRST] for entry in doc_rows.entries("\n".join(block), FIRST)], problems


def unwrap(text: str) -> str:
    """`text` with every line break inside a paragraph made one space (`WRAP_RE`)."""
    return WRAP_RE.sub(" ", text)


def named_row_problems(sources: dict[str, str], rows: list[str]) -> list[str]:
    """Every "KONZEPT part D, row E-NN <name>" of a source, also one wrapped over lines (`unwrap`), has a row whose
    first cell starts with the rule's link and the name."""
    cells = rows
    problems = []
    for name, text in sorted(sources.items()):
        for match in NAMED_ROW_RE.finditer(unwrap(text)):
            rule, title = match.group(1), " ".join(match.group(2).split())
            wanted = f"[{rule}](#{rule.lower()}) {title}"
            if not any(cell.startswith(wanted) for cell in cells):
                problems.append(f"{name}: part D has no row {rule} {title}")
    return problems


def rule_row_problems(text: str, rows: list[str]) -> list[str]:
    """Every rule of part B whose implementation (its item `Umsetzung`) links to `#d-offen` is named in the first cell
    of a row. A link in another item (`Bezug`) may point to the deviations of another rule."""
    named = {rule for row in rows for rule in ROW_RULE_RE.findall(row)}
    matches = list(RULE_HEADING_RE.finditer(text))
    problems = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.end() : end].split("\n## ", 1)[0]
        implementation = body.partition(UMSETZUNG)[2].split("\n- **", 1)[0]
        if "(#d-offen)" in implementation and match.group(1) not in named:
            problems.append(f"{match.group(1)} links to the open deviations but part D has no row of it")
    return problems


def sources() -> dict[str, str]:
    paths = sorted([*(DOCS / "spec").glob("*.md"), *(DOCS / "adr").glob("*.md")])
    return {str(path.relative_to(DOCS)): path.read_text(encoding="utf-8") for path in paths}


def test_part_d_table_is_one_table() -> None:
    rows, problems = table_rows(KONZEPT.read_text(encoding="utf-8"))
    assert rows
    assert problems == []


def test_rows_the_specs_name_exist() -> None:
    rows, _ = table_rows(KONZEPT.read_text(encoding="utf-8"))
    found = sources()
    assert any(NAMED_ROW_RE.search(text) for text in found.values())
    assert named_row_problems(found, rows) == []


def test_rules_that_send_to_part_d_have_a_row() -> None:
    text = KONZEPT.read_text(encoding="utf-8")
    rows, _ = table_rows(text)
    assert rule_row_problems(text, rows) == []


def test_telegram_rows_of_adr_835_exist() -> None:
    """The row of the Telegram bridge (E-62, spec/02-data-model.md). The row of step 2 (E-69, ADR-835) is closed:
    ADR-908 decided D-835-2, and ADR-912 lets the orchestrator open an attached picture itself."""
    cells, _ = table_rows(KONZEPT.read_text(encoding="utf-8"))
    assert "[E-62](#e-62) Telegram-Brücke des gehosteten Orchestrators" in cells
    assert "[E-69](#e-69) Schritt 2: Dateien über Telegram" not in cells


TABLE = (
    "x\n" + TABLE_ANCHOR + "\n\n### Offene Abweichungen\n\nStand.\n\n"
    "- Regel / Stelle: [E-01](#e-01) Eins\n  - Gebauter Stand heute: a\n  - Schließt: b\n{gap}"
    '- Regel / Stelle: [E-02](#e-02) Zwei\n  - Gebauter Stand heute: a\n  - Schließt:\n    b\n\n<a id="d-next"></a>\n'
)


def test_table_rows_find_a_gap() -> None:
    rows, problems = table_rows(TABLE.format(gap=""))
    assert rows == ["[E-01](#e-01) Eins", "[E-02](#e-02) Zwei"]
    assert problems == []
    rows, problems = table_rows(TABLE.format(gap="\n"))
    assert len(rows) == 2
    assert problems == ["line 4 of the list is no part of an entry: ''"]
    _, problems = table_rows(TABLE.format(gap="Text.\n"))
    assert problems == ["line 4 of the list is no part of an entry: 'Text.'"]


def test_table_ends_at_a_heading() -> None:
    rows, problems = table_rows(TABLE.format(gap="").replace('<a id="d-next"></a>', "## Next"))
    assert len(rows) == 2
    assert problems == []


def test_named_row_problems() -> None:
    rows, _ = table_rows(TABLE.format(gap=""))
    sources = {"b.md": "(KONZEPT part D, row E-02 Zwei)", "a.md": "KONZEPT part D, row E-01 Drei; more"}
    assert named_row_problems(sources, rows) == ["a.md: part D has no row E-01 Drei"]


def test_named_row_wrapped_over_lines() -> None:
    """A mention wrapped inside a paragraph is one name; a line break before a new block ends the name."""
    rows, _ = table_rows(TABLE.format(gap="").replace("Zwei\n", "Zwei Worte\n", 1))
    wrapped = {"a.md": "see (KONZEPT part D, row\nE-02 Zwei\n   Worte) here"}
    assert named_row_problems(wrapped, rows) == []
    wrong = {"a.md": "see (KONZEPT part D, row E-02 Zwei\nAndere) here"}
    assert named_row_problems(wrong, rows) == ["a.md: part D has no row E-02 Zwei Andere"]
    ended = {
        "a.md": "KONZEPT part D, row E-02 Zwei Worte\n\nNext paragraph.",
        "b.md": "KONZEPT part D, row E-02 Zwei Worte\n- a list item",
        "c.md": "| KONZEPT part D, row E-02 Zwei Worte | x |\n| y | z |",
    }
    assert named_row_problems(ended, rows) == []


def test_unwrap() -> None:
    text = "a\n  b\n\nc\n- d\n| e\n# f\n> g\n* h\n+ i\n1. j\nk"
    assert unwrap(text) == "a b\n\nc\n- d\n| e\n# f\n> g\n* h\n+ i\n1. j k"


def test_rule_row_problems() -> None:
    rows, _ = table_rows(TABLE.format(gap=""))
    text = (
        "### E-01 " + DASH + " One\n\n- **Umsetzung:** offen ([Offene Abweichungen](#d-offen))\n\n"
        "### E-03 " + DASH + " Three\n\n- **Umsetzung:** teils,\n  see ([Offene Abweichungen](#d-offen))\n"
        "- **Weiter:** x\n\n"
        "### E-04 " + DASH + " Four\n\n- **Bezug:** [Offene Abweichungen](#d-offen)\n- **Umsetzung:** gebaut\n"
        "- **Weiter:** [x](#d-offen)\n\n## Teil C\n\n- **Umsetzung:** [x](#d-offen)\n"
    )
    assert rule_row_problems(text, rows) == ["E-03 links to the open deviations but part D has no row of it"]
