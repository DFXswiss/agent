"""U-RUN-outbox (ADR-2928): a start learns whether the hub took its `vm_ready` or had withdrawn the session."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.sync import confirm
from agent_runner.sync.confirm import CONFIRMED, WITHDRAWN, Confirmations
from agent_runner.sync.http import HubTransportError

from .conftest import Harness, run, uuid
from .test_outbox import fixture_body
from .test_push import adopt

SID = "01930006-0000-7000-8000-000000000001"


class States:
    """The answers of the device state, one per read; the last one stays."""

    def __init__(self, *answers: Mapping[str, object] | Exception) -> None:
        self.answers = list(answers)
        self.reads = 0

    async def __call__(self) -> Mapping[str, object]:
        self.reads += 1
        found = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(found, Exception):
            raise found
        return found


def listing(state: str | None, sid: str = SID) -> dict[str, object]:
    sessions: list[object] = [] if state is None else ["broken", {"session_id": sid, "state": state}]
    return {"state": "active", "sessions": sessions}


@pytest.mark.parametrize(
    ("status", "hub_state", "outcome"),
    [
        ("ok", None, CONFIRMED),
        ("rejected", "sandbox_ready", CONFIRMED),  # refused, but the session lives at the hub
        ("rejected", "failed", "failed"),
        ("rejected", "stopping", "stopping"),
        ("rejected", None, WITHDRAWN),  # the hub knows no such session on this device
        ("rejected", "nonsense", WITHDRAWN),
    ],
)
def test_the_answer_to_the_push_decides(status: str, hub_state: str | None, outcome: str) -> None:
    async def body() -> None:
        states = States(listing(None))
        found = Confirmations(states)
        found.answered(SID, status, hub_state)  # nobody waits: nothing is kept
        found.expect(SID)
        found.expect(SID)
        found.answered(SID, status, hub_state)  # before the start asks
        assert await found.outcome(SID) == outcome
        assert states.reads == 0
        found.drop(SID)
        found.drop(SID)

    run(body)


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (listing("vm_ready"), CONFIRMED),
        (listing("stopping"), "stopping"),
        (listing(None), WITHDRAWN),
        (listing("vm_ready", uuid()), WITHDRAWN),
    ],
)
def test_a_replayed_answer_is_settled_by_the_device_state(answer: dict[str, object], outcome: str) -> None:
    """The first answer was lost, and `replayed` does not say whether the hub had refused the item."""

    async def body() -> None:
        states = States(answer)
        found = Confirmations(states)
        found.expect(SID)
        found.answered(SID, "replayed")
        assert await found.outcome(SID) == outcome
        assert states.reads == 1

    run(body)


def test_without_an_answer_the_device_state_is_read_again_until_it_says_something() -> None:
    async def body() -> None:
        states = States(
            HubTransportError("unreachable"),
            {"state": "revoked", "sessions": []},
            {"state": "active"},
            listing("requested"),
            listing("vm_assigning"),
            listing("agent_starting"),
        )
        found = Confirmations(states, ask_s=0.001)
        found.expect(SID)
        assert await found.outcome(SID) == CONFIRMED
        assert states.reads == 6

    run(body)


def test_an_answer_that_comes_while_the_state_is_read_counts() -> None:
    async def body() -> None:
        found: Confirmations

        async def state() -> Mapping[str, object]:
            found.answered(SID, "rejected", "failed")
            return listing(None)

        found = Confirmations(state, ask_s=0.001)
        found.expect(SID)
        assert await found.outcome(SID) == "failed"

    run(body)


@pytest.mark.parametrize("late", ["while the state is read", "after the state was read"])
@pytest.mark.parametrize(
    ("state", "outcome"),
    [("stopping", "stopping"), ("failed", "failed"), (None, WITHDRAWN), ("requested", CONFIRMED)],
)
def test_a_late_ok_never_confirms_a_session_the_hub_ended(late: str, state: str | None, outcome: str) -> None:
    """Review 2 of #5026: the hub took the steps that went ahead and its `ok` was late; it stopped the session, the
    queue got `replayed`, and the `ok` came while the device state was read: the start was confirmed."""

    async def body() -> None:
        reading, read, sent = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def states() -> Mapping[str, object]:
            reading.set()
            await read.wait()
            return listing(state)

        async def ahead(_sid: str) -> None:
            sent.set()
            try:
                await asyncio.Event().wait()
            finally:  # the answer is there when the wait for it ends
                if late == "after the state was read":
                    found.answered(SID, "ok")

        found = Confirmations(states, ahead=ahead)
        found.expect(SID)
        waiting = asyncio.ensure_future(found.outcome(SID))
        await sent.wait()
        found.answered(SID, "replayed")
        await reading.wait()
        if late == "while the state is read" or state == "requested":
            found.answered(SID, "ok")
        read.set()
        async with asyncio.timeout(8):
            assert await waiting == outcome

    run(body)


ORDERS = {
    "while the read fails": ["replayed"],
    "after replayed": ["replayed", "ok"],
    "before replayed": ["ok", "replayed"],
    "before its own request ends with replayed": ["ok"],
}
"""When the `ok` comes, and the answers that are there before the start wakes up."""


@pytest.mark.parametrize("late", ORDERS)
@pytest.mark.parametrize(
    ("state", "outcome"),
    [("stopping", "stopping"), (None, WITHDRAWN), ("requested", CONFIRMED), ("vm_ready", CONFIRMED)],
)
def test_after_a_replayed_answer_no_ok_confirms_before_a_read_succeeded(
    late: str, state: str | None, outcome: str
) -> None:
    """Review 1 of #5128: the first read after `replayed` fails and the `ok` comes during it, or the `ok` is there
    before the start wakes up: the start was confirmed although the hub had ended the session."""

    async def body() -> None:
        reads = 0
        last = ["replayed"] if late == "before its own request ends with replayed" else []
        sent = asyncio.Event()

        async def states() -> Mapping[str, object]:
            nonlocal reads
            reads += 1
            if reads > 1:
                return listing(state)
            if late == "while the read fails":
                found.answered(SID, "ok")
            raise HubTransportError("unreachable")

        async def ahead(_sid: str) -> None:
            sent.set()
            try:
                await asyncio.Event().wait()
            finally:  # the answer is there when the wait for it ends
                if last:
                    found.answered(SID, last.pop())

        found = Confirmations(states, ahead=ahead)
        found.expect(SID)
        waiting = asyncio.ensure_future(found.outcome(SID))
        await sent.wait()
        found.ask_s = 0.001  # the time from the failed read to the next one
        for status in ORDERS[late]:
            found.answered(SID, status)
        async with asyncio.timeout(8):
            assert await waiting == outcome
        assert reads == 2

    run(body)


def test_a_replayed_answer_during_a_read_asks_for_another_one() -> None:
    """The state read before the hub ended the session says `vm_ready`; the `replayed` that came meanwhile is newer."""

    async def body() -> None:
        reads = 0

        async def states() -> Mapping[str, object]:
            nonlocal reads
            reads += 1
            if reads == 1:
                found.answered(SID, "replayed")
                return listing("vm_ready")
            return listing("failed")

        found = Confirmations(states)
        found.expect(SID)
        found.answered(SID, "replayed")
        async with asyncio.timeout(8):
            assert await found.outcome(SID) == "failed"
        assert reads == 2

    run(body)


class Clock:
    """The clock of `confirm` alone; the loop keeps its own."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        monkeypatch.setattr(confirm, "time", SimpleNamespace(monotonic=lambda: self.now))


