"""A hostile A38 review comment cannot stall the pull reader (`agent_hub.pulls.a38_reviews`, Review 1 of #1166 on
f201eb83).

Anyone may comment on a core pull request, and the reader parses every comment of a pull request at each read. The
guard's parser, which the hub copies, splits the text before each claim again and compares claims pairwise, so a long
line of claims took seconds per comment (a `Result:` line padded with `pass`: 7.96 s; a `Final result:` line padded
with `passes 1`: 8.58 s; ten such comments: 92 s for one pass of the reader). The hub's copy answers as the guard but
in linear time. Each shape below fills GitHub's 65,536 characters of a comment; the bounds are wall-clock
(`-m timing`), and the answers equal the guard's on a shorter comment of the same shape (the guard stays as it is).

That the time is linear is judged in every run (ADR-3753) without a clock: `work_of` counts what a parser reads, and
over a comment twice as long the hub's count about doubles, while the guard's grows as the square.
"""

from __future__ import annotations

import random
import re
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from agent_cli import a38_review as guard
from agent_hub.pulls import a38_reviews as hub
from tests.platform.hub.pulls.test_a38_review_parity import guard_answer, guard_reasons

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "a38_review_comments" / "first-head64.txt"
COMMENT_MAX = 65_536
"""GitHub's limit of a comment's characters."""
SECONDS = 0.5
FINAL = "Final result: `passes` 1, `defects` 0."
END = "<!-- /A38-REVIEW:v1 -->"

SHAPES: dict[str, tuple[str, str, str, str]] = {
    # (the text replaced, its new start, the filler repeated after it, its new end)
    # the `Result:` line of a lane, padded with claims of a pass
    "result-pass": ("Result: pass\n", "Result: pass", " pass", "\n"),
    # the `Result:` line, padded with negated failures (each one searched in its clause)
    "result-negated-fail": ("Result: pass\n", "Result: pass", ", not fail", "\n"),
    # the `Final result:` line, padded with counts that read both as `passes 1` and as `1 passes`
    "final-passes": (FINAL, "Final result: `passes` 1, `defects` 0", " passes 1", "."),
    # the same with defect counts (the filter of defect counts that overlap a pass count)
    "final-defects": (FINAL, "Final result: `passes` 1 defects 0", " defects 0", "."),
    # the `Runs:` line, padded with pairs of lanes
    "runs": (
        "Runs: `conformity-a` with `logic-a`. Two reviews are required.",
        "Runs: `conformity-a` with `logic-a`",
        ", `conformity-a` with `logic-a`",
        ".",
    ),
    # openings of a JSON fence after the block's fence: each one searched for its end up to the end of the block
    "fence-openings": (END, "", "a```json\n", END),
    # `Set aside` lines with a bullet each: the rest of the record was copied for each of them
    "set-aside-lines": ("Set aside: none", "Set aside: none", "\nSet aside:\n- a", ""),
}


