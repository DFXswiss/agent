"""U-HUB-boards (ADR-906 section 3; work package WM-05): the rank's arithmetic (`agent_hub.boards.rank`) and its SQL
twin of the trigger `task_rank_assign` (`hub.rank_after`, `hub.rank_head`), against the shared vectors
`contracts/vectors/rank/ranks.json`, and a seeded property test: every midpoint lies strictly inside its gap, has the
form of a stored rank, and the gap never closes."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from agent_hub.boards import rank
from tests.platform.hub.tasks.support import Desk

VECTORS = Path(__file__).resolve().parents[4] / "contracts" / "vectors" / "rank" / "ranks.json"


def _vectors() -> dict[str, list[dict[str, object]]]:
    return dict(json.loads(VECTORS.read_text(encoding="utf-8")))


def test_the_vectors_are_the_module_s_answers() -> None:
    found = _vectors()
    for case in found["head"]:
        assert rank.head(int(str(case["number"]))) == case["rank"]
    for case in found["after"]:
        assert rank.after(case["last"]) == case["rank"]  # type: ignore[arg-type]
    for case in found["before"]:
        assert rank.before(str(case["first"])) == case["rank"]
    for case in found["between"]:
        assert rank.between(str(case["low"]), case["high"]) == case["rank"]  # type: ignore[arg-type]
    for case in found["spread"]:
        assert rank.spread(str(case["low"]), case["high"], int(str(case["count"]))) == case["ranks"]  # type: ignore[arg-type]


def test_the_sql_twin_answers_the_vectors(desk: Desk) -> None:
    found = _vectors()
    for case in found["head"]:
        assert desk.rows("SELECT hub.rank_head(%s)", case["number"]) == [(case["rank"],)]
    for case in found["after"]:
        assert desk.rows("SELECT hub.rank_after(%s)", case["last"]) == [(case["rank"],)]


def test_heads_and_ends() -> None:
    assert rank.head(0) == "0000000i"
    assert rank.head(rank.STEP) == "0000100i"
    assert rank.after(None) == "0000100i"
    assert rank.after("0000100i") == "0000200i"
    # a rank shorter than seven digits is read with zeros after it
    assert rank.after("1") == "1000100i"
    # the last head: the midpoint towards the end of all ranks
    last = rank.head(rank.HEADS - 1)
    assert rank.after(last) == "zzzzzzzr"
    assert rank.after("zz") == "zz00100i"
    assert rank.before("0000200i") == "0000100i"
    assert rank.before("0000001i") == "0000000i"
    # before the head 0: the midpoint towards the start of all ranks
    assert rank.before("0000000i") == "00000009"
    assert rank.before("00000009") == "00000004"


def test_midpoints_lie_strictly_inside_their_gap() -> None:
    generator = random.Random(906_05)
    ranks = sorted({rank.head(generator.randrange(rank.HEADS)) for _ in range(40)})
    for _ in range(4000):
        index = generator.randrange(len(ranks) + 1)
        low = ranks[index - 1] if index else ""
        high = ranks[index] if index < len(ranks) else None
        middle = rank.between(low, high)
        assert low < middle, (low, middle, high)
        assert high is None or middle < high, (low, middle, high)
        assert rank.valid(middle) or len(middle) > rank.MAX
        ranks.insert(index, middle)
    assert ranks == sorted(ranks)
    assert len(set(ranks)) == len(ranks)


def test_a_spread_is_ordered_inside_its_gap() -> None:
    for low, high, count in (("", None, 7), ("0000100i", "0000200i", 401), ("", "1", 3), ("1", None, 5), ("a", "b", 0)):
        found = rank.spread(low, high, count)
        assert len(found) == count
        assert found == sorted(found)
        assert len(set(found)) == count
        assert all(low < value and (high is None or value < high) for value in found)
        assert all(rank.valid(value) for value in found)


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ("0000100i", True),
        ("1", True),
        ("0", False),
        ("10", False),
        ("A", False),
        ("", False),
        (1, False),
        ("a" * 41, False),
    ],
)
def test_the_form_of_a_rank(value: object, valid: bool) -> None:
    assert rank.valid(value) is valid
