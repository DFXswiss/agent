"""U-RUN-github text rules in linear time (security review of release PR #1152): every pattern and function of
`text_rules` that a session or a pull request author can feed a long text decides it in time linear in its length, with
exactly the verdicts of the patterns it replaces - checked against those patterns on every text of the existing text
rule tests and on generated texts - and a 200,000-character adversarial text takes a fraction of a second."""

from __future__ import annotations

import ast
import random
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from agent_runner.github import text_rules

HERE = Path(__file__).resolve().parent
CASE_FILES = (
    "test_text_rules.py",
    "test_pull_text_lines.py",
    "test_pull_text_rule.py",
    "test_text_gate.py",
    "comment_texts.py",
)

OLD_PLACEHOLDER = re.compile(r"^(?:[\W_]*|todo|tbd|tba|n/?a)[\W_]*$", re.IGNORECASE)
OLD_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9.+-]{1,31}:[^\s<>]*|[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+)>")
OLD_SENTENCE_END = re.compile(
    r"(?<!\be\.g)(?<!\bi\.e)(?<!\betc)(?<!\bvs)(?<!\bz\.B)(?<!\bbzw)(?<!\busw)"
    rf"[.!?]+[{text_rules._CLOSERS}]*(?=\s|$|<)(?!(?<=\bn[or]\.)\s*\d)",
    re.IGNORECASE,
)
OLD_EMPHASIS = re.compile(r"\*+|(?<!\w)__+|__+(?!\w)")
OLD_ALSO = re.compile(rf"{text_rules._JOIN}([12])\b")
OLD_CLOSING_HASHES = re.compile(r"[ \t]+#+[ \t]*$")
OLD_INLINE_CODE = re.compile(r"(`+)[^\n]*?\1")
OLD_COMMENT = re.compile(r"(?<!\\)<!--(?:-?>|.*?-->)", re.DOTALL)
"""The patterns as they were before (develop at aba82e78e0); `_TAG`, `_BREAK`, `_ANY_TAG` and `_REPORTED` are unchanged
and only searched differently (`_REPORTED` stays the reference of `_reported`)."""

PIECES = (
    *"`<>!?-.@_ \t()#*:,/&+12aeonrstvwxz\\\"'",
    chr(0x2019),
    chr(0x201D),
    chr(0x2014),
    "review",
    "Review 1",
    "reviews 2",
    "first review",
    "Zweiter Review",
    " and ",
    " und ",
    ", ",
    " / ",
    "no defects",
    "3 findings",
    "approved",
    "found ",
    "result: ",
    "(Model A)",
    "<!--",
    "-->",
    "<!-->",
    "<!--->",
    "<details>",
    "<details open>",
    "</details>",
    "<summary>",
    "</summary>",
    "<p>",
    "<p ",
    "</p>",
    "<br>",
    "<br />",
    "<br",
    "e.g",
    "i.e",
    "etc",
    "no.",
    "nr. 5",
    "todo",
    "TBD",
    "n/a",
    "N/A",
    "none",
    "https:",
    "<https://github.com/o/r/pull/12>",
    "<a@b.c>",
    "a@b",
    "mailto:",
    "``",
    "```",
    "code",
    "\\<",
    "__",
    "**",
    "##",
    " #",
    "1.",
)
"""The parts the generated texts are made of: every character and word the replaced patterns react to."""


def _strings(node: ast.AST) -> Iterator[str]:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and isinstance(child.value, str):
            yield child.value


def existing_cases() -> list[str]:
    """Every text of the existing text rule tests: each string constant (also the literal parts of an f-string) of
    their modules, whole and line by line."""
    found: set[str] = set()
    for name in CASE_FILES:
        for text in _strings(ast.parse((HERE / name).read_text(encoding="utf-8"))):
            found.add(text)
            found.update(text.split("\n"))
    return sorted(found)


def generated_cases(count: int = 6000, seed: int = 1152) -> list[str]:
    """Texts of up to 24 random parts (`PIECES`), the same on every run, and runs of one or two parts repeated up to
    40 times with each part as their end."""
    pick = random.Random(seed)
    texts = ["".join(pick.choice(PIECES) for _ in range(pick.randint(0, 24))) for _ in range(count)]
    for first in PIECES:
        second = pick.choice(PIECES)
        for times in (1, 2, 3, 7, 40):
            texts.append(first * times + second)
            texts.append(second + (first + second) * times)
    return texts


CASES = existing_cases() + generated_cases()

