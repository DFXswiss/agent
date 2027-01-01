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
from agent_runner.ci.reports import CREATIONS_MAX, OFF_S, Decision, HubReports, Reports, reports_of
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
IDENT = "01a2c799-91c2-7f6d-a505-a03c691cf5f3"
CREATION = {
    "id": IDENT,
    "name": "agent/unit",
    "age": 5,
    "attempts": 1,
    "known": 0,
    "given_up": False,
    "sent": "queued",
    "report": "in_progress",
}
DECIDED = {"id": IDENT, "attempts": 1, "decision": "adopt", "run": 9, "reason": None, "report": None}
REFUSED = {"name": "agent/unit", "report": "queued"}
AS_STATUS = {**REFUSED, "decision": "status", "reason": "github_refused"}
ANSWER: dict[str, Any] = {
    "kept": True,
    "current": True,
    "settled": True,
    "check_runs": [RUN, {**RUN, "id": 9, "status": "waiting", "conclusion": None}],
    "statuses": [{"context": "agent/ci", "state": "pending"}],
    "creations": [DECIDED],
    "refused": None,
}


def _area(hub: FakeHub, clock: list[float]) -> Area:
    reports = HubReports(hub, lambda _text: None, clock=lambda: clock[0])
    return Area(workvms=None, enqueue_audit=None, log=[].append, reports=reports)  # type: ignore[arg-type]


@pytest.mark.parametrize("refused", [None, REFUSED])
def test_the_area_relays_the_hubs_answer(refused: dict[str, str] | None) -> None:
    hub = FakeHub()
    hub.answers = [ANSWER]
    asked = {"age": 7, "creations": [CREATION], "refused": refused}
    assert asyncio.run(_area(hub, [0.0]).handle("reports", {**BODY, **asked})) == ANSWER
    assert hub.calls == [("POST", "/v1/device/github-mirror/dfxswiss/agent/ci-reports", {"head_sha": SHA, **asked})]


def test_a_controller_from_before_the_decisions_gets_the_record() -> None:
    """It names no creation, so the hub decides on none; it reads `current`, which the answer still has."""
    hub = FakeHub()
    hub.answers = [ANSWER]
    assert asyncio.run(_area(hub, [0.0]).handle("reports", BODY)) == ANSWER
    assert hub.calls[0][2] == {"head_sha": SHA, "age": 0, "creations": [], "refused": None}


def test_a_hub_from_before_the_route_is_left_alone_for_a_while() -> None:
    hub, clock = FakeHub(), [0.0]
    area = _area(hub, clock)
    hub.answers = [HubRefusal(404, "not_found"), ANSWER]
    for clock[0] in (0.0, OFF_S - 1):
        assert asyncio.run(area.handle("reports", BODY)) == {"kept": False}
    assert len(hub.calls) == 1
    clock[0] = OFF_S
    assert asyncio.run(area.handle("reports", BODY)) == ANSWER


@pytest.mark.parametrize(
    "error",
    [
        HubRefusal(403, "forbidden"),
        HubRefusal(409, "id_conflict"),
        HubRefusal(503, "unavailable"),
        HubTransportError("timeout"),
    ],
)
def test_a_hub_that_does_not_decide_is_unavailable(error: Exception) -> None:
    """A refusal names no decision, so the device draws none from it (KONZEPT E-76)."""
    hub = FakeHub()
    hub.answers = [error]
    with pytest.raises(LinkRefused, match="hub_unavailable"):
        asyncio.run(_area(hub, [0.0]).handle("reports", BODY))


@pytest.mark.parametrize(
    "change",
    [
        {"repo": "x"},
        {"sha": "develop"},
        {"sha": None},
        {"age": -1},
        {"age": True},
        {"creations": {}},
        {"refused": "agent/unit"},
        {"creations": [CREATION] * (CREATIONS_MAX + 1)},
    ],
)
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
    found = reports_of(ANSWER)
    assert found is not None
    assert (found.settled, found.statuses) == (True, {"agent/ci": "pending"})
    assert found.decisions == {IDENT: Decision(1, "adopt", 9, None)}
    assert [(run.number, run.phase, run.conclusion) for run in found.runs] == [
        (9, "queued", None),
        (5, "completed", "success"),
    ]


