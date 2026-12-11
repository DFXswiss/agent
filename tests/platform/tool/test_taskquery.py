"""U-TOOL (ADR-906 section 6; work package WM-10): the agent tool's parser of the query language against the shared
vectors `contracts/vectors/query/parse.json` - the file the web client's parser is tested against as well - and the
bounds of a query text."""

from __future__ import annotations

import json
from typing import Any

import pytest

from agent_platform import taskquery
from tests.platform.contracts.harness import CONTRACTS

VECTORS = json.loads((CONTRACTS / "vectors" / "query" / "parse.json").read_text(encoding="utf-8"))
CASES: list[dict[str, Any]] = VECTORS["cases"]


def _refusal(text: str) -> tuple[str, int]:
    with pytest.raises(taskquery.QueryError) as refused:
        taskquery.parse(text)
    return refused.value.code, refused.value.position


def test_the_vectors_cover_trees_and_every_refusal() -> None:
    codes = {case["error"]["code"] for case in CASES if "error" in case}
    # every code a short text can reach; the bounds of length and number are the cases below
    assert codes == set(taskquery.CODES) - {"too_long"}
    assert sum("tree" in case for case in CASES) > 50


@pytest.mark.parametrize("case", CASES, ids=[f"{index}:{case['text'][:40]}" for index, case in enumerate(CASES)])
def test_a_text_parses_as_the_shared_vectors_say(case: dict[str, Any]) -> None:
    if "error" in case:
        assert _refusal(case["text"]) == (case["error"]["code"], case["error"]["position"])
    else:
        assert taskquery.parse(case["text"]) == case["tree"]


def test_which_reading_of_a_word_wins() -> None:
    """A handle, a date, a duration, a number, a key, a function, else a bare string - and a quoted text is a
    string whatever it looks like."""

    def value(text: str) -> Any:
        return taskquery.parse(f"a = {text}")["where"]["value"]

    assert value("#12") == {"handle": 12}
    assert value("2026-12-01") == {"date": "2026-12-01"}
    assert value("-7d") == {"duration": "-7d"}
    assert value("-7") == {"number": "-7"}
    assert value("ABC-12") == {"key": "ABC-12"}
    assert value("abc-12") == {"string": "abc-12"}
    assert value("now()") == {"fn": "now", "args": []}
    assert value("Now") == {"string": "Now"}
    for text in ("#12", "2026-12-01", "-7d", "-7", "ABC-12", "now()", "AND"):
        assert value(f'"{text}"') == {"string": text}


def test_the_bounds_of_a_query() -> None:
    longest = "a = " + "x" * (taskquery.MAX_TEXT - 4)
    assert taskquery.parse(longest)["where"]["value"] == {"string": "x" * (taskquery.MAX_TEXT - 4)}
    assert _refusal(longest + "x") == ("too_long", taskquery.MAX_TEXT)
    clauses = " AND ".join(["a = 1"] * taskquery.MAX_CLAUSES)
    assert len(taskquery.parse(clauses)["where"]["and"]) == taskquery.MAX_CLAUSES
    assert _refusal(clauses + " AND a = 1") == ("too_many", len(clauses) + 5)
    values = ", ".join(["1"] * taskquery.MAX_VALUES)
    assert len(taskquery.parse(f"a IN ({values})")["where"]["values"]) == taskquery.MAX_VALUES
    assert _refusal(f"a IN ({values}, 1)")[0] == "too_many"
    order = ", ".join("abc"[: taskquery.MAX_ORDER])
    assert len(taskquery.parse(f"ORDER BY {order}")["order"]) == taskquery.MAX_ORDER
    assert _refusal(f"ORDER BY {order}, d")[0] == "too_many"
    arguments = ", ".join(["1"] * taskquery.MAX_ARGS)
    assert len(taskquery.parse(f"a = f({arguments})")["where"]["value"]["args"]) == taskquery.MAX_ARGS
    assert _refusal(f"a = f({arguments}, 1)")[0] == "too_many"


def test_the_depth_of_a_tree() -> None:
    assert taskquery.depth(None) == 0
    assert taskquery.depth(taskquery.parse("a = 1")["where"]) == 1
    assert taskquery.depth(taskquery.parse("NOT (a = 1 AND (b = 2 OR c = 3))")["where"]) == 4
    # brackets alone make no tree deeper, but no more than the bound may nest
    assert taskquery.depth(taskquery.parse("(" * 8 + "a = 1" + ")" * 8)["where"]) == 1
    assert _refusal("(" * 9 + "a = 1" + ")" * 9) == ("too_deep", 8)
    chain = "a = 1"
    for _level in range(taskquery.MAX_DEPTH - 1):
        chain = f"NOT ({chain})"
    assert taskquery.depth(taskquery.parse(chain)["where"]) == taskquery.MAX_DEPTH
    assert _refusal(f"NOT ({chain})") == ("too_deep", 0)