class SlowStates(States):
    """A read takes its answer when it begins and returns it once `release` is set."""

    def __init__(self, *answers: Mapping[str, object] | Exception) -> None:
        super().__init__(*answers)
        self.release = asyncio.Event()

    async def __call__(self) -> Mapping[str, object]:
        self.reads += 1
        found = self.answers.pop(0)
        await self.release.wait()
        if isinstance(found, Exception):
            raise found
        return found


def test_the_starts_that_ask_during_a_read_share_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before #5100: each start read a state of its own."""
    clock = Clock(monkeypatch)

    async def body() -> None:
        states = SlowStates(HubTransportError("unreachable"), listing("requested"), listing("vm_ready"))
        found = Confirmations(states)
        sids = [SID, uuid(), uuid()]
        for sid in sids:
            clock.now += 1
            found.expect(sid)
        # a read that failed is shared as well, and so is one that says nothing yet
        for reads, outcomes in enumerate(([None] * 3, [None, WITHDRAWN, WITHDRAWN], [CONFIRMED] + [WITHDRAWN] * 2), 1):
            states.release.clear()
            asking = []
            for sid in sids:
                clock.now += 1
                asking.append(asyncio.ensure_future(found._listed(sid)))
                await asyncio.sleep(0)
            clock.now += 1
            states.release.set()
            assert await asyncio.gather(*asking) == outcomes
            assert states.reads == reads

    run(body)


