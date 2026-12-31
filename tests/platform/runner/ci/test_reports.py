"""`agent_runner.ci.reports`: the runner relays the hub's record of the controller's own reports (ADR-4550, KONZEPT
E-93) through the CI area; a hub from before the route is asked again after `OFF_S` and says nothing meanwhile, every
other failure is `hub_unavailable`. The controller reads only an answer that fits, and None for every other."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.area import Area
from agent_runner.ci.link import LINE_MAX, LinkDown, LinkRefused
from agent_runner.ci.reports import OFF_S, HubReports, reports_of
from agent_runner.sync.http import HubRefusal, HubTransportError

from .test_controller import _controller
from .test_starts import FakeHub

SHA = "a" * 40
BODY = {"repo": "DFXswiss/agent", "sha": SHA}
RUN = {
    "id": 5,
    "name": "agent/unit",
    "status": "completed",
    "conclusion": "success",
    "as_of": "2026-12-31T02:00:00.000Z",
}
ANSWER: dict[str, Any] = {
    "kept": True,
    "current": True,
    "check_runs": [RUN, {**RUN, "id": 9, "status": "waiting", "conclusion": None}],
    "statuses": [{"context": "agent/ci", "state": "pending"}],
}


def _area(hub: FakeHub, clock: list[float]) -> Area:
    reports = HubReports(hub, lambda _text: None, clock=lambda: clock[0])
    return Area(workvms=None, enqueue_audit=None, log=[].append, reports=reports)  # type: ignore[arg-type]


def test_the_area_relays_the_hubs_answer() -> None:
    hub = FakeHub()
    hub.answers = [ANSWER]
    assert asyncio.run(_area(hub, [0.0]).handle("reports", BODY)) == ANSWER
    assert hub.calls == [("GET", f"/v1/device/github-mirror/dfxswiss/agent/ci-reports?head_sha={SHA}", None)]


def test_a_hub_from_before_the_route_is_left_alone_for_a_while() -> None:
    hub, clock = FakeHub(), [0.0]
    area = _area(hub, clock)
    hub.answers = [HubRefusal(404, "not_found"), ANSWER]
    for clock[0] in (0.0, OFF_S - 1):
        assert asyncio.run(area.handle("reports", BODY)) == {"kept": False}
    assert len(hub.calls) == 1
    clock[0] = OFF_S
    assert asyncio.run(area.handle("reports", BODY)) == ANSWER


@pytest.mark.parametrize("error", [HubRefusal(503, "unavailable"), HubTransportError("timeout")])
def test_a_hub_that_does_not_answer_is_unavailable(error: Exception) -> None:
    hub = FakeHub()
    hub.answers = [error]
    with pytest.raises(LinkRefused, match="hub_unavailable"):
        asyncio.run(_area(hub, [0.0]).handle("reports", BODY))


@pytest.mark.parametrize("change", [{"repo": "x"}, {"sha": "develop"}, {"sha": None}])
def test_another_body_is_refused_before_the_hub_is_asked(change: dict[str, Any]) -> None:
    hub = FakeHub()
    with pytest.raises(LinkRefused, match="request_invalid"):
        asyncio.run(_area(hub, [0.0]).handle("reports", {**BODY, **change}))
    assert hub.calls == []


def test_a_device_that_is_not_enrolled_does_not_know_the_operation() -> None:
    area = Area(workvms=None, enqueue_audit=None, log=[].append)  # type: ignore[arg-type]
    with pytest.raises(LinkRefused, match="unknown_op"):
        asyncio.run(area.handle("reports", BODY))


def test_the_answer_is_read_newest_first_with_a_waiting_run_as_queued() -> None:
    found = reports_of(ANSWER, 7.0)
    assert found is not None
    assert (found.at, found.current, found.statuses) == (7.0, True, {"agent/ci": "pending"})
    assert [(run.number, run.phase, run.conclusion) for run in found.runs] == [
        (9, "queued", None),
        (5, "completed", "success"),
    ]


@pytest.mark.parametrize("answer", [None, {"kept": False}, {"kept": True}, {**ANSWER, "statuses": None}, []])
def test_an_answer_that_does_not_say_is_none(answer: object) -> None:
    assert reports_of(answer, 0.0) is None


@pytest.mark.parametrize(
    "change",
    [
        {"current": False},
        {"check_runs": [RUN, {**RUN, "id": "5"}]},
        {"check_runs": [RUN, {**RUN, "as_of": "x"}]},
        {"statuses": [5]},
    ],
)
def test_an_answer_with_an_entry_that_does_not_fit_proves_nothing_missing(change: dict[str, Any]) -> None:
    found = reports_of({**ANSWER, **change}, 0.0)
    assert found is not None
    assert not found.current
    assert 5 in {run.number for run in found.runs}


def test_the_largest_answer_fits_one_line_of_the_socket() -> None:
    name = "agent/" + "x" * 40
    run = {**RUN, "id": 2**53 - 1, "name": name, "status": "in_progress", "conclusion": "action_required"}
    largest = {**ANSWER, "check_runs": [run] * 200, "statuses": [{"context": name, "state": "pending"}] * 100}
    assert len(json.dumps({**largest, "id": "x" * 64, "ok": True}, separators=(",", ":"))) < LINE_MAX


@pytest.mark.parametrize("error", [LinkDown("x"), LinkRefused("unknown_op"), LinkRefused("hub_unavailable")])
def test_the_controller_waits_when_the_runner_does_not_say(tmp_path: Path, error: Exception) -> None:
    """An older runner refuses the operation: the controller knows nothing then, it does not take it for "none"."""
    control, link, _github, _clock, logs = _controller(tmp_path)
    link.fail["reports"] = [error]
    assert asyncio.run(control.mirrored("example-org/example-repo", SHA)) is None
    assert logs[-1].startswith("ci.reports_unknown error=")