ASIDE_PIECES = (
    "review 1",
    "Review 2",
    "first review",
    "zweiter review",
    "(",
    ")",
    " (",
    "(x",
    "(Model A)",
    " ",
    ", ",
    " and ",
    "/",
    "1",
    "2",
    ": ",
    " - ",
    "no defects",
    "3 findings",
    "approved",
    "found ",
    "result ",
)
"""The parts of the generated chains of `_REPORTED`: run names, numbers, joins, links, results and asides that open,
close, nest or never close."""


def aside_cases(count: int = 6000, seed: int = 1249) -> list[str]:
    """Chains of up to 16 random parts (`ASIDE_PIECES`), the same on every run."""
    pick = random.Random(seed)
    return ["".join(pick.choice(ASIDE_PIECES) for _ in range(pick.randint(1, 16))) for _ in range(count)]


ASIDE_CASES = aside_cases()


def spans(found: Iterator[re.Match[str]]) -> list[tuple[tuple[int, int], tuple[str | None, ...]]]:
    return [(match.span(), match.groups()) for match in found]


def marked(span: str) -> str:
    return f"[{span}]"


def test_the_cases_are_broad() -> None:
    existing = existing_cases()
    assert len(existing) > 500
    assert any("Production impact" in text for text in existing)
    assert any("<!--" in text for text in existing)
    assert any("`" in text for text in existing)


def test_placeholder_decides_as_before() -> None:
    for text in CASES:
        old, new = OLD_PLACEHOLDER.match(text), text_rules._PLACEHOLDER.match(text)
        assert (old is None) == (new is None), text
        assert old is None or new is None or old.span() == new.span(), text


def test_autolink_finds_as_before() -> None:
    for text in CASES:
        assert spans(OLD_AUTOLINK.finditer(text)) == spans(text_rules._AUTOLINK.finditer(text)), text
        assert OLD_AUTOLINK.sub(r"\1", text) == text_rules._AUTOLINK.sub(r"\1", text), text


def test_sentence_ends_as_before() -> None:
    for text in CASES:
        assert spans(OLD_SENTENCE_END.finditer(text)) == spans(text_rules._SENTENCE_END.finditer(text)), text
        assert OLD_SENTENCE_END.split(text) == text_rules._SENTENCE_END.split(text), text


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (OLD_EMPHASIS, text_rules._EMPHASIS),
        (OLD_ALSO, text_rules._ALSO),
        (OLD_CLOSING_HASHES, text_rules._CLOSING_HASHES),
    ],
    ids=["emphasis", "also", "closing_hashes"],
)
def test_patterns_find_as_before(old: re.Pattern[str], new: re.Pattern[str]) -> None:
    for text in CASES:
        assert spans(old.finditer(text)) == spans(new.finditer(text)), text
        assert old.sub("", text) == new.sub("", text), text


@pytest.mark.parametrize("replace", [marked, text_rules._code, text_rules._escaped], ids=["marked", "code", "escaped"])
def test_inline_code_replaces_as_before(replace: Callable[[str], str]) -> None:
    for text in CASES:
        for line in text.split("\n"):
            assert OLD_INLINE_CODE.sub(lambda span: replace(span.group(0)), line) == text_rules._inline_code(
                line, replace
            ), line


def test_comments_go_as_before() -> None:
    for text in [*CASES, "<!-- a --> b <!-->", "a <!--- b", "\\<!-- a -->", "<!-- a --><!---> <!--x"]:
        assert OLD_COMMENT.sub("", text) == text_rules._uncommented(text), text


def test_tags_go_as_before() -> None:
    for text in CASES:
        assert text_rules._ANY_TAG.sub("", text) == text_rules._sub_tags(text_rules._ANY_TAG, "", text), text
        assert text_rules._BREAK.sub("\n", text) == text_rules._sub_tags(text_rules._BREAK, "\n", text), text
        whole = spans(text_rules._TAG.finditer(text))
        assert whole == spans(text_rules._TAG.finditer(text, 0, text_rules._upto(text, ">"))), text