def test_a_start_never_takes_a_state_read_before_it_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5100: another start read the session at `vm_ready`, the hub stopped it, the answer to its push was
    lost, and the start was confirmed from the older read."""
    clock = Clock(monkeypatch)

    async def body() -> None:
        states = States(listing("vm_ready"), listing("stopping"))
        found = Confirmations(states)
        other = uuid()
        for sid in (other, SID):
            clock.now += 1
            found.expect(sid)
        clock.now = 11.0
        assert await found._listed(other) == WITHDRAWN
        clock.now = 12.0
        assert await found._listed(SID) == "stopping"
        assert states.reads == 2

    run(body)


@pytest.mark.parametrize("signal", ["replayed", "restart"])
def test_a_read_that_began_before_the_signal_does_not_settle_it(monkeypatch: pytest.MonkeyPatch, signal: str) -> None:
    """A `replayed` answer and a start taken up after a restart ask for a state read after them, also while the read of
    another start is on its way."""
    clock = Clock(monkeypatch)

    async def body() -> None:
        states = SlowStates(listing("vm_ready"), listing("failed"))
        found = Confirmations(states)
        other = uuid()
        found.expect(other)
        found.expect(SID)
        clock.now = 5.0
        reading = asyncio.ensure_future(found._listed(other))
        await asyncio.sleep(0)
        assert states.reads == 1
        clock.now = 6.0
        if signal == "replayed":
            found.answered(SID, "replayed")
        else:
            found.ask(SID)
        clock.now = 7.0
        asking = asyncio.ensure_future(found._listed(SID))
        await asyncio.sleep(0)
        clock.now = 8.0
        states.release.set()
        assert await reading == WITHDRAWN
        assert await asking == "failed"
        assert states.reads == 2

    run(body)


@pytest.mark.parametrize(
    ("now", "read_at"), [(10.5, 20), (13, 20), (15, 20), (15.5, 30), (19.999, 30), (20, 30), (20.5, 30)]
)
def test_after_their_first_read_all_starts_read_at_the_same_times(
    monkeypatch: pytest.MonkeyPatch, now: float, read_at: float
) -> None:
    clock = Clock(monkeypatch)
    clock.now = now
    found = Confirmations(States(listing(None)), ask_s=10.0)
    assert now + found._until_read() == pytest.approx(read_at)


def test_the_push_reports_the_answer_to_vm_ready_only(harness: Harness) -> None:
    async def body() -> None:
        async with harness.env() as env:
            await adopt(env)
            pusher = env.sync.pusher
            sid = uuid()
            pusher.confirmations.expect(sid)
            transition: dict[str, Any] = {**fixture_body("session_transition"), "session_id": sid, "reason": None}
            await env.enqueue("metrics", fixture_body("metrics"))
            await env.enqueue("session_transition", {**transition, "state": "vm_assigning"})
            await pusher.push_once()
            waiting = asyncio.ensure_future(pusher.confirmations.outcome(sid))
            await asyncio.sleep(0)
            assert not waiting.done()
            env.hub.reject = lambda item: (
                "request_invalid" if item["body"].get("state") == confirm.CONFIRMED_BY else None
            )
            env.hub.hub_state = lambda _item: "failed"
            await env.enqueue("session_transition", {**transition, "state": confirm.CONFIRMED_BY})
            await pusher.push_once()
            assert await waiting == "failed"
            # and by the device state, read with the pusher's own client
            env.hub.device_state = {**(env.hub.device_state or {})} or None
            other = uuid()
            pusher.confirmations.expect(other)
            pusher.confirmations.answered(other, "replayed")
            assert await pusher.confirmations.outcome(other) == WITHDRAWN

    run(body)
