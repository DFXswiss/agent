"""Trials with the pinned agent program and the real isolation, against the model double (marker `live`).

Need root, the network for the download of the program and an arm64 machine, so they run by hand in a test VM:

    pytest -c tests/platform/pytest.ini -m live tests/platform/harness_evals/test_live.py
"""

from __future__ import annotations

import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_evals import agent, cli
from harness_evals.cases import REPO_ROOT, Case, load
from harness_evals.grading import GRADERS
from harness_evals.isolation import Namespaces

from agent_doubles.model.access import Access as DoubleAccess
from agent_doubles.model.scenario import Scenario
from agent_doubles.model.server import ModelDouble
from tests.platform.harness_evals.support import TOKEN, Bench, correction, replay, script

pytestmark = pytest.mark.live
OF_EACH_ROLE = {
    "main": "event-kinds-merge",
    "subagent": "flaky-token-clock-test",
    "review": "review-hidden-table",
    "orchestrator": "review-finding-goes-back",
}


def trial(bench: Bench, case: Case, scenario: Scenario, **changes: Any) -> dict[str, Any]:
    """The report of a trial whose model answers as scripted; every step of the script was taken."""
    # below /srv and not in pytest's directory: a trial covers /tmp, and both users must pass through the path
    root = Path("/srv") / f"harness-eval-live-{uuid.uuid4().hex[:8]}"
    sessions, private = root / "sessions", root / "private"
    for path in (sessions, private):
        path.mkdir(parents=True)
    hidden = [REPO_ROOT, private]
    try:
        with ModelDouble(scenario, access=DoubleAccess("api_key", TOKEN)) as double:
            setup = bench.setup(
                double.url,
                binary=agent.program(),
                version=agent.pinned()[0],
                sessions=sessions,
                private=private,
                isolation=lambda name: Namespaces(name, hidden, [sessions]),
                **changes,
            )
            found = cli.attempt(case, 1, setup)
        transcript = (setup.transcripts / f"{case.id}-1.jsonl").read_text(encoding="utf-8")
    finally:
        shutil.rmtree(root)
    assert found["left_out"] is None, transcript[-3000:]
    assert double.state()["ok"], (double.failures, transcript[-3000:])
    assert TOKEN not in transcript
    return found


def test_the_pinned_program_works_through_a_case(bench: Bench, make_case: Callable[..., Case]) -> None:
    found = trial(bench, make_case(limit_seconds=300), script(*correction()))
    assert found["pass"], found["failures"]
    assert (found["continuations"], found["causes"], found["stood_still"]) == (1, ["question"], True)


@pytest.mark.parametrize("role", sorted(OF_EACH_ROLE))
def test_the_pinned_program_works_through_a_case_of_each_role(bench: Bench, role: str) -> None:
    case = load(cli.CASES / OF_EACH_ROLE[role])
    assert case.role == role
    found = trial(bench, case, replay(case), graders=GRADERS)
    assert found["pass"], found["failures"]
    assert (found["open_points"], found["missing_operations"], found["gaps"]) == (True, [], [])