def test_reported_finds_as_before() -> None:
    extra = [
        "Review 1, Review 2, 2 and Review 1: no defects",
        "first review 1, first review 2 approved",
        "review 1 (a (b) no defects, review 2 and 1 found 3 findings",
        "Review 1, review 2, x Review 2, Review 1 passed",
        "review 1 (review 2, review 1 (x) , review 2 x",
        "review 1 (review 1 (review 1 (x) no defects",
        "review 1 (a) (b) approved, review 2 ( ) and 1 (c passed) passed",
        "review 1 (: no defects",
        "review 1 (x) and 2 (y and review 2 (z) found 2 findings)",
        "Review 1 ((x)) passed, review 2 (x))) approved",
    ]
    for text in [*CASES, *extra, *ASIDE_CASES]:
        for line in text.split("\n"):
            assert [match.span() for match in text_rules._REPORTED.finditer(line)] == list(
                text_rules._reported(line)
            ), line


def test_upto() -> None:
    assert text_rules._upto("a > b >c", ">") == 7
    assert text_rules._upto("a <!-- b --> c", "-->") == 12
    assert text_rules._upto("no close", ">") == 0


def test_inline_code_spans() -> None:
    assert text_rules._inline_code("a `b` c", marked) == "a [`b`] c"
    assert text_rules._inline_code("````", marked) == "[````]"  # inside its own run
    assert text_rules._inline_code("x`````", marked) == "x[````]`"  # the rest of the run opens nothing
    assert text_rules._inline_code("```a`b``c```", marked) == "[```a`b``c```]"  # past shorter runs
    assert text_rules._inline_code("``a`b", marked) == "[``]a`b"  # one tick of the run closes it
    assert text_rules._inline_code("a`b", marked) == "a`b"  # a single tick without a later one
    assert text_rules._inline_code("no ticks", marked) == "no ticks"
    assert text_rules._inline_code("a `b` c `<d>` `e", marked) == "a [`b`] c [`<d>`] `e"  # single ticks only


def test_reported_skips_the_runs_of_a_failed_chain() -> None:
    line = "review 1, review 2, review 1 / 2, review 2 and nothing; review 1: no defects"
    assert [line[start:end] for start, end in text_rules._reported(line)] == ["review 1: no defects"]
    assert text_rules.reports_review(line) == {"first"}
    looped = "review 1, review 2, review 1, review 2"
    assert list(text_rules._reported(looped)) == []
    # the run inside the first run's aside starts a chain of its own, which ends in the first chain's last run
    merged = "review 1 (review 2, review 1 (x) , review 2 x"
    assert list(text_rules._reported(merged)) == [match.span() for match in text_rules._REPORTED.finditer(merged)] == []
    assert text_rules.reports_review("Reviews 1   and 2: no defects") == {"first", "second"}


ADVERSARIAL = 200_000
"""The length of each adversarial text: three times the most GitHub keeps of a pull request text or comment."""
BOUND = 1.0
"""Seconds an adversarial text may take; the patterns replaced took from seconds to hours on it."""
SHORT_BOUND = 0.25
"""Seconds for the adversarial texts the old reading takes only 0.32 s to 1.56 s on (against 0.002 s to 0.05 s now):
below the fastest old reading, with room for a slow machine."""