def hostile(shape: str, size: int = COMMENT_MAX) -> str:
    """The fixture `first-head64.txt` with one line padded in `shape` to at most `size` characters."""
    body = FIXTURE.read_text(encoding="utf-8")
    old, start, filler, end = SHAPES[shape]
    assert body.count(old) >= 1
    room = size - len(body) + len(old) - len(start) - len(end)
    found = body.replace(old, start + filler * (room // len(filler)) + end, 1)
    assert size - len(filler) < len(found) <= size
    return found


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_hostile_shape_is_answered_as_the_guard_answers(shape: str) -> None:
    body = hostile(shape, 4000)
    assert hub.read_comment(body) == guard_answer(body)
    assert hub.declaration_reasons(body) == guard_reasons(body)


LANES_SECONDS = 0.05
"""The bound of the many-lanes shape: a tenth of SECONDS. Its quadratic form took some 0.12 s on a fast machine and
0.4 s on a slower one; the linear one takes some 5 ms."""


def many_lanes(size: int = COMMENT_MAX, lanes: int = 1200) -> str:
    """The fixture `first-head64.txt` whose block declares `lanes` passing lanes, filled to `size` characters with
    empty visible lines (Review 2 of #1166): `_title_model` asks for each visible line whether its lane passed."""
    body = FIXTURE.read_text(encoding="utf-8")
    start = body.index('"lanes":[') + len('"lanes":[')
    end = body.index("]}\n```", start)
    declared = ",".join(f'{{"id":"l{index}","result":"pass"}}' for index in range(lanes))
    body = body[:start] + declared + body[end:]
    found = body.replace("Set aside: none\n", "Set aside: none\n" + "\n" * (size - len(body)), 1)
    assert len(found) == size
    return found


def test_many_lanes_are_answered_as_the_guard_answers() -> None:
    for body in (many_lanes(6000, 100), many_lanes(8000, 2)):
        assert hub.read_comment(body) == guard_answer(body)
        assert hub.declaration_reasons(body) == guard_reasons(body)
        assert hub._title_model(body) == guard._title_model(body)


class Work:
    """What a parser did: its calls, the characters it searched and the list elements it copied or compared."""

    def __init__(self) -> None:
        self.done = 0


class CountedLines(list[str]):
    """The lines of a record; a copy of a part of them costs its lines."""

    def __init__(self, lines: list[str], work: Work) -> None:
        super().__init__(lines)
        self.work = work

    def __getitem__(self, key: Any) -> Any:
        found = super().__getitem__(key)
        if isinstance(key, slice):
            self.work.done += len(found)
        return found


class CountedName(str):
    """The name of a lane header; each comparison with it costs one, so a search through a list costs its length."""

    work: Work

    def __eq__(self, other: object) -> bool:
        self.work.done += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


class CountedMatch:
    """The match of a lane header, whose name is a `CountedName`."""

    def __init__(self, match: re.Match[str], work: Work) -> None:
        self.match, self.work = match, work

    def group(self, number: int) -> CountedName:
        name = CountedName(self.match.group(number))
        name.work = self.work
        return name


FENCE, LANE_HEADER = hub._FENCE.pattern, hub._LANE_HEADER.pattern
"""The two patterns whose use costs more than its text (`CountedPattern`), kept as strings before `work_of` puts counted
ones in their place: while the hub's parser is counted, `hub._FENCE` is no compiled pattern."""


class CountedPattern:
    """A compiled pattern of a parser; each use costs the text it is given. For the fence pattern every opening that no
    end follows costs the rest of the text as well: the search looks for its end up to there."""

    def __init__(self, pattern: re.Pattern[str], work: Work) -> None:
        self.pattern, self.work = pattern, work

    def __getattr__(self, name: str) -> Any:
        method = getattr(self.pattern, name)

        def used(text: str, *rest: Any) -> Any:
            self.work.done += len(text)
            if self.pattern.pattern == FENCE:
                close = text.rfind("\n```")
                openings = re.finditer(r"```json\s*\n", text)
                self.work.done += sum(len(text) - found.end() for found in openings if found.end() - 1 > close)
            found = method(text, *rest)
            header = self.pattern.pattern == LANE_HEADER
            return CountedMatch(found, self.work) if header and found is not None else found

        return used


class CountedRe:
    """The module `re` for a parser; each search costs the text it is given (`sub`: the third argument)."""

    def __init__(self, work: Work) -> None:
        self.work = work

    def __getattr__(self, name: str) -> Any:
        function = getattr(re, name)
        if name not in {"sub", "split", "finditer", "match"}:
            return function

        def used(pattern: str, *rest: Any, **given: Any) -> Any:
            self.work.done += len(rest[1] if name == "sub" else rest[0])
            return function(pattern, *rest, **given)

        return used


def work_of(parser: ModuleType, read: Callable[[str], object], body: str) -> int:
    """What `read` of the module `parser` does for `body` (`Work`): the same number on every machine."""
    work = Work()
    hub._clauses.cache_clear()
    patterns = {name: value for name, value in vars(parser).items() if isinstance(value, re.Pattern)}
    # a parser with another fence or lane header pattern would be counted without their extra cost
    assert {FENCE, LANE_HEADER} <= {pattern.pattern for pattern in patterns.values()}
    counted = {name: CountedPattern(value, work) for name, value in patterns.items()}

    def called(_frame: Any, _event: str, _argument: Any) -> None:
        work.done += 1

    def of_lines(function: Callable[[Any], object]) -> Callable[[list[str]], object]:
        return lambda lines: function(CountedLines(lines, work))

    with pytest.MonkeyPatch.context() as patch:
        for name in ("_set_aside_reasons", "_set_aside_text"):
            patch.setattr(parser, name, of_lines(getattr(parser, name)))
        for name, pattern in counted.items():
            patch.setattr(parser, name, pattern)
        patch.setattr(parser, "re", CountedRe(work))
        before = sys.getprofile()
        sys.setprofile(called)
        try:
            answer = read(body)
        finally:
            sys.setprofile(before)
    assert answer is not None
    return work.done


SHORT = 12_000
"""The characters of the shorter comment of a growth; the longer one has twice as many."""


@pytest.mark.parametrize("shape", [*sorted(SHAPES), "many-lanes"])
def test_the_work_of_a_hostile_comment_grows_with_its_length_and_not_with_its_square(shape: str) -> None:
    def body(size: int) -> str:
        return many_lanes(size, size // 50) if shape == "many-lanes" else hostile(shape, size)

    def growth(parser: ModuleType, read: Callable[[str], object]) -> float:
        return work_of(parser, read, body(2 * SHORT)) / work_of(parser, read, body(SHORT))

    assert growth(hub, hub.read_comment) < 2.5
    # the count sees the square: the guard's parser, which stays as it is, does four times the work or more
    assert growth(guard, guard_answer) > 3.5


@pytest.mark.timing
def test_a_comment_of_many_lanes_and_lines_is_read_in_well_under_a_second() -> None:
    body = many_lanes()
    assert body.count("\n") > 27_000
    started = time.perf_counter()
    answer = hub.read_comment(body)
    elapsed = time.perf_counter() - started
    assert answer is not None
    assert elapsed < LANES_SECONDS, f"many lanes: {elapsed:.3f} s"


def _text(rng: random.Random, pieces: tuple[str, ...], count: int) -> str:
    return "".join(rng.choice(pieces) for _ in range(rng.randrange(count)))


def test_the_linear_clause_search_answers_as_the_guards() -> None:
    """`_span_negated` against the guard's on random texts and spans, also spans that cut a word (a SHA found inside
    a longer word, `_one_sha`): the slice's edges bound a negation word there, as in the guard's split."""
    rng = random.Random(1166)
    pieces = ("no", "not", "never", "nicht", "kein", "keine", "n", "o", "t", "e", "_", "1", " ", ",", "!", ";", "é")
    for _ in range(20_000):
        folded = _text(rng, pieces, 12)
        start = rng.randrange(len(folded) + 1)
        end = rng.randrange(start, len(folded) + 1)
        assert hub._span_negated(folded, start, end) == guard._span_negated(folded, start, end), (folded, start, end)


def test_the_linear_count_filters_answer_as_the_guards() -> None:
    rng = random.Random(1137)
    pieces = ("passes", "defects", "defect", " 1", " 0", "1 ", "0 ", " ", ",", ".", "not ", "`", ":", "2")
    for _ in range(20_000):
        line = "Final result: " + _text(rng, pieces, 14)
        for passes, defects in ((1, 0), (2, 1), (0, 1)):
            expected = guard._final_result_ok(line, passes, defects)
            assert hub._final_result_ok(line, passes, defects) == expected, (line, passes, defects)


def _block(parse: Any, body: str) -> object:
    try:
        return parse(body)
    except (hub.ReviewError, guard.ReviewError) as error:
        return str(error)


def test_the_cut_fence_search_answers_as_the_guards() -> None:
    rng = random.Random(1035)
    pieces = ("```json", "```", "\n", " ", "\t", '{"a":1}', "x", "[]")
    for _ in range(20_000):
        body = f"{hub.REVIEW_BEGIN}{_text(rng, pieces, 12)}{hub.REVIEW_END}"
        assert _block(hub.parse_review_block, body) == _block(guard.parse_review_block, body), body


def test_an_unchanged_comment_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader reads every comment of a pull request at each read: a body it read before is answered from the
    answers it kept, the oldest one leaves first."""
    monkeypatch.setattr(hub, "_ANSWERS", type(hub._ANSWERS)())
    monkeypatch.setattr(hub, "ANSWERS_KEPT", 2)
    parsed: list[str] = []
    read = hub.read_comment

    def counted(body: str | None, **given: Any) -> hub.Review | None:
        """`read_comment` itself with whatever `read_comment_once` passes it, counted."""
        parsed.append(str(body))
        return read(body, **given)

    monkeypatch.setattr(hub, "read_comment", counted)
    first, second, third = (hostile(shape, 3000) for shape in ("result-pass", "final-passes", "runs"))
    assert hub.read_comment_once(None) is None
    assert hub.read_comment_once("no review here") is None
    assert hub.read_comment_once(first) == read(first)
    assert hub.read_comment_once(first) == read(first)
    assert parsed == [first]
    hub.read_comment_once(second)
    hub.read_comment_once(third)
    assert len(hub._ANSWERS) == 2
    hub.read_comment_once(second)
    hub.read_comment_once(first)
    assert parsed == [first, second, third, first]


@pytest.mark.timing
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_a_hostile_comment_of_githubs_full_length_is_read_in_well_under_a_second(shape: str) -> None:
    body = hostile(shape)
    started = time.perf_counter()
    answer = hub.read_comment(body)
    elapsed = time.perf_counter() - started
    assert answer is not None
    assert elapsed < SECONDS, f"{shape}: {elapsed:.2f} s"
