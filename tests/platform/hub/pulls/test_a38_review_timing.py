"""A hostile A38 review comment cannot stall the pull reader (`agent_hub.pulls.a38_reviews`, Review 1 of #1166 on
f201eb83).

Anyone may comment on a core pull request, and the reader parses every comment of a pull request at each read. The
guard's parser, which the hub copies, splits the text before each claim again and compares claims pairwise, so a long
line of claims took seconds per comment (a `Result:` line padded with `pass`: 7.96 s; a `Final result:` line padded
with `passes 1`: 8.58 s; ten such comments: 92 s for one pass of the reader). The hub's copy answers as the guard but
in linear time. Each shape below fills GitHub's 65,536 characters of a comment; the bounds are wall-clock
(`-m timing`), and the answers equal the guard's on a shorter comment of the same shape (the guard stays as it is).
"""

from __future__ import annotations

import random
import time
from pathlib import Path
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
