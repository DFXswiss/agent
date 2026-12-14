"""U-HUB-boards (ADR-906 section 3; work package WM-05): the rank's arithmetic (`agent_hub.boards.rank`) and its SQL
twins of the trigger `task_rank_assign` (`hub.rank_insert`, `hub.rank_head`), against the shared vectors
`contracts/vectors/rank/ranks.json`, and a seeded property test: every midpoint lies strictly inside its gap, has the
form of a stored rank, and the gap never closes."""

from __future__ import annotations

import json
import random
from pathlib import Path

import psycopg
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
    for case in found["insert"]:
        assert rank.inserted(int(str(case["number"]))) == case["rank"]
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
    for case in found["insert"]:
        assert desk.rows("SELECT hub.rank_insert(%s)", case["number"]) == [(case["rank"],)]
    # no rank left: the trigger's function refuses with the constraint name the inserters answer as `409`
    for number in (-1, rank.INSERTS):
        with pytest.raises(psycopg.errors.CheckViolation) as refused:
            desk.rows("SELECT hub.rank_insert(%s)", number)
        assert refused.value.diag.constraint_name == "task_rank_exhausted"


def test_the_rank_of_a_new_task() -> None:
    assert rank.inserted(0) == "0000000i"
    assert rank.inserted(rank.STEP) == "0000100i"
    # past the seven digits: one tier of `z` per `HEADS`, each above every rank before it
    assert rank.inserted(rank.HEADS - 1) == "zzzzzzzi"
    assert rank.inserted(rank.HEADS) == "zzzzzzzz0000000i"
    assert rank.inserted(rank.INSERTS - 1) == "z" * 32 + "zzzzzzzi"
    values = [rank.inserted(number) for number in (0, rank.HEADS - 1, rank.HEADS, 3 * rank.HEADS, rank.INSERTS - 1)]
    assert values == sorted(values)
    assert all(rank.valid(value) for value in values)
    for number in (-1, rank.INSERTS):
        with pytest.raises(ValueError, match="no rank left"):
            rank.inserted(number)


def test_the_form_of_a_new_task_s_rank() -> None:
    assert all(rank.insert_form(rank.inserted(number)) for number in (0, 7, rank.HEADS + 5, rank.INSERTS - 1))
    for value in ("0000100", "0000100r", "000010i", "zzzzzzzy0000000i", "a0000000000000i", "0000100ii"):
        assert not rank.insert_form(value), value


def test_the_bound_of_a_move() -> None:
    assert rank.bound(rank.STEP) == "0000100i"
    assert rank.bound(rank.INSERTS) == "z" * rank.MAX
    assert all(rank.valid(value) for value in (rank.bound(0), rank.bound(rank.INSERTS)))


def test_a_move_never_takes_the_form_of_a_new_task_s_rank() -> None:
    # a midpoint that is a head itself is moved up inside its gap; the order is kept
    low, high = "0000001", "0000002"
    middle = rank.between(low, high)
    assert rank.insert_form(middle)
    found = rank.clear([middle], high)
    assert not rank.insert_form(found[0])
    assert low < found[0] < high
    values = rank.clear([rank.inserted(1), rank.inserted(2), "0000002r"], rank.inserted(3))
    assert values == sorted(values)
    assert not any(rank.insert_form(value) for value in values)
    assert values[2] == "0000002r"
    assert rank.clear([], "1") == []


def test_heads_and_ends() -> None:
    assert rank.head(0) == "0000000i"
    assert rank.head(rank.STEP) == "0000100i"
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
