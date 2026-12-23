"""U-RUN-guestlink (ML-06, first part; Review 2 of #2235, fix 7): the runner's real calls of the hub's guest link routes
(`agent_runner.workvm.service.HubLink.guest_link`, `guest_states`, `guest_end`) and the health pass's end of a deleted
VM's links. Only the device's signed hub client is replaced, at its `request` (`Hub`): the bodies the runner sends, the
answers it parses, malformed answers, `404` and other refusals and transport failures run through the real code."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm import service
from agent_runner.workvm.manager import GuestState, WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import World, session

START = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
TASK = "0192f3a4-0000-7000-8000-000000000001"
VM = WorkVm(
    id="wvm-0a1b2c3d",
    lima_name="agent-wvm-0a1b2c3d",
    slot=0,
    scope="task",
    task_id=TASK,
    session_id=None,
    requested_by=TASK,
    implicit=False,
    org_id="0192f3a4-0000-7000-8000-000000000002",
    wg_id="0192f3a4-0000-7000-8000-000000000003",
    owner_id=None,
    size=None,
    cpus=4,
    memory_mib=8192,
    disk_gib=50,
    image="img",
    state="running",
    created_at=START,
    last_used_at=START,
    stopped_at=None,
)
"""A running work VM as the runner's store holds it; the hub calls read only its ID."""


class Hub:
    """The device's signed hub client at its `request`: records each request and answers from `answers` per method
    and target - an object, or an exception raised."""

    def __init__(self, **answers: object) -> None:
        self.answers = answers
        self.requests: list[tuple[str, str, object | None]] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.requests.append((method, target, body))
        found = self.answers[f"{method} {target}"]
        if isinstance(found, BaseException):
            raise found
        assert isinstance(found, dict)
        return {str(key): value for key, value in found.items()}


def _link(hub: Hub) -> service.HubLink:
    link = service.HubLink(SimpleNamespace())
    link._env = lambda: SimpleNamespace(hub=hub)  # type: ignore[method-assign]
    return link


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


POST = "POST /v1/device/guest-links"
GET = "GET /v1/device/guest-links"
END = "POST /v1/device/guest-links/end"


def test_a_link_is_asked_for_with_the_vm_and_answered_as_the_stdin_of_the_ask() -> None:
    hub = Hub(**{POST: {"link": "x", "code": "C0de", "expires_at": "t", "hub": "https://agent.example.org"}})
    found = _run(_link(hub).guest_link(VM))
    assert hub.requests == [("POST", "/v1/device/guest-links", {"vm_kind": "work", "vm_id": VM.id})]
    assert found == b'{"hub":"https://agent.example.org","code":"C0de"}'
    assert json.loads(found) == {"hub": "https://agent.example.org", "code": "C0de"}  # nothing else reaches the VM


def test_a_hub_without_the_route_gives_no_link_and_any_other_refusal_raises() -> None:
    assert _run(_link(Hub(**{POST: HubRefusal(404, "not_found")})).guest_link(VM)) is None
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{POST: HubRefusal(403, "forbidden")})).guest_link(VM))
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{POST: HubTransportError("hub_unreachable")})).guest_link(VM))
    with pytest.raises(KeyError):  # an answer without the code is no link
        _run(_link(Hub(**{POST: {"link": "x"}})).guest_link(VM))


def test_the_states_are_read_per_vm_with_their_enrollment() -> None:
    answer = {
        "links": [
            {"vm_id": "wvm-0a1b2c3d", "link": "a", "state": "live", "enrolled": True},
            {"vm_id": "wvm-1b2c3d4e", "link": "b", "state": "pending", "enrolled": False},
        ],
        "report_s": 30,
    }
    hub = Hub(**{GET: answer})
    assert _run(_link(hub).guest_states()) == {  # the answer names no `own_ask_max_s`: reported as missing
        "wvm-0a1b2c3d": GuestState(state="live", enrolled=True, own_ask_fault="missing"),
        "wvm-1b2c3d4e": GuestState(state="pending", enrolled=False, own_ask_fault="missing"),
    }
    assert hub.requests == [("GET", "/v1/device/guest-links", None)]


@pytest.mark.parametrize(
    "entry",
    [
        {"vm_id": "wvm-2c3d4e5f", "link": "c", "state": "silent"},
        {"vm_id": "wvm-2c3d4e5f", "link": "c", "state": "silent", "enrolled": "yes"},
        {"vm_id": 7, "state": "live", "enrolled": True},
        {"vm_id": "wvm-2c3d4e5f", "state": 3, "enrolled": True},
        "live",
    ],
    ids=["no-enrolled", "enrolled-no-boolean", "vm-id-no-text", "state-no-text", "no-object"],
)
def test_an_entry_outside_its_form_fails_the_whole_read(entry: object) -> None:
    """Review 2 of #2235 at fb6ceffa (E-76, ADR-820 §4 and §5): an entry the contract does not allow is never left out
    silently (its VM would look unlinked and be asked for a new link): the read fails, and the health pass logs it as
    `guest_states_unread` and asks for no link in that pass."""
    good = {"vm_id": "wvm-0a1b2c3d", "link": "a", "state": "live", "enrolled": True}
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": [good, entry], "report_s": 30, "own_ask_max_s": 600}})).guest_states())


