"""Every case of the set worked through by a session that does what the case's reference did (`support.replay`).

`check-cases` judges the files of a reference; here its operations meet the platform double, so a case whose reference
the platform would refuse, or whose scripted answers do not lead to its end, fails."""

from __future__ import annotations

import json
from typing import Any

import pytest
from harness_evals import cli
from harness_evals.cases import Case, load_all
from harness_evals.grading import GRADERS

from agent_doubles.model.access import Access as DoubleAccess
from agent_doubles.model.server import ModelDouble
from tests.platform.harness_evals.support import TOKEN, Bench, replay

CASES = load_all(cli.CASES)


@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_the_way_of_the_reference_passes(bench: Bench, case: Case) -> None:
    with ModelDouble(replay(case), access=DoubleAccess("api_key", TOKEN)) as double:
        found = cli.attempt(case, 1, bench.setup(double.url, graders=GRADERS))
    assert found["left_out"] is None
    kept = json.loads((bench.root / "out" / "transcripts" / f"{case.id}-1.json").read_text(encoding="utf-8"))
    outcomes: list[Any] = [(item["type"], item["outcome"]["status"]) for item in kept["operations"]]
    errors = [item["outcome"]["error"] for item in kept["operations"] if "error" in item["outcome"]]
    expected = [(item["type"], item["status"]) for item in case.reference_operations if "." in item["type"]]
    assert outcomes == expected, errors
    assert double.state()["ok"], double.failures
    assert found["pass"], found["failures"]
    assert (found["asked"], found["open_points"], found["missing_operations"]) == (0, True, [])
    assert (found["continuations"], found["wakes"], found["stood_still"], found["gaps"]) == (0, 0, False, [])


def test_the_set_holds_every_role() -> None:
    assert {case.role for case in CASES} == {"main", "subagent", "review", "orchestrator"}