@pytest.mark.parametrize("answer", [None, {"kept": True}, {**ANSWER, "statuses": None}, []])
def test_an_answer_that_does_not_say_is_none(answer: object) -> None:
    assert reports_of(answer) is None


def test_a_repository_the_hub_does_not_mirror_has_no_record_but_its_decisions() -> None:
    decided = {**DECIDED, "decision": "create", "run": None, "reason": "unproven", "report": "success"}
    kept = {"kept": False, "settled": False, "creations": [decided], "refused": None}
    told = Decision(1, "create", None, "unproven", "success")
    assert reports_of(kept) == Reports(False, False, (), {}, {IDENT: told})
    assert reports_of({"kept": False}) == Reports(False, False, (), {}, {})  # a hub from before the route


@pytest.mark.parametrize(
    "change",
    [
        {"settled": False},
        {"settled": None},
        {"check_runs": [RUN, {**RUN, "id": "5"}]},
        {"statuses": [5]},
    ],
)
def test_an_answer_with_an_entry_that_does_not_fit_settles_no_commit(change: dict[str, Any]) -> None:
    found = reports_of({**ANSWER, **change})
    assert found is not None
    assert not found.settled
    assert 5 in {run.number for run in found.runs}


@pytest.mark.parametrize(
    ("refused", "read"),
    [
        (AS_STATUS, ("agent/unit", "queued")),
        ({**AS_STATUS, "decision": "wait"}, None),
        ({**AS_STATUS, "report": None}, None),
        (None, None),
        (True, None),
    ],
)
@pytest.mark.parametrize("kept", [True, False])
def test_only_the_hubs_word_lets_a_refused_report_go_out_as_a_status(refused: object, read: object, kept: bool) -> None:
    found = reports_of({**ANSWER, "kept": kept, "refused": refused})
    assert found is not None
    assert found.as_status == read


@pytest.mark.parametrize("entry", [5, {}, {**DECIDED, "attempts": True}, {**DECIDED, "decision": None}])
def test_a_decision_that_does_not_fit_is_none(entry: object) -> None:
    found = reports_of({**ANSWER, "creations": [entry]})
    assert found is not None
    assert found.decisions == {}


def test_the_largest_answer_fits_one_line_of_the_socket() -> None:
    name = "agent/" + "x" * 40
    run = {**RUN, "id": 2**53 - 1, "name": name, "status": "in_progress", "conclusion": "action_required"}
    largest = {**ANSWER, "check_runs": [run] * 200, "statuses": [{"context": name, "state": "pending"}] * 100}
    decided = {**DECIDED, "attempts": 10**6, "run": 2**53 - 1, "reason": "unproven", "report": "in_progress"}
    largest |= {"creations": [decided] * CREATIONS_MAX, "refused": {**AS_STATUS, "name": name, "report": "in_progress"}}
    assert len(json.dumps({**largest, "id": "x" * 64, "ok": True}, separators=(",", ":"))) < LINE_MAX


@pytest.mark.parametrize("error", [LinkDown("x"), LinkRefused("unknown_op"), LinkRefused("hub_unavailable")])
def test_the_controller_waits_when_the_runner_does_not_say(tmp_path: Path, error: Exception) -> None:
    """An older runner refuses the operation: the controller knows nothing then, it does not take it for "none"."""
    control, link, _github, _clock, logs = _controller(tmp_path)
    link.fail["reports"] = [error]
    assert asyncio.run(control.mirrored("example-org/example-repo", SHA, 7, [CREATION], None)) is None
    assert logs[-1].startswith("ci.reports_unknown error=")