def _timed(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return time.perf_counter() - start


def _long(part: str, end: str = "x", start: str = "", size: int = ADVERSARIAL) -> str:
    return start + part * (size // len(part)) + end


@pytest.mark.timing
@pytest.mark.parametrize(
    ("name", "work"),
    [
        ("placeholder", lambda: text_rules._PLACEHOLDER.match(_long("!"))),
        ("placeholder_mixed", lambda: text_rules._PLACEHOLDER.match(_long("-_.", start="n/a"))),
        ("autolink_dots", lambda: text_rules._AUTOLINK.sub(r"\1", _long(".", end="", start="<a@b"))),
        ("autolink_domains", lambda: text_rules._AUTOLINK.sub(r"\1", _long("b.", end="", start="<a@"))),
        ("sentence_end", lambda: text_rules._SENTENCE_END.split(_long("!"))),
        ("sentence_end_closers", lambda: text_rules._SENTENCE_END.split(_long("!") + _long(")"))),
        ("emphasis", lambda: text_rules._EMPHASIS.sub("", _long("_", start="x"))),
        ("also", lambda: list(text_rules._ALSO.finditer(_long(" ")))),
        ("closing_hashes", lambda: text_rules._CLOSING_HASHES.sub("", _long(" \t"))),
        ("inline_code", lambda: text_rules._inline_code(_long("`", start="x"), text_rules._code)),
        ("inline_code_single", lambda: text_rules._inline_code(_long("x`", start="`"), text_rules._code)),
        ("comment", lambda: text_rules._uncommented(_long("<!--"))),
        ("any_tag", lambda: text_rules._sub_tags(text_rules._ANY_TAG, "", _long("<"))),
        ("break", lambda: text_rules._sub_tags(text_rules._BREAK, "\n", _long("<p "))),
        ("tag", lambda: text_rules.visible(_long("<details"))),
        ("reported", lambda: list(text_rules._reported(_long("review 1, ")))),
        ("reported_numbers", lambda: list(text_rules._reported(_long(", 1", start="review 1")))),
        # twice as long: `_REPORTED` took just over `BOUND` on 200,000 characters of these, 5 s on 400,000
        ("reported_open_asides", lambda: list(text_rules._reported(_long("review 1 (", size=2 * ADVERSARIAL)))),
        (
            "reported_closed_asides",
            lambda: list(text_rules._reported(_long("review 1 (", end=")", size=2 * ADVERSARIAL))),
        ),
        ("reported_aside_chain", lambda: list(text_rules._reported(_long("review 1 (x), ")))),
        ("target_open", lambda: text_rules._TARGET.sub(r"\1\2", _long("[]("))),
        ("target_nested", lambda: text_rules._TARGET.sub(r"\1\2", _long("()", start="[]("))),
        ("target_text", lambda: text_rules._TARGET.sub(r"\1\2", _long("["))),
        ("target_address", lambda: text_rules._TARGET.sub(r"\1\2", _long("a", start="[]("))),
        ("target_deep", lambda: text_rules._TARGET.sub(r"\1\2", _long("(", start="[]("))),
        ("target_deep_links", lambda: text_rules._TARGET.sub(r"\1\2", _long("[](()"))),
        ("target_escapes", lambda: text_rules._TARGET.sub(r"\1\2", _long("\\", start="[]("))),
        ("target_spaces", lambda: text_rules._TARGET.sub(r"\1\2", _long(" ", start="[](a"))),
        ("target_title", lambda: text_rules._TARGET.sub(r"\1\2", _long('[](a "'))),
        ("target_title_escapes", lambda: text_rules._TARGET.sub(r"\1\2", _long('\\"', start='[](a "'))),
        ("target_angle", lambda: text_rules._TARGET.sub(r"\1\2", _long("[](<"))),
        ("target_text_pairs", lambda: text_rules._TARGET.sub(r"\1\2", _long("[]", start="["))),
        ("target_text_open", lambda: text_rules._TARGET.sub(r"\1\2", _long("[[]"))),
        ("target_text_escapes", lambda: text_rules._TARGET.sub(r"\1\2", _long("\\["))),
        ("target_text_escaped_pairs", lambda: text_rules._TARGET.sub(r"\1\2", _long("\\\\\\["))),
        ("target_text_escaped_inner", lambda: text_rules._TARGET.sub(r"\1\2", _long("[\\["))),
        ("angled", lambda: text_rules._ANGLED.sub(text_rules._bare, _long("](<"))),
        ("angled_escapes", lambda: text_rules._ANGLED.sub(text_rules._bare, _long("\\<", start="](<"))),
        ("angled_titles", lambda: text_rules._ANGLED.sub(text_rules._bare, _long('](<a> "'))),
        ("angled_spaces", lambda: text_rules._ANGLED.sub(text_rules._bare, _long(" ", start="](<a>"))),
        ("worded_escapes", lambda: text_rules._worded(_long("\\[", end=""))),
        ("worded_links", lambda: text_rules._worded(_long("[](<a> 'b')", end=""))),
        ("markers_quotes", lambda: text_rules._MARKERS.sub("", _long(">"))),
        ("markers", lambda: text_rules._MARKERS.sub("", _long("- "))),
        ("markers_spaces", lambda: text_rules._MARKERS.sub("", _long(" ", start="-"))),
        ("reports_review_asides", lambda: text_rules.reports_review(_long("review 1 ("))),
    ],
)
def test_an_adversarial_text_is_decided_fast(name: str, work: Callable[[], object]) -> None:
    assert _timed(work) < BOUND, name


@pytest.mark.timing
@pytest.mark.parametrize("hidden", [None, text_rules._HIDDEN], ids=["plain", "hidden"])
def test_deeply_nested_details_are_shown_fast(hidden: str | None) -> None:
    """Thousands of open `<details>`, then as many `<summary>` tags: `visible` counts the closed `<details>` around a
    tag, where it read every enclosing one again at each tag before (0.35 s for this text, against 0.01 s now); the
    bound is `SHORT_BOUND`, as the old reading stays below `BOUND` on 200,000 characters."""
    half = ADVERSARIAL // 2
    body = "<details open>" * (half // len("<details open>")) + "<summary>" * (half // len("<summary>"))
    assert _timed(lambda: text_rules.visible(body, hidden=hidden)) < SHORT_BOUND


def test_only_the_first_item_of_a_required_line_is_read() -> None:
    """`_answers` reads the answer of the first item that holds a line, with the inline code of the same line of the
    raw reading when that line is the same item, and only counts a further item."""
    rule = text_rules.repo_rule((HERE.parents[3] / "CONTRIBUTING.md").read_text(encoding="utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    others = ["- PRs touching the same files or functions: none - no other change ships", "- Merge order: any order"]
    lines = ["- Companion PRs: code", *others]

    def codes(texts: list[str], raw: list[str]) -> list[str]:
        found = text_rules.unanswered({text_rules.DEPENDS_ON: texts}, rule, {text_rules.DEPENDS_ON: raw})
        return [item.code for item in found]

    assert codes(lines, ["- Companion PRs: `none`", *others]) == ["section_line_none_reason"]
    assert codes(lines, ["`none`", *others]) == []  # the raw line is no item: the answer stays `code`
    assert codes(["- Companion PRs:", "  - `none`", *others], ["- Companion PRs:", "  - `none`", *others]) == [
        "section_line_none_reason"
    ]
    repeated = ["- Companion PRs:", "  - x", "- Companion PRs: TODO", *others]
    assert codes(repeated, repeated) == ["section_line_repeated"]


EMPTY_ITEM = "- Running processes:\n"
"""A required line of `Production impact` with nothing after its colon: its answer is its continuation."""


def _nested(unit: str) -> str:
    """Empty required items, each indented one `unit` deeper than the one before, up to `ADVERSARIAL` characters."""
    lines: list[str] = []
    size = 0
    while size < ADVERSARIAL:
        lines.append(unit * len(lines) + EMPTY_ITEM)
        size += len(lines[-1])
    return "".join(lines)


@pytest.mark.timing
@pytest.mark.parametrize(
    "section",
    [
        EMPTY_ITEM * (ADVERSARIAL // 2 // len(EMPTY_ITEM)) + "\n" * (ADVERSARIAL // 2),
        (EMPTY_ITEM + "  - x\n") * (ADVERSARIAL // 2 // (len(EMPTY_ITEM) + 6)) + "\n" * (ADVERSARIAL // 2),
        _nested(" "),
        _nested("\t"),
    ],
    ids=["repeated", "sub_items", "nested_spaces", "nested_tabs"],
)
def test_many_empty_required_items_are_judged_fast(section: str) -> None:
    """Thousands of required items with nothing after their colon, repeated (before a run of blank lines, with
    sub-items) or each nested deeper: `unanswered` builds the continuation of the first item alone, where it copied
    the rest of the section for every item and read every deeper line again for each nested one before (0.5 s to
    0.7 s for the repeated ones and those nested by spaces, 1.5 s for those nested by tabs, against 0.02 s now); the
    bound is `SHORT_BOUND`, as most old readings stay below `BOUND` on 200,000 characters."""
    rule = text_rules.repo_rule((HERE.parents[3] / "CONTRIBUTING.md").read_text(encoding="utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    texts = {text_rules.PRODUCTION_IMPACT: section.split("\n")}
    found: list[text_rules.Broken] = []
    assert _timed(lambda: found.extend(text_rules.unanswered(texts, rule))) < SHORT_BOUND
    assert {item.code for item in found} == {"section_line_repeated", "section_line_missing"}


@pytest.mark.timing
@pytest.mark.parametrize("part", ["!", "_", "`", " ", "<!--", "<details", "<", "review 1, ", "review 1 (", "<a@b."])
def test_a_whole_adversarial_pull_request_text_is_judged_fast(part: str) -> None:
    rule = text_rules.repo_rule((HERE.parents[3] / "CONTRIBUTING.md").read_text(encoding="utf-8"), "CONTRIBUTING.md")
    assert rule is not None
    body = (
        "EN:\nA sentence.\n\n## Production impact\n\n- Running processes: " + _long(part) + "\n\n"
        "## Depends on / conflicts with\n\n- Companion PRs: none - no other change ships\n"
    )
    took = _timed(lambda: text_rules.pull_request("01a273d3 - t", body, rule, markdown_only=False, release=False))
    assert took < 4 * BOUND, part
