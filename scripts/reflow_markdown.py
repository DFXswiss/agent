"""Reflow Markdown files into the layout of ADR-1040, and merge a conflicting file of an older branch at sentence level.

    python3 scripts/reflow_markdown.py FILE ...                 reflow the files in place
    python3 scripts/reflow_markdown.py --verify REV FILE ...    compare the files with their text at REV
    python3 scripts/reflow_markdown.py --resolve FILE ...       during a merge: merge the files sentence by sentence

Reflow (`reflow`) changes the line breaks and the prefix of lazy continuation lines only, never the text:

1. A table that breaks `table-prose` or `line-length` of `scripts/check_markdown.py` and is no data table becomes a
   list, one entry per row: `<header>: <cell>` of the first column, and every other non-empty cell as a nested entry
   `<header>: <cell>` (the cell alone where its header is empty). An escaped pipe `\\|` becomes `|`, as the table
   showed it, and a pipe inside a code span stays inside its cell (`row_cells`).
2. A prose line with a sentence boundary is split there, one sentence per line; the next line keeps the block quote
   markers and the indentation of the list item's content.
3. A prose line still longer than `LINE_BOUND` is split at the last clause boundary that fits (`CLAUSE_CLASSES`): after
   `;`, then `:`, then `,`, then before an en or em dash between spaces, then at any space, and as the last resort at
   a space inside a code span (whose line breaks render as spaces); never inside a link destination or an HTML tag,
   never behind a backslash and never where the next line would start a block of its own (a hyphen between spaces
   would start a list item).
4. A lazy continuation line (a line of a paragraph in a list item or block quote without that container's indentation
   or markers) gets the prefix of its paragraph's continuation lines, unless it would then become a setext underline
   or a table's delimiter row or it starts with an HTML tag (`may_indent`); it renders the same, and a later reflow of
   an older version of the file then gives the same lines as the converted file.

Headings, code, HTML blocks, front matter and link reference definitions stay as they are.

Recipe for a branch that conflicts with the conversion (ADR-1040 section 4): merge `develop` into the branch as usual,
then run `python3 scripts/reflow_markdown.py --resolve <file>...` at the root of the repository with every conflicting
Markdown file. It reads the three sides of each file from git's index (base, ours, theirs), reflows each of them and
merges them again with `git merge-file`: a change of the branch and a change of `develop` in different sentences then
merge without conflict; what remains is a conflict of the same sentence, marked as usual. Lines of the branch that
merged without a conflict keep their old form: run `python3 scripts/check_markdown.py` and reflow every file it names
(`python3 scripts/reflow_markdown.py <file>...`). Check the result, `git add` the files and commit the merge.
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType


def _sibling(name: str) -> ModuleType:
    """A script next to this one (`scripts/` is no package and not on mypy's path)."""
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = _sibling("check_markdown")

# Break classes of a line that is too long, best first: after `;`, after `:`, after `,`, before a dash between spaces
# (`DASHES`), any space, a space inside a code span.
CLAUSE_CLASSES = (";", ":", ",", "dash", "space", "code")
# en dash and em dash; a line never starts with a hyphen between spaces, which would start a list item
DASHES = ("\u2013", "\u2014")
SPACE_RE = re.compile(r"[ \t]+")


def continuation(prefix: str) -> str:
    """The prefix of a new line of the same paragraph: block quote markers stay, list markers become spaces."""
    return "".join(char if char in "> \t" else " " for char in prefix)


def needs_list(rows: Sequence[str]) -> bool:
    """A table (its lines without their prefix) breaks `line-length` or `table-prose`."""
    for row in rows:
        if len(row) > check.LINE_BOUND:
            return True
        if not check.DELIMITER_ROW_RE.match(row) and any(
            len(cell) > check.CELL_BOUND or check.boundaries(cell) for cell in check.cells(row)
        ):
            return True
    return False


def row_cells(row: str, count: int) -> list[str]:
    """The `count` cells of a body row, losing no text. Where the row has more cells than the header, a pipe inside a
    code span does not separate cells: GitHub separates them and drops the cells beyond the header's, so such text was
    in the file but not on the page. What is still left over joins the last cell as it stands in the row."""
    values = check.cells(row)
    if len(values) > count:
        code = check.code_spans(row)
        row = "".join("\0" if char == "|" and code[index] else char for index, char in enumerate(row))
        values = check.cells(row)
    if len(values) > count:
        stripped = row.strip()
        separators = [i for i, char in enumerate(stripped) if char == "|" and not check._escaped(stripped, i)]
        rest = stripped[separators[count - 1 + (1 if stripped.startswith("|") else 0) - 1] + 1 :]
        if stripped.endswith("|") and not check._escaped(stripped, len(stripped) - 1):
            rest = rest[:-1]
        values = [*values[: count - 1], rest.strip()]
    return [value.replace("\0", "|") for value in values] + [""] * (count - len(values))


def table_as_list(prefix: str, rows: Sequence[str]) -> list[str]:
    """The lines of the list of a table; `rows` are the table's lines without `prefix` (header, delimiter, body)."""
    header = [cell.replace("\\|", "|") for cell in check.cells(rows[0])]
    lines: list[str] = []
    for row in rows[2:]:
        values = [cell.replace("\\|", "|") for cell in row_cells(row, len(header))]
        for column, (label, value) in enumerate(zip(header, values, strict=True)):
            entry = f"{label}: {value}" if label else value
            if column == 0:
                lines.append(f"{prefix}- {entry}".rstrip())
            elif value:
                lines.append(f"{prefix}  - {entry}")
    return lines


def tables_as_lists(text: str, path: str = "") -> str:
    """`text` with every table that holds prose turned into a list (step 1 of `reflow`), except the data tables of the
    file `path` (`DATA_TABLES` of the check)."""
    lines = check.scan(text)
    keep, _missing = check.data_rows(path, lines)
    replaced: dict[int, list[str]] = {}
    for block in check.tables(lines):
        first, last = block[0], block[-1]
        rows = [row.text[row.start :] for row in block]
        if first.number in keep or not needs_list(rows):
            continue
        prefix = first.text[: first.start]
        replaced[first.number] = table_as_list(prefix, rows)
        if last.number < len(lines) and lines[last.number].kind != "blank":
            replaced[first.number].append(continuation(prefix).rstrip())
        replaced.update({row.number: [] for row in block[1:]})
    out = [part for line in lines for part in replaced.get(line.number, [line.text])]
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _starts_block(rest: str) -> bool:
    """A new paragraph line with `rest` as its content would start a block of its own, underline the paragraph or look
    like a table row; any list item counts, also one that could not interrupt the paragraph in its own container (`2.`
    after the item `1.`), so that a break never depends on whether the new line continues every container."""
    return check.block_start(rest) or bool(check.SETEXT_RE.match(rest)) or rest.startswith("|")


def _clause_class(content: str, position: int) -> str:
    """The break class of the whitespace that starts at `position`."""
    before = content[position - 1]
    if before in ";:,":
        return str(before)
    after = content[position:].lstrip(" \t")
    return "dash" if after[:1] in DASHES and after[1:2] in (" ", "") else "space"


def _rank(kind: str, long_enough: bool) -> int:
    """The order in which break classes are tried; a break that leaves a first part of at most a third of the room
    comes after every other break of a normal class, and a space inside a code span after all of them."""
    order = CLAUSE_CLASSES.index(kind)
    return order + len(CLAUSE_CLASSES) * (2 if kind == "code" else 0 if long_enough else 1)


def breaks(content: str, mask: Sequence[bool], code: Sequence[bool]) -> dict[int, tuple[int, str]]:
    """The whitespace runs of `content` a line may break at: start -> (end, break class)."""
    found: dict[int, tuple[int, str]] = {}
    for space in SPACE_RE.finditer(content):
        start, end = space.span()
        if start == 0 or end == len(content) or content[start - 1] == "\\" or _starts_block(content[end:]):
            continue
        if not mask[start]:
            found[start] = (end, _clause_class(content, start))
        elif code[start]:
            found[start] = (end, "code")
    return found


def split_points(
    content: str, mask: Sequence[bool], code: Sequence[bool], width: int, first_width: int
) -> list[tuple[int, int]]:
    """Where to break `content`, as whitespace runs (start, end): at every sentence boundary, then within a part that is
    longer than its line allows at the best break that fits (`_rank`). `mask` marks the protected characters, `code`
    those of code spans; `first_width` is the room of the first line, `width` that of every following line."""
    spaces = breaks(content, mask, code)
    points: list[tuple[int, int]] = []
    start, room = 0, first_width
    for end, following in [*check.boundaries(content, mask), (len(content), len(content))]:
        while end - start > room:
            fitting = [space for space in spaces if start < space <= start + room]
            later = [space for space in spaces if start + room < space < end]
            if not fitting and not later:
                break
            # when nothing fits, a token longer than the room ends its line, so that it stands on a line of its own
            best = min(fitting, key=lambda s: (_rank(spaces[s][1], s - start > room // 3), -s)) if fitting else later[0]
            points.append((best, spaces[best][0]))
            start, room = spaces[best][0], width
        if following < len(content):
            points.append((end, following))
            start, room = following, width
    return points


def may_indent(content: str) -> bool:
    """A lazy continuation line with `content` may take the prefix of its paragraph: it would not become a setext
    underline or the delimiter row of a table, and it starts with no HTML tag (an anchor line such as
    `<a id="a-1"></a>` stays at the start of the line, where documents and their tests keep it)."""
    return not (content.startswith("<") or check.SETEXT_RE.match(content) or check.DELIMITER_ROW_RE.match(content))


def reflow(text: str, path: str = "") -> str:
    """`text` (of the file `path`) in the layout of ADR-1040: tables of prose as lists, one sentence per line, no prose
    line too long, and every lazy continuation line with the prefix of its paragraph (`may_indent`)."""
    text = tables_as_lists(text, path)
    lines = check.scan(text)
    masks = dict(check.prose_lines(lines))
    codes = dict(check.prose_lines(lines, check.code_spans))
    firsts: dict[int, str] = {}  # paragraph -> the prefix of a continuation line of its first line
    out: list[str] = []
    for line in lines:
        if line.kind != "prose":
            out.append(line.text)
            continue
        prefix, content = line.text[: line.start], line.text[line.start :]
        first = firsts.setdefault(line.paragraph, continuation(prefix))
        if line.lazy and may_indent(content):
            prefix = first
        follow = continuation(prefix)
        room = check.LINE_BOUND - len(follow)
        start, current = 0, prefix
        for end, following in split_points(content, masks[line], codes[line], room, check.LINE_BOUND - len(prefix)):
            out.append((current + content[start:end]).rstrip(" \t"))
            start, current = following, follow
        out.append(current + content[start:])
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def normalized(text: str) -> str:
    """The text of `text` without its line structure: the content of every line (prose behind its block quote and
    list markers), joined, with every run of whitespace as one space."""
    parts = [line.text[line.start :] if line.kind == "prose" else line.text for line in check.scan(text)]
    return " ".join(" ".join(parts).split())


def verify(before: str, after: str, path: str = "") -> list[str]:
    """What differs between `before` and `after` (of the file `path`) apart from the layout: empty when only line
    breaks changed (and tables of prose became lists, `tables_as_lists`)."""
    expected = normalized(tables_as_lists(before, path))
    actual = normalized(after)
    if expected == actual:
        return []
    pairs = zip(expected, actual, strict=False)
    at = next((index for index, (left, right) in enumerate(pairs) if left != right), min(len(expected), len(actual)))
    return [f"text differs at character {at}: {expected[at : at + 60]!r} != {actual[at : at + 60]!r}"]


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False)


def resolve(path: str, root: Path) -> bool:
    """Merge the conflicting file `path` again with all three sides reflowed; True when no conflict remains."""
    sides = []
    for stage in (1, 2, 3):
        shown = _git("show", f":{stage}:{path}", cwd=root)
        if shown.returncode != 0:
            print(f"{path}: no stage {stage} in the index (no conflict of content); left as it is", file=sys.stderr)
            return False
        sides.append(reflow(shown.stdout, path))
    with tempfile.TemporaryDirectory() as directory:
        names = []
        for label, side in zip(("base", "ours", "theirs"), sides, strict=True):
            name = Path(directory) / label
            name.write_text(side, encoding="utf-8")
            names.append(str(name))
        labels = ("-L", "ours", "-L", "base", "-L", "theirs")
        merged = _git("merge-file", "-p", *labels, names[1], names[0], names[2], cwd=root)
    (root / path).write_text(merged.stdout, encoding="utf-8")
    print(f"{path}: {'merged' if merged.returncode == 0 else f'{merged.returncode} conflict(s) left'}")
    return merged.returncode == 0


def _verify_file(name: str, rev: str, root: Path) -> list[str]:
    shown = _git("show", f"{rev}:{name}", cwd=root)
    if shown.returncode != 0:
        return [f"{name}: missing at {rev}"]
    return [f"{name}: {problem}" for problem in verify(shown.stdout, (root / name).read_text(encoding="utf-8"), name)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reflow Markdown files into the layout of ADR-1040.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--verify", metavar="REV")
    group.add_argument("--resolve", action="store_true")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    if args.resolve:
        results = [resolve(name, args.root) for name in args.files]
        return 0 if all(results) else 1
    if args.verify:
        problems = [problem for name in args.files for problem in _verify_file(name, args.verify, args.root)]
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    for name in args.files:
        path = args.root / name
        current = path.read_text(encoding="utf-8")
        result = reflow(current, name)
        if result != current:
            path.write_text(result, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
