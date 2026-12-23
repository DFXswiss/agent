"""`agent_runner.ci.starts.HubStarts`: the runner relays the hub's starts of heavy checks to the CI controller; while
the hub's switch is off (`404`) it rests `OFF_S` and answers none, a refused end is `ended` or `not_found`, and every
other failure `hub_unavailable`."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_runner.ci.link import LinkRefused
from agent_runner.ci.starts import OFF_S, HubStarts
from agent_runner.sync.http import HubRefusal, HubTransportError

START = "01930000-0000-7000-8000-000000000001"
ITEM = {
    "id": START,
    "repo": "DFXswiss/agent",
    "number": 7,
    "head_sha": "a" * 40,
    "checks": ["e2e"],
    "created_at": "2026-12-23T18:00:00.000Z",
}


class FakeHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object | None]] = []
        self.answers: list[dict[str, object] | Exception] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.calls.append((method, target, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _starts(hub: FakeHub, clock: list[float]) -> HubStarts:
    return HubStarts(hub, lambda _text: None, clock=lambda: clock[0])


def test_the_open_starts_are_read_and_checked() -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"starts": [ITEM, {"id": 1}], "cut": False}]
    found = asyncio.run(_starts(hub, clock).open())
    assert found == [{"id": START, "repo": "dfxswiss/agent", "number": 7, "head_sha": "a" * 40, "checks": ["e2e"]}]
    assert hub.calls == [("GET", "/v1/device/ci-starts", None)]


def test_while_the_switch_is_off_the_read_rests() -> None:
    hub, clock = FakeHub(), [0.0]
    starts = _starts(hub, clock)
    hub.answers = [HubRefusal(404, "not_found")]
    assert asyncio.run(starts.open()) == []
    clock[0] = OFF_S - 1
    assert asyncio.run(starts.open()) == []
    assert len(hub.calls) == 1  # not asked again within `OFF_S`
    clock[0] = OFF_S
    hub.answers = [{"starts": [ITEM], "cut": False}]
    assert len(asyncio.run(starts.open())) == 1


@pytest.mark.parametrize(
    ("failure", "code"),
    [(HubRefusal(409, "conflict"), "ended"), (HubRefusal(404, "not_found"), "not_found")],
)
def test_a_refused_end_names_why(failure: Exception, code: str) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [failure]
    with pytest.raises(LinkRefused) as refused:
        asyncio.run(_starts(hub, clock).end(START, "taken", None))
    assert refused.value.code == code


def test_an_end_reaches_the_hub_once() -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [{"state": "refused"}]
    assert asyncio.run(_starts(hub, clock).end(START, "refused", "unknown_check")) == "refused"
    assert hub.calls == [("POST", f"/v1/device/ci-starts/{START}", {"outcome": "refused", "reason": "unknown_check"})]


@pytest.mark.parametrize("failure", [HubRefusal(503, "unavailable"), HubTransportError("hub_unreachable")])
def test_any_other_failure_is_hub_unavailable(failure: Any) -> None:
    hub, clock = FakeHub(), [0.0]
    hub.answers = [failure, failure]
    starts = _starts(hub, clock)
    for call in (starts.open(), starts.end(START, "taken", None)):
        with pytest.raises(LinkRefused) as refused:
            asyncio.run(call)
        assert refused.value.code == "hub_unavailable"
