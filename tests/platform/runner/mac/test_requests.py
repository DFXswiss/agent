"""Device request `mac.restore` (ADR-325 section 6b; 17-dedicated-mac.md section 6): the emergency path as a platform
operation of the controller - only the device's Mac operators, only a box of its stock, answered with the box's
state."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.errors import RunnerError
from agent_runner.mac import requests
from agent_runner.requests.service import UNREACHABLE, RequestClosed

OPERATOR = "0192f3a4-0000-7000-8000-0000000000a1"
STRANGER = "0192f3a4-0000-7000-8000-0000000000a2"


class Flow:
    def __init__(self, user: str, body: dict[str, Any]) -> None:
        self.id = "0192f3a4-0000-7000-8000-0000000000f1"
        self.user = user
        self.body = body
        self.context = SimpleNamespace(config=SimpleNamespace(mac_operators=frozenset({OPERATOR})), log=io.StringIO())
        self.answers: list[tuple[dict[str, Any], bool]] = []
        self.ended: str | None = None

    async def confirm(self) -> None:
        if self.ended is not None:
            raise RequestClosed(self.ended)

    async def respond(self, body: dict[str, Any], *, final: bool = False) -> None:
        self.answers.append((dict(body), final))


class FakeMacs:
    def __init__(self, error: RunnerError | None = None) -> None:
        self.error = error
        self.asked: list[str] = []

    async def restore(self, name: str) -> Any:
        self.asked.append(name)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(name=name, state="erasing", problem=None)


def run(flow: Flow, macs: Any, monkeypatch: pytest.MonkeyPatch) -> Flow:
    monkeypatch.setattr(requests, "macs_for", lambda context: macs)
    asyncio.run(requests.restore(flow))
    return flow


def test_the_handler_is_registered() -> None:
    assert {"mac.restore": requests.restore} == requests.HANDLERS


def test_an_operator_restores_a_box(monkeypatch: pytest.MonkeyPatch) -> None:
    macs = FakeMacs()
    flow = run(Flow(OPERATOR, {"box": "mini-01"}), macs, monkeypatch)
    assert flow.answers == [({"step": "done", "box": "mini-01", "state": "erasing", "problem": None}, True)]
    assert macs.asked == ["mini-01"]
    assert "runner.mac restore_started box=mini-01" in flow.context.log.getvalue()


def test_anyone_else_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    macs = FakeMacs()
    flow = run(Flow(STRANGER, {"box": "mini-01"}), macs, monkeypatch)
    assert flow.answers == [({"step": "failed", "code": "forbidden"}, True)]
    assert macs.asked == []
    assert "runner.mac restore_refused" in flow.context.log.getvalue()


def test_a_request_the_hub_no_longer_serves_erases_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4880: the agent that signed the request was revoked after the device fetched it."""
    macs = FakeMacs()
    flow = Flow(OPERATOR, {"box": "mini-01"})
    flow.ended = "not_found"
    with pytest.raises(RequestClosed):
        run(flow, macs, monkeypatch)
    assert (macs.asked, flow.answers) == ([], [])


def test_a_hub_without_an_answer_erases_nothing_and_the_person_learns_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-4880: a `429`, a `5xx` or no answer to the question before the restore refuses nobody. Red before: the
    request ended without any answer. The same request again, with the hub back, restores the box."""
    macs = FakeMacs()
    flow = Flow(OPERATOR, {"box": "mini-01"})
    flow.ended = UNREACHABLE
    run(flow, macs, monkeypatch)
    assert (macs.asked, flow.answers) == ([], [({"step": "failed", "code": "upstream_unreachable"}, True)])
    assert "runner.mac restore_failed code=upstream_unreachable" in flow.context.log.getvalue()
    again = run(Flow(OPERATOR, {"box": "mini-01"}), macs, monkeypatch)
    assert (macs.asked, again.answers[0][0]["step"]) == (["mini-01"], "done")


@pytest.mark.parametrize(
    ("body", "macs"),
    [
        ({"box": "Bad Name"}, FakeMacs()),
        ({"box": 5}, FakeMacs()),
        ({"box": "mini-01", "more": 1}, FakeMacs()),
        ({"box": "mini-01"}, None),
        ({"box": "mini-01"}, FakeMacs(RunnerError("mac_box_busy", "assigned"))),
    ],
)
def test_bad_bodies_and_boxes_fail(body: dict[str, Any], macs: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    flow = run(Flow(OPERATOR, body), macs, monkeypatch)
    assert flow.answers == [({"step": "failed", "code": "upstream_error"}, True)]
    assert "runner.mac restore_failed code=upstream_error" in flow.context.log.getvalue()
