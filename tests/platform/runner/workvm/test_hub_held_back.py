"""The hub's reason of a waiting work start reaches the device's log and the session (ML-16 of
docs/platform/runner-host-inventory.md, contracts/changes/ML-16-WORK-START-HELD-BACK.md).

Defect c: a ticket waited at the hub with the reason `disk`, while the device logged `held_back=none` from its own
queue and the session read only "Waiting for central VM assignment". The device now passes on what the hub says and
judges nothing (rule E-76); an answer without the field behaves as before.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import snapshot
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import manager as manager_module
from agent_runner.workvm import service
from agent_runner.workvm.manager import STARTING, Starting, Waiter, WorkVms

from .kit import World, session

DISK_MESSAGE = (
    "Waiting for central VM assignment: the disk of this device does not hold the VM now. This device has 4.0 GiB of"
    " disk free for 15.0 GiB needed, 12.0 GiB of memory free for 4.0 GiB needed, and 8 cores for 1 asked."
)
HELD = {
    "reason": "disk",
    "short": ["disk"],
    "disk": {"need_mib": 15360, "free_mib": 4096},
    "memory": {"need_mib": 4096, "free_mib": 12288},
    "cores": {"need": 1, "device": 8},
    "message": DISK_MESSAGE,
}
"""The hub's `held_back` of the production case: 4 GiB of disk for a VM of 15 GiB."""


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def phases(world: World) -> list[str]:
    return [line for line in world.logs if line.startswith("runner.workvm start_phases")]


def link(answer: dict[str, Any]) -> service.HubLink:
    class Link(service.HubLink):
        async def post(self, target: str, body: Any) -> Any:
            del target, body
            return answer

    return Link(SimpleNamespace())


def test_the_link_hands_the_hubs_held_back_on_and_an_old_answer_as_its_state() -> None:
    answered = asyncio.run(link({"state": "waiting", "held_back": HELD}).start_request({}))
    assert answered == {"state": "waiting", "held_back": HELD}
    assert asyncio.run(link({"state": "waiting"}).start_request({})) == "waiting"
    assert asyncio.run(link({"state": "grant"}).start_request({})) == "grant"


def test_the_link_hands_on_how_soon_the_hub_is_to_be_asked_again() -> None:
    """ML-19 (contracts/changes/ML-19-WORK-START-POLL-AFTER.md): the hub judges the ticket right after its answer."""
    soon = {"state": "waiting", "poll_after_ms": 250}
    assert asyncio.run(link(soon).start_request({})) == soon
    both = {**soon, "held_back": HELD}
    assert asyncio.run(link(both).start_request({})) == both


@pytest.mark.parametrize(
    ("answer", "seconds"),
    [
        ({"state": "waiting", "poll_after_ms": 250}, 0.25),
        ({"state": "waiting", "poll_after_ms": 1}, manager_module.POLL_AFTER_MIN),
        ({"state": "waiting", "poll_after_ms": 60_000}, manager_module.QUEUE_POLL),
        ({"state": "waiting", "poll_after_ms": True}, manager_module.QUEUE_POLL),
        ({"state": "waiting", "poll_after_ms": "250"}, manager_module.QUEUE_POLL),
        ({"state": "waiting", "held_back": HELD}, manager_module.QUEUE_POLL),
        ("waiting", manager_module.QUEUE_POLL),
        (manager_module.NO_ANSWER, manager_module.QUEUE_POLL),
    ],
)
def test_the_next_poll_comes_when_the_hub_names_it_and_never_later_than_usual(answer: Any, seconds: float) -> None:
    assert manager_module.poll_after(answer) == seconds


def test_a_start_left_to_the_hubs_worker_is_asked_again_at_once(world: World) -> None:
    """The start whose request met the held placement lock learns its grant after the time the hub named, not after the
    usual interval; the next wait without that field keeps the usual one."""
    slept: list[float] = []

    async def body(vms: WorkVms) -> None:
        answers: list[Any] = [{"state": "waiting", "poll_after_ms": 250}, "waiting"]
        before = vms.deps.sleep

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            await before(seconds)

        async def send(data: Any) -> Any:
            if data["action"] == "close":
                return "closed"
            return answers.pop(0) if answers else "grant"

        vms.deps.start_request, vms.deps.sleep = send, sleep
        assert (await vms.request(session(), {"cpus": 4}))["created"]

    world.run(body)
    assert slept[:2] == [0.25, manager_module.QUEUE_POLL]


