"""The registration towards a hub that answers before its decision (ADR-5802, `Registrar`): the runner sends `later`
only when the hub names it, asks for the decision until it is there, and carries nothing out before."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, cast

from agent_runner.operations.register import ANSWER_TARGET, TARGET, Decision, Registrar, hub_answers_later
from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError

OPERATION = "0193002d-0000-7000-8000-00000000002d"
QUEUED = {"queued": OPERATION}
ACCEPTED = {"state": "accepted"}
BODY = {"operation_id": OPERATION, "type": "github.comment"}


class Hub:
    """A hub that gives the scripted answers in their order, and the clock the runner sleeps on."""

    def __init__(self, *answers: Mapping[str, Any] | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, bool]] = []
        """Each call: its path, and whether its body said `later`."""
        self.now = 0.0
        self.lines: list[str] = []

    async def request(self, _method: str, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((target, body.get("later") is True))
        if target == ANSWER_TARGET:
            assert body == {"operation_id": OPERATION}
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def sleep(self, seconds: float) -> None:
        self.now += seconds

    def send(self, *, later: bool = True, deadline: float = 600.0) -> Decision | None:
        registrar = Registrar(
            cast(HubClient, self),
            clock=lambda: self.now,
            sleep=self.sleep,
            random=lambda: 0.5,
            log=self.lines.append,
            later=lambda: later,
        )
        return asyncio.run(registrar.send(OPERATION, BODY, deadline))


def _state(decision: Decision | None) -> str | None:
    return None if decision is None else decision.state


def test_only_true_in_the_device_state_makes_the_hub_answer_later() -> None:
    assert hub_answers_later({"operation_answers_later": True})
    for desired in (None, {}, {"operation_answers_later": 1}, {"operation_answers_later": False}):
        assert not hub_answers_later(desired)


def test_an_older_hub_gets_no_later() -> None:
    hub = Hub(ACCEPTED)
    assert _state(hub.send(later=False)) == "accepted"
    assert hub.calls == [(TARGET, False)]


def test_a_decision_at_once_needs_no_ask() -> None:
    hub = Hub(ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert hub.calls == [(TARGET, True)]


def test_a_queued_registration_is_asked_for_until_it_is_decided() -> None:
    hub = Hub(QUEUED, QUEUED, QUEUED, ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert hub.calls == [(TARGET, True), *[(ANSWER_TARGET, False)] * 3]


def test_a_hub_that_no_longer_holds_it_gets_the_registration_again() -> None:
    hub = Hub(QUEUED, HubRefusal(404, "not_found"), ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert [target for target, _later in hub.calls] == [TARGET, ANSWER_TARGET, TARGET]


def test_a_lost_ask_registers_again() -> None:
    hub = Hub(QUEUED, HubTransportError("hub_unreachable"), ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert [target for target, _later in hub.calls] == [TARGET, ANSWER_TARGET, TARGET]


def test_a_refusal_of_the_registration_comes_through_the_ask() -> None:
    decision = Hub(QUEUED, HubRefusal(403, "forbidden")).send()
    assert decision is not None
    assert (decision.error_code, decision.status) == ("forbidden", 403)


def test_a_hub_put_back_to_an_older_version_gets_it_without_later() -> None:
    hub = Hub(HubRefusal(400, "request_invalid"), ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert hub.calls == [(TARGET, True), (TARGET, False)]


def test_a_body_the_hub_refuses_either_way_is_refused() -> None:
    hub = Hub(HubRefusal(400, "request_invalid"))
    decision = hub.send()
    assert decision is not None
    assert (decision.error_code, decision.status) == ("request_invalid", 400)
    assert len(hub.calls) == 2


def test_no_decision_before_the_deadline_is_none() -> None:
    hub = Hub(QUEUED)
    assert hub.send(deadline=2.0) is None
    assert hub.now == 2.0
    assert hub.lines == [f"runner.operations register_retry operation_id={OPERATION} reason=queued"]


def test_queued_beside_a_decision_is_no_answer() -> None:
    hub = Hub({**ACCEPTED, **QUEUED}, ACCEPTED)
    assert _state(hub.send()) == "accepted"
    assert hub.lines == [f"runner.operations register_retry operation_id={OPERATION} reason=decision_invalid"]