@pytest.mark.parametrize(
    ("desired", "unreadable"),
    [
        (None, False),
        ({}, False),
        ({"guest_links": True}, False),
        ({"guest_links": False}, False),
        ({"guest_links": "true"}, True),
        ({"guest_links": 1}, True),
        ({"guest_links": None}, True),
    ],
    ids=["no-state", "absent", "on", "off", "text", "number", "null"],
)
def test_a_guest_links_that_is_no_boolean_is_unreadable(desired: Any, unreadable: bool) -> None:
    """Review 2 of #2235 at fb6ceffa: as `vm.pool.warm_pool_unreadable`, a present `guest_links` that is no boolean is
    reported (`decision_missing`), never taken as a silent off; an absent one is the switch off."""
    assert service.guest_links_unreadable(desired) is unreadable


def test_each_state_carries_the_hubs_own_ask_bound_of_the_answer() -> None:
    """Review 2 of #2235, C2 (E-76): the hub names `own_ask_max_s` in its answer, and every state of that answer
    carries exactly it; the device has no figure of its own."""
    answer = {
        "links": [
            {"vm_id": "wvm-0a1b2c3d", "link": "a", "state": "live", "enrolled": True},
            {"vm_id": "wvm-1b2c3d4e", "link": "b", "state": "silent", "enrolled": True},
        ],
        "report_s": 30,
        "own_ask_max_s": 600,
    }
    assert _run(_link(Hub(**{GET: answer})).guest_states()) == {
        "wvm-0a1b2c3d": GuestState(state="live", enrolled=True, own_ask_max_s=600),
        "wvm-1b2c3d4e": GuestState(state="silent", enrolled=True, own_ask_max_s=600),
    }


@pytest.mark.parametrize(
    ("value", "found", "fault"),
    [
        (600, 600, None),
        (1, 1, None),
        (3600, 3600, None),
        (0, None, "unreadable"),
        (3601, None, "unreadable"),
        (-5, None, "unreadable"),
        (True, None, "unreadable"),
        (600.0, None, "unreadable"),
        ("600", None, "unreadable"),
        (None, None, "unreadable"),
    ],
    ids=["hub", "lowest", "highest", "zero", "too-long", "negative", "boolean", "float", "text", "null"],
)
def test_an_own_ask_bound_outside_the_contract_is_none_and_named_as_unreadable(
    value: object, found: int | None, fault: str | None
) -> None:
    """Review 2 of #2235, C2, and at fb6ceffa: a value outside the contract's form (`device-guest-links.response.json`:
    an integer from 1 to 3600) is treated as none, as is an answer without it, so no state spares a VM its own ask; the
    state names why (`unreadable`, `missing`), and the health pass reports it as `decision_missing`."""
    assert service.own_ask_of({"links": [], "own_ask_max_s": value}) == found
    assert service.own_ask_fault({"links": [], "own_ask_max_s": value}) == fault
    assert service.own_ask_of({"links": []}) is None
    assert service.own_ask_fault({"links": []}) == "missing"
    live = {"vm_id": "wvm-0a1b2c3d", "link": "a", "state": "live", "enrolled": True}
    answer = {"links": [live], "own_ask_max_s": value}
    states = _run(_link(Hub(**{GET: answer})).guest_states())
    expected = GuestState(state="live", enrolled=True, own_ask_max_s=found, own_ask_fault=fault)
    assert states == {"wvm-0a1b2c3d": expected}


def test_states_without_the_route_are_none_and_a_malformed_answer_raises() -> None:
    assert _run(_link(Hub(**{GET: HubRefusal(404, "not_found")})).guest_states()) == {}
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": "live"}})).guest_states())
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{GET: HubRefusal(500, "internal")})).guest_states())


def test_the_end_of_a_vm_is_sent_and_a_hub_without_the_route_is_no_failure() -> None:
    hub = Hub(**{END: {"ended": 1}})
    _run(_link(hub).guest_end(VM))
    assert hub.requests == [("POST", "/v1/device/guest-links/end", {"vm_id": VM.id})]
    _run(_link(Hub(**{END: HubRefusal(404, "not_found")})).guest_end(VM))
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{END: HubRefusal(403, "forbidden")})).guest_end(VM))


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