def test_the_waiter_keeps_what_the_hub_said_last() -> None:
    waiter = Waiter("0" * 16)
    assert manager_module._hub_held(waiter, {"state": "waiting", "held_back": HELD}) == "waiting"
    assert (waiter.reason, waiter.hub_message) == ("disk", DISK_MESSAGE)
    # a poll before the ticket's retry time, or a hub before ML-16: nothing new, the last word stays
    assert manager_module._hub_held(waiter, "waiting") == "waiting"
    assert (waiter.reason, waiter.hub_message) == ("disk", DISK_MESSAGE)
    busy = {**HELD, "reason": "busy", "message": "Waiting for central VM assignment: another start goes first."}
    assert manager_module._hub_held(waiter, {"state": "waiting", "held_back": busy}) == "waiting"
    assert waiter.reason == "busy"


@pytest.mark.parametrize("answer", ["moving", "grant", {"state": "grant_yield"}, "closed"])
def test_an_answer_other_than_a_wait_drops_the_hubs_sentence_and_keeps_its_reason(answer: Any) -> None:
    """Review 2 of #2233: the sentence of a wait that is over stayed, so a moving or granted start still showed the
    figures of its last wait; the reason stays, as the `start_phases` line names what held the start back last."""
    waiter = Waiter("0" * 16)
    manager_module._hub_held(waiter, {"state": "waiting", "held_back": HELD})
    manager_module._hub_held(waiter, answer)
    assert waiter.hub_message is None
    assert waiter.reason == "disk"


def test_a_poll_the_hub_did_not_answer_keeps_the_hubs_sentence() -> None:
    waiter = Waiter("0" * 16)
    manager_module._hub_held(waiter, {"state": "waiting", "held_back": HELD})
    assert manager_module._hub_held(waiter, manager_module.NO_ANSWER) == manager_module.NO_ANSWER
    assert waiter.hub_message == DISK_MESSAGE


def test_an_old_answer_leaves_the_waiter_as_before() -> None:
    waiter = Waiter("0" * 16)
    assert manager_module._hub_held(waiter, "waiting") == "waiting"
    assert (waiter.reason, waiter.hub_message) == (None, None)


def test_the_hubs_refused_keeps_the_reason_of_the_devices_own_check() -> None:
    waiter = Waiter("0" * 16, reason="memory")  # this device's own check refused the grant (`_held_back`)
    refused = {**HELD, "reason": "refused", "message": "Waiting for central VM assignment: refused."}
    manager_module._hub_held(waiter, {"state": "waiting", "held_back": refused})
    assert waiter.reason == "memory"
    assert waiter.hub_message == "Waiting for central VM assignment: refused."


def test_a_reason_outside_the_contract_never_reaches_a_log_line() -> None:
    waiter = Waiter("0" * 16)
    manager_module._hub_held(waiter, {"state": "waiting", "held_back": {**HELD, "reason": "disk x=1"}})
    assert waiter.reason is None
    manager_module._hub_held(waiter, {"state": "waiting", "held_back": {**HELD, "message": "x" * 900}})
    assert waiter.hub_message is not None
    assert len(waiter.hub_message) == manager_module.HUB_MESSAGE_MAX


def _central(world: World, answers: list[Any]) -> list[str]:
    """A work VM request through the hub whose polls get `answers` in turn, then a grant; the actions sent."""
    actions: list[str] = []

    async def body(vms: WorkVms) -> None:
        async def send(data: Any) -> Any:
            actions.append(data["action"])
            if data["action"] == "close":
                return "closed"
            return answers.pop(0) if answers else "grant"

        vms.deps.start_request = send
        assert (await vms.request(session(), {"cpus": 4}))["created"]

    world.run(body)
    return actions


def test_the_start_logs_the_hubs_reason_as_held_back(world: World) -> None:
    """Red before: the ticket waited for the disk at the hub, and the line said `held_back=none`."""
    actions = _central(world, [{"state": "waiting", "held_back": HELD}, "waiting"])
    assert actions == ["poll", "poll", "poll", "close"]
    assert phases(world)[-1].endswith(" held_back=disk")


def test_an_operation_hears_after_each_poll_why_its_start_waits_and_until_when(world: World) -> None:
    """VM-ROOM-WAITING: red before - the session of a waiting test run read a bare `pending` until the wait ended."""
    heard: list[tuple[str, str | None]] = []
    ends: list[float] = []

    async def body(vms: WorkVms) -> float:
        answers: list[Any] = [{"state": "waiting", "held_back": HELD}, "waiting"]

        async def send(data: Any) -> Any:
            if data["action"] == "close":
                return "closed"
            return answers.pop(0) if answers else "grant"

        def said(operation_id: str, sentence: str | None, end: float) -> None:
            heard.append((operation_id, sentence))
            ends.append(end)

        vms.deps.start_request, vms.deps.wait_said = send, said
        latest = (vms.deps.now() + timedelta(seconds=vms.deps.settings.queue_seconds)).timestamp()
        with manager_module.telling("op-1"):
            assert (await vms.request(session(), {"cpus": 4}))["created"]
        return latest

    latest = world.run(body)
    # the sentence stays between two judgements of the hub, and ends with the grant and with the poll
    assert heard == [("op-1", DISK_MESSAGE), ("op-1", DISK_MESSAGE), ("op-1", None), ("op-1", None)]
    assert ends[0] == ends[1] >= latest


