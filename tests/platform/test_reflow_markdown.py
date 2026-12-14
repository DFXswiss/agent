"""`scripts/reflow_markdown.py`: the conversion into the layout of ADR-1040 and the sentence-level merge of a branch.

Every step of the reflow is shown on a small text, together with what it leaves alone; the result of every case passes
`scripts/check_markdown.py`, keeps the text (`verify`) and does not change when it is reflowed again. The merge runs
in small git repositories in `tmp_path`.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "reflow_markdown.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("reflow_markdown", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["reflow_markdown"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _script()
CHECK = TOOL.check
EN_DASH = "\N{EN DASH}"
EM_DASH = "\N{EM DASH}"


def reflowed(text: str, path: str = "a.md") -> str:
    """The reflow of `text`, checked: no finding, the same text, idempotent."""
    result: str = TOOL.reflow(text, path)
    assert list(CHECK.findings(path, result)) == []
    assert TOOL.verify(text, result, path) == []
    assert TOOL.reflow(result, path) == result
    return result


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("One. Two! Three?\n", "One.\nTwo!\nThree?\n"),
        ("One.  Two\n", "One.\nTwo\n"),
        ("- One. Two.\n", "- One.\n  Two.\n"),
        ("10. One. Two.\n", "10. One.\n    Two.\n"),
        ("> One. Two.\n", "> One.\n> Two.\n"),
        ("> - One. Two.\n", "> - One.\n>   Two.\n"),
        ("Lazy\ncontinuation. Here\n", "Lazy\ncontinuation.\nHere\n"),
        ("No newline. At the end", "No newline.\nAt the end"),
        ("# One. Two\n\n    One. Two\n\n```\nOne. Two\n```\n", "# One. Two\n\n    One. Two\n\n```\nOne. Two\n```\n"),
        ("Short | facts\n---|---\na | b\n", "Short | facts\n---|---\na | b\n"),
    ],
)
def test_sentences(text: str, expected: str) -> None:
    assert reflowed(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # a lazy continuation line takes the prefix of its paragraph, also behind a break in the same line
        ("- One.\nTwo. Three.\n", "- One.\n  Two.\n  Three.\n"),
        ("1. a\n2. b\nlazy\n", "1. a\n2. b\n   lazy\n"),
        ("> - a\n> b\nc\n", "> - a\n>   b\n>   c\n"),
        ("> a\nb\n", "> a\n> b\n"),
        # not where it would become a setext underline or a table's delimiter row
        ("- a\n===\n", "- a\n===\n"),
        ("- a | b\n--|--\n", "- a | b\n--|--\n"),
        # nor an anchor line, which documents keep at the start of the line
        ('- a\n<a id="a-2"></a>\n', '- a\n<a id="a-2"></a>\n'),
        # a line that continues every container keeps its indentation
        ("- a\n    b\n", "- a\n    b\n"),
    ],
)
def test_a_lazy_line_gets_the_prefix_of_its_paragraph(text: str, expected: str) -> None:
    assert reflowed(text) == expected
    assert all(not line.lazy or not TOOL.may_indent(line.text[line.start :]) for line in CHECK.scan(expected))


def test_a_long_sentence_breaks_at_the_best_clause() -> None:
    part = "word " * 60  # 300 characters
    text = f"{part}a, {part}b; {part}end.\n"
    assert reflowed(text).splitlines() == [f"{part}a,", f"{part}b;", f"{part}end."]


@pytest.mark.parametrize(
    ("separator", "first"),
    [(": ", "x" * 200 + ":"), (", ", "x" * 200 + ","), (f" {EN_DASH} ", "x" * 200), (f" {EM_DASH} ", "x" * 200)],
)
def test_the_break_classes(separator: str, first: str) -> None:
    text = f"{'x' * 200}{separator}{'y ' * 150}z\n"
    assert reflowed(text).splitlines()[0] == first


def test_a_hyphen_between_spaces_is_no_break_because_it_would_start_a_list_item() -> None:
    lines = reflowed(f"{'x' * 200} - {'y ' * 150}z\n").splitlines()
    assert lines[0].startswith("x" * 200 + " - y")
    assert len(lines[0]) == 400


def test_a_break_never_leaves_a_short_first_part_when_a_later_one_fits() -> None:
    lines = reflowed("a; " + "word " * 120 + "end\n").splitlines()
    assert lines[0] != "a;"
    assert len(lines[0]) > 133


@pytest.mark.parametrize(("first", "semicolon"), [(133, False), (134, True)])
def test_a_better_break_must_leave_more_than_a_third_of_the_room(first: int, semicolon: bool) -> None:
    """A `;` that leaves a first part of at most 133 characters (a third of 400) ranks behind a later `,`."""
    text = "x" * (first - 1) + "; " + "y" * 200 + ", " + "z " * 100 + "end.\n"
    line = reflowed(text).splitlines()[0]
    assert line == ("x" * (first - 1) + ";" if semicolon else "x" * (first - 1) + "; " + "y" * 200 + ",")


def test_a_break_inside_a_code_span_is_the_last_resort() -> None:
    code = "`" + "x" * 300 + " " + "y" * 300 + "`"
    assert reflowed(f"See {code} here\n").splitlines() == ["See", "`" + "x" * 300, "y" * 300 + "` here"]


def test_a_token_longer_than_a_line_stands_alone() -> None:
    url = "https://x.y/" + "a" * 450
    assert reflowed(f"See {url} and more\n").splitlines() == ["See", url, "and more"]
    assert TOOL.reflow(f"{url}\n") == f"{url}\n"
    # a sentence longer than a line without a space of its own ends at its boundary, once
    assert reflowed("x" * 450 + ". Next\n") == "x" * 450 + ".\nNext\n"


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("a - b", {3: (4, "space")}),
        ("a # b", {3: (4, "space")}),
        ("a | b", {3: (4, "space")}),
        ("a > b", {3: (4, "space")}),
        ("a 1. b", {4: (5, "space")}),
        # a line that starts with a later number or an empty item is no break either: after a list item's paragraph it
        # would be the next item
        ("a 2. b", {4: (5, "space")}),
        ("a -", {}),
        ("a ===", {}),
        ("a\\ b", {}),
        # no break at the start or the end of the content
        (" a b ", {2: (3, "space")}),
        (f"a; b: c, d {EN_DASH} e", {2: (3, ";"), 5: (6, ":"), 8: (9, ","), 10: (11, "dash"), 12: (13, "space")}),
        # a dash behind a run of a space and a tab; a letter before or after the run is no clause boundary
        (f"a \t{EN_DASH} b", {1: (3, "dash"), 4: (5, "space")}),
        (f"a X{EN_DASH} b", {1: (2, "space"), 4: (5, "space")}),
        ("aX b", {2: (3, "space")}),
    ],
)
def test_no_break_where_the_next_line_would_start_a_block_or_behind_a_backslash(
    content: str, expected: dict[int, tuple[int, str]]
) -> None:
    mask = [False] * len(content)
    assert TOOL.breaks(content, mask, mask) == expected


def test_breaks_skip_protected_spaces_that_are_no_code() -> None:
    content = "a [b](c 'd e') f"
    mask = CHECK.protected(content)
    assert sorted(TOOL.breaks(content, mask, CHECK.code_spans(content))) == [1, 14]


def test_the_ranks_of_the_break_classes() -> None:
    assert [TOOL._rank(kind, True) for kind in TOOL.CLAUSE_CLASSES] == [0, 1, 2, 3, 4, 17]
    assert TOOL._rank(";", False) == 6
    assert TOOL._clause_class(f"a {EN_DASH}b", 1) == "space"
    assert TOOL._clause_class(f"a {EN_DASH}", 1) == "dash"


TABLE = """Intro
| Endpoint | Right | Request → Response |
|---|---|---|
| `POST /v1/tasks` | wg:write | `{a\\|b}` → `{c}`. The second sentence. |
| `GET /x` | | `{x|"y"}` → done |
# Next
"""


def test_a_table_of_prose_becomes_a_list() -> None:
    assert reflowed(TABLE) == (
        "Intro\n"
        "- Endpoint: `POST /v1/tasks`\n"
        "  - Right: wg:write\n"
        "  - Request → Response: `{a|b}` → `{c}`.\n"
        "    The second sentence.\n"
        "- Endpoint: `GET /x`\n"
        '  - Request → Response: `{x|"y"}` → done\n'
        "\n"
        "# Next\n"
    )


def test_a_table_in_a_list_item_and_at_the_end() -> None:
    text = "- item\n\n  | A | |\n  |---|---|\n  | a | One. Two. |"
    assert reflowed(text) == "- item\n\n  - A: a\n    - One.\n      Two."


def test_a_short_table_and_a_data_table_stay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CHECK, "DATA_TABLES", {("d.md", "| A | B |"): "tests/test_d.py"})
    table = "| A | B |\n|---|---|\n| One. Two. | b |\n"
    assert TOOL.reflow(table, "d.md") == table
    assert TOOL.reflow(table, "e.md") == "- A: One.\n  Two.\n  - B: b\n"


@pytest.mark.parametrize(
    ("rows", "needs"),
    [
        (["| a | b |", "|---|---|", "| c | d |"], False),
        (["| a | b |", "|" + "-" * 401 + "|---|", "| c | d |"], True),
        (["| a | b |", "|---|---|", "| " + "c" * 121 + " | d |"], True),
        (["| a | b |", "|---|---|", "| c | One. Two. |"], True),
        # the delimiter row's cells are no prose, however long
        (["| a |", "|" + "-" * 130 + "|", "| b |"], False),
    ],
)
def test_needs_list(rows: list[str], needs: bool) -> None:
    assert TOOL.needs_list(rows) is needs


def test_a_cell_of_exactly_the_bound_needs_no_list() -> None:
    assert TOOL.needs_list(["| a | b |", "|---|---|", "| " + "c" * 120 + " | d |"]) is False


def test_a_row_of_exactly_the_bound_needs_no_list() -> None:
    row = "| " + " | ".join(["c" * 95] * 3 + ["c" * 102]) + " |"
    assert len(row) == 400
    assert TOOL.needs_list([row]) is False
    assert TOOL.needs_list([row[:-2] + "c |"]) is True


def test_every_table_of_a_file_is_converted() -> None:
    text = "| A | B |\n|---|---|\n| a | b |\n\n| C | D |\n|---|---|\n| One. Two. | d |\n"
    assert reflowed(text) == "| A | B |\n|---|---|\n| a | b |\n\n- C: One.\n  Two.\n  - D: d\n"


def test_an_escaped_pipe_of_a_header_becomes_a_pipe() -> None:
    assert reflowed("| A \\| B | C |\n|---|---|\n| One. Two. | c |\n") == "- A | B: One.\n  Two.\n  - C: c\n"


def test_a_row_without_a_pipe_in_a_table_of_one_column() -> None:
    assert reflowed("| A |\n|---|\nOne. Two.\n") == "- A: One.\n  Two.\n"


def test_a_continuation_line_leaves_room_for_its_prefix() -> None:
    """The second line of a list item has two characters of indentation, so its content has 398 characters of room."""
    lines = reflowed("- " + "x" * 390 + " " + "y" * 397 + " zz\n").splitlines()
    assert lines == ["- " + "x" * 390, "  " + "y" * 397, "  zz"]


def test_the_third_of_the_room_counts_from_the_start_of_each_line() -> None:
    """On the second line too, a `;` 50 characters in ranks behind a later `,`."""
    text = "a" * 399 + " " + "b" * 50 + "; " + "c" * 200 + ", " + "d " * 100 + "end.\n"
    assert reflowed(text).splitlines()[1] == "b" * 50 + "; " + "c" * 200 + ","


def test_a_break_keeps_the_last_character_before_the_space() -> None:
    assert reflowed("x" * 300 + "X " + "y" * 200 + "\n").splitlines()[0] == "x" * 300 + "X"


def test_main_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        TOOL.main(["--help"])
    out = capsys.readouterr().out
    assert "\nReflow Markdown files into the layout of ADR-1040.\n" in out
    assert "--verify REV" in out


def test_a_first_line_leaves_room_for_its_marker() -> None:
    assert [len(line) for line in reflowed("- " + "x" * 397 + " yy\n").splitlines()] == [399, 4]


def test_a_part_whose_spaces_all_fit_is_broken_at_the_last() -> None:
    assert reflowed("x" * 300 + " " + "y" * 200 + "\n") == "x" * 300 + "\n" + "y" * 200 + "\n"


def test_a_converted_table_before_a_blank_line_gets_no_second_one() -> None:
    assert reflowed("| A |\n|---|\n| One. Two. |\n\nText\n") == "- A: One.\n  Two.\n\nText\n"


def test_a_break_takes_the_whole_run_of_whitespace() -> None:
    """A run of two spaces that starts at the end of the room: the next line starts behind both."""
    assert reflowed("x" * 400 + "  y\n") == "x" * 400 + "\ny\n"


@pytest.mark.parametrize(
    ("row", "count", "expected"),
    [
        ("| a | b |", 2, ["a", "b"]),
        ("| a |", 2, ["a", ""]),
        ("| a | `b|c` |", 2, ["a", "`b|c`"]),
        ("| a | b | c | d |", 2, ["a", "b | c | d"]),
        ("a | b | c \\|", 2, ["a", "b | c \\|"]),
        ("| a | `x|y` | c | d |", 3, ["a", "`x|y`", "c | d"]),
        # as many cells as the header: GitHub splits at the pipe in the code span, and so does the list
        ("| a | `x|y` |", 3, ["a", "`x", "y`"]),
        ("|a|b|c|", 2, ["a", "b|c"]),
        # a row without its last pipe keeps its last character
        ("| a | b | c", 2, ["a", "b | c"]),
        # an escaped pipe separates no cells when the rest joins the last cell
        ("| a \\| x | b | c |", 2, ["a \\| x", "b | c"]),
    ],
)
def test_row_cells_lose_no_text(row: str, count: int, expected: list[str]) -> None:
    assert TOOL.row_cells(row, count) == expected


def test_continuation() -> None:
    assert TOOL.continuation("> 1. ") == ">    "
    assert TOOL.continuation("\t- ") == "\t  "


def test_verify_names_a_changed_text() -> None:
    assert TOOL.verify("One. Two.\n", "One.\nTwo.\n") == []
    assert TOOL.verify("One. Two.\n", "One.\nThree.\n") == ["text differs at character 6: 'wo.' != 'hree.'"]
    assert TOOL.verify("One. Two.\n", "One.\n") == ["text differs at character 4: ' Two.' != ''"]
    # each side shows the 60 characters from the difference on
    assert TOOL.verify("x" * 70 + "\n", "y" * 70 + "\n") == [
        f"text differs at character 0: {'x' * 60!r} != {'y' * 60!r}"
    ]


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], check=False, capture_output=True, text=True)
    return done.stdout


def _repo(tmp_path: Path, base: str, ours: str, theirs: str) -> Path:
    """A repository whose branch `ours` conflicts with `theirs` in `a.md` (both changed the one line of `base`)."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "theirs")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")
    (root / "a.md").write_text(base)
    (root / "b.md").write_text("b\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    _git(root, "checkout", "-q", "-b", "ours")
    (root / "a.md").write_text(ours)
    (root / "b.md").unlink()
    _git(root, "commit", "-q", "-am", "ours")
    _git(root, "checkout", "-q", "theirs")
    (root / "a.md").write_text(theirs)
    (root / "b.md").write_text("b changed\n")
    _git(root, "commit", "-q", "-am", "theirs")
    _git(root, "checkout", "-q", "ours")
    _git(root, "merge", "-q", "theirs")
    return root


def test_resolve_merges_changes_of_different_sentences(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = "Alpha one. Beta two. Gamma three.\n"
    ours = "Alpha one, changed. Beta two. Gamma three.\n"
    theirs = TOOL.reflow("Alpha one. Beta two. Gamma three. Delta four, added.\n")
    root = _repo(tmp_path, base, ours, theirs)
    assert "<<<<<<<" in (root / "a.md").read_text()
    assert TOOL.main(["--resolve", "--root", str(root), "a.md"]) == 0
    assert (root / "a.md").read_text() == "Alpha one, changed.\nBeta two.\nGamma three.\nDelta four, added.\n"
    assert capsys.readouterr().out == "a.md: merged\n"


def test_resolve_leaves_a_conflict_of_the_same_sentence(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _repo(tmp_path, "One. Two.\n", "One, ours. Two.\n", "One, theirs.\nTwo.\n")
    assert TOOL.main(["--resolve", "--root", str(root), "a.md", "b.md"]) == 1
    merged = (root / "a.md").read_text()
    assert "<<<<<<< ours\nOne, ours.\n" in merged
    assert merged.endswith(">>>>>>> theirs\nTwo.\n")
    out, err = capsys.readouterr()
    assert out == "a.md: 1 conflict(s) left\n"
    assert err == "b.md: no stage 2 in the index (no conflict of content); left as it is\n"


def test_resolve_names_the_base_in_the_diff3_style(tmp_path: Path) -> None:
    """`git merge-file` takes the conflict style of the repository's configuration: diff3 shows the base too."""
    root = _repo(tmp_path, "One. Two.\n", "One, ours. Two.\n", "One, theirs.\nTwo.\n")
    _git(root, "config", "merge.conflictStyle", "diff3")
    assert TOOL.main(["--resolve", "--root", str(root), "a.md"]) == 1
    assert "\n||||||| base\nOne.\n=======\n" in (root / "a.md").read_text()


def test_resolve_fails_for_a_file_without_a_conflict_of_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _repo(tmp_path, "One. Two.\n", "One, ours. Two.\n", "One, theirs.\nTwo.\n")
    assert TOOL.main(["--resolve", "--root", str(root), "b.md"]) == 1
    assert capsys.readouterr().err == "b.md: no stage 2 in the index (no conflict of content); left as it is\n"


def test_main_reflows_and_verifies(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "test")
    (root / "a.md").write_text("One. Two.\n")
    (root / "b.md").write_text("One.\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "x")
    assert TOOL.main(["--root", str(root), "a.md", "b.md"]) == 0
    assert (root / "a.md").read_text() == "One.\nTwo.\n"
    assert TOOL.main(["--root", str(root), "--verify", "HEAD", "a.md", "b.md"]) == 0
    (root / "b.md").write_text("Other.\n")
    (root / "c.md").write_text("New.\n")
    assert TOOL.main(["--root", str(root), "--verify", "HEAD", "b.md", "c.md"]) == 1
    assert capsys.readouterr().err == ("b.md: text differs at character 1: 'ne.' != 'ther.'\nc.md: missing at HEAD\n")


def test_the_script_runs(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("One. Two.\n")
    done = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "a.md"], capture_output=True, text=True, check=False
    )
    assert (done.returncode, (tmp_path / "a.md").read_text()) == (0, "One.\nTwo.\n")