@pytest.mark.parametrize("named", [True, False], ids=["named", "not-named"])
def test_a_deleted_vm_ends_its_links_only_while_the_device_state_names_them(world: World, named: bool) -> None:
    ended: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_end(vm: WorkVm) -> None:
            ended.append(vm.id)

        vms.deps.guest_links = lambda: named
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id

    vm_id = world.run(body)
    assert ended == ([vm_id] if named else [])


def test_a_failed_end_is_logged_and_the_deletion_stands(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, bool]:
        async def broken(vm: WorkVm) -> None:
            raise HubTransportError("hub_unreachable")

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = broken
        vm = await vms.obtain(session(), scope="task", cpus=4)
        deleted = await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id, deleted

    vm_id, deleted = world.run(body)
    assert deleted is True
    assert any(line.startswith(f"runner.workvm guest_end_unsent workvm_id={vm_id}") for line in world.logs)


def test_a_hub_that_does_not_answer_delays_no_deletion_and_the_end_is_still_sent(world: World) -> None:
    """Review 2 of #2235, L1: the first end is sent in a task of its own as well, so a hub that accepts the connection
    and does not answer (up to the hub client's deadline) delays neither the deletion nor the end of the VM's runs; the
    end still reaches the hub once it answers."""
    calls: list[str] = []
    sent: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool, list[str], list[str], int]:
        answer = asyncio.Event()

        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            await answer.wait()  # the hub does not answer until the test lets it
            sent.append(vm.id)

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        # the deletion returns although the hub has not answered (a wait for it would run into the time-out)
        deleted = await asyncio.wait_for(vms.delete(vm, reason="released"), timeout=5)
        await asyncio.sleep(0)  # the end's task starts its call, which hangs
        called, answered, pending = list(calls), list(sent), len(vms.guest_ends)
        answer.set()
        await asyncio.wait_for(asyncio.gather(*vms.guest_ends), timeout=5)
        return vm.id, deleted, called, answered, pending

    vm_id, deleted, called, answered, pending = world.run(body)
    assert deleted is True
    assert (called, answered, pending) == ([vm_id], [], 1)  # the call was under way, unanswered, beside the deletion
    assert sent == [vm_id]  # and the end was sent once the hub answered
    assert not any("guest_end_unsent" in line for line in world.logs)


def _held(seconds: int | None) -> HubRefusal:
    """The hub's `429` while a sign-in of the VM holds its link lock, with the delay its `Retry-After` named."""
    return HubRefusal(429, "rate_limited", retry_after=seconds)


@pytest.mark.parametrize(
    ("refusals", "sent", "slept", "unsent"),
    [
        ([_held(1)], 2, [1.0], 0),
        ([_held(2), _held(5)], 3, [2.0, 5.0], 0),
        ([_held(1), _held(None)], 2, [1.0], 1),
        ([_held(None)], 1, [], 1),
        ([HubTransportError("hub_unreachable")], 1, [], 1),
    ],
    ids=["delay-then-sent", "two-delays", "delay-then-none", "no-delay", "no-answer"],
)
def test_an_end_is_sent_again_only_after_the_delay_the_hub_names(
    world: World, refusals: list[Exception], sent: int, slept: list[float], unsent: int
) -> None:
    """Fix 1 of Review 2, third pass: the hub decides the retry (E-76). A refusal that names a delay
    (`HubRefusal.retry_after`) is sent again after exactly that delay, once per such refusal, in a task beside the
    deletion; a refusal or failure without one is logged and nothing more is sent."""
    calls: list[str] = []
    answers = list(refusals)

    async def body(vms: WorkVms) -> tuple[str, bool]:
        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            if answers:
                raise answers.pop(0)

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.sleeps.clear()
        deleted = await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id, deleted

    vm_id, deleted = world.run(body)
    assert deleted is True
    assert calls == [vm_id] * sent
    assert world.sleeps == slept
    found = sum(line.startswith(f"runner.workvm guest_end_unsent workvm_id={vm_id}") for line in world.logs)
    assert found == unsent


def test_a_deferred_end_sends_nothing_once_the_device_state_no_longer_names_the_links(world: World) -> None:
    """Fix 2 of Review 2, fourth pass: the switch is turned off while a deferred end waits; after the wait the runner
    reads the device state again and ends the task without calling the hub."""
    named = [True]
    calls: list[str] = []

    def switched_off(_world: World) -> None:
        named[0] = False

    async def body(vms: WorkVms) -> str:
        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            raise _held(1)

        vms.deps.guest_links = lambda: named[0]
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.sleeps.clear()
        world.on_sleep = switched_off
        await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id

    vm_id = world.run(body)
    assert calls == [vm_id]  # the first end only: none after the wait
    assert world.sleeps == [1.0]