def test_a_start_of_no_operation_tells_nobody(world: World) -> None:
    async def body(vms: WorkVms) -> None:
        async def send(data: Any) -> Any:
            return "closed" if data["action"] == "close" else "grant"

        def said(*_: Any) -> None:
            raise AssertionError("nobody asked")

        vms.deps.start_request, vms.deps.wait_said = send, said
        assert (await vms.request(session(), {"cpus": 4}))["created"]

    world.run(body)


def test_a_wait_during_a_rollout_does_not_count_against_the_queue_time(world: World) -> None:
    """PR 3021: red before - a start that waited while a rollout held its device closed ended `timeout` ("Central VM
    admission timed out.") after `decisions.queue.workvm_s`, however long the hub kept its ticket."""

    answers: list[Any] = [{"state": "waiting", "rollout": True}] * 4 + ["grant"]

    async def body(vms: WorkVms) -> dict[str, Any]:
        async def send(data: Any) -> Any:
            if data["action"] == "close":
                return "closed"
            world.now += timedelta(seconds=vms.deps.settings.queue_seconds * 0.6)
            return answers.pop(0)

        vms.deps.start_request = send
        return await vms.request(session(), {"cpus": 4})

    assert world.run(body)["created"]
    assert answers == []


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (
            {"state": "waiting", "held_back": HELD},
            f"Central VM admission timed out. The hub said last: {DISK_MESSAGE}",
        ),
        ("waiting", "Central VM admission timed out."),
    ],
    ids=["named", "a hub that names nothing"],
)
def test_a_wait_that_times_out_names_what_the_hub_said_last(world: World, answer: Any, message: str) -> None:
    """Red before: the session read only "Central VM admission timed out." after 15 minutes, although the hub had
    named the reason and the figures with every judgement (production 2026-12-28)."""

    async def body(vms: WorkVms) -> OperationFailed:
        async def send(data: Any) -> Any:
            if data["action"] == "close":
                return "closed"
            world.now += timedelta(seconds=vms.deps.settings.queue_seconds * 0.6)
            return answer

        vms.deps.start_request = send
        with pytest.raises(OperationFailed) as failed:
            await vms.request(session(), {"cpus": 4})
        return failed.value

    failed = world.run(body)
    assert (failed.code, failed.retryable, failed.message) == ("timeout", True, message)


def test_the_link_hands_on_that_a_rollout_holds_the_device_closed() -> None:
    answered = asyncio.run(link({"state": "waiting", "held_back": HELD, "rollout": True}).start_request({}))
    assert answered == {"state": "waiting", "held_back": HELD, "rollout": True}
    assert asyncio.run(link({"state": "waiting", "rollout": True}).start_request({})) == {
        "state": "waiting",
        "rollout": True,
    }


def test_a_start_without_the_hubs_reason_logs_as_before(world: World) -> None:
    _central(world, ["waiting"])
    assert phases(world)[-1].endswith(" held_back=none")


def test_the_session_reads_the_hubs_sentence_while_its_start_waits(world: World) -> None:
    async def body(vms: WorkVms) -> list[str]:
        local = session()
        start = Starting(vm=vms._starting(local, "task", "wvm-0000000a", 4), ticket="a" * 16)
        waiter = Waiter("a" * 16)
        vms.hub_calls[waiter.ticket] = waiter
        before = (await vms._starting_answer(local, start))["message"]
        manager_module._hub_held(waiter, {"state": "waiting", "held_back": HELD})
        after = (await vms._starting_answer(local, start))["message"]
        return [before, after]

    before, after = world.run(body)
    assert before == STARTING + " Waiting for central VM assignment."  # a hub before ML-16 names nothing
    assert after == f"{STARTING} {DISK_MESSAGE}"


def test_the_session_no_longer_reads_the_sentence_of_a_wait_once_its_start_is_granted(world: World) -> None:
    async def body(vms: WorkVms) -> str:
        local = session()
        start = Starting(vm=vms._starting(local, "task", "wvm-0000000b", 4), ticket="b" * 16)
        waiter = Waiter("b" * 16)
        vms.hub_calls[waiter.ticket] = waiter
        manager_module._hub_held(waiter, {"state": "waiting", "held_back": HELD})
        manager_module._hub_held(waiter, "grant")
        return str((await vms._starting_answer(local, start))["message"])

    assert world.run(body) == STARTING + " Waiting for central VM assignment."
