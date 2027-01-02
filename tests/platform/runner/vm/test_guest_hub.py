"""The session VMs' own links to the hub on the device (ML-06 second part, `agent_runner.vm.guest_hub`): the health pass
asks a VM whose link the hub reads `live` no more until the hub's bound, hands a code to a guest without a link, and a
read of the hub that fails or has another form spares no VM; the deletion of a VM ends its links beside it.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database; the hub is a
fake of its request function.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.guestlink.errors import GuestError
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import SyncRuntime
from agent_runner.vm import guest_hub, tasks
from agent_runner.vm.guest_hub import SessionLinks, code_of, states_of
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings

from .guests import NOW, SETTINGS, WG_A, Harness, hub_start

LINK = "0193000a-0000-7000-8000-0000000000a1"
CODE = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"


class Hub:
    """The device's requests to the hub: answers by route, every request recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Mapping[str, Any] | None]] = []
        self.links: list[dict[str, Any]] = []
        self.own_ask: Any = 600
        self.fail: BaseException | None = None
        self.grant: Mapping[str, Any] | BaseException = {
            "link": LINK,
            "code": CODE,
            "expires_at": "2099-01-01T00:00:00.000Z",  # the real guest reads its own clock: never ended
            "hub": "http://127.0.0.1:9",
        }

    async def __call__(self, method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        self.calls.append((method, target, body))
        if self.fail is not None:
            raise self.fail
        if method == "GET":
            return {"links": self.links, "report_s": 30, "own_ask_max_s": self.own_ask}
        if target == guest_hub.END_ROUTE:
            return {}
        if isinstance(self.grant, BaseException):
            raise self.grant
        return self.grant

    def entry(self, vm_id: str, state: str = "live", *, enrolled: bool = True) -> None:
        self.links = [{"vm_id": vm_id, "link": LINK, "state": state, "enrolled": enrolled}]

    def posts(self) -> list[Mapping[str, Any] | None]:
        return [body for method, target, body in self.calls if method == "POST" and target == guest_hub.ROUTE]


def links_of(manager: VmManager, hub: Hub, logs: list[tuple[str, dict[str, str | int]]], *, holds: bool) -> None:
    """The manager's session links over `hub`, `guest_links` named, every guest with or without the change."""

    async def holds_change(_vm_id: str) -> bool:
        return holds

    manager.env.guest_links = SessionLinks(
        request=hub,
        desired=lambda: {"guest_links": True},
        holds_change=holds_change,
        now=manager.env.now,
        log=lambda name, fields: logs.append((name, fields)),
    )


async def settled(links: SessionLinks | None) -> None:
    """The work of the codes has asked and handed what was queued (`SessionLinks.want`)."""
    assert links is not None
    while links.worker is not None and not links.worker.done():
        await asyncio.wait({links.worker})


def running(harness: Harness) -> Any:
    harness.add_golden()
    harness.settings = VmSettings(**{**SETTINGS.__dict__, "pool_size": 0})

    async def body(manager: VmManager) -> Any:
        return await hub_start(manager, WG_A)

    return harness.run(body)


def test_a_live_link_spares_the_probe_until_the_hubs_bound(harness: Harness) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=False)
        hub.entry(row.id)
        await manager.health_pass()  # no own answer yet: probed
        farm = harness.fake.farm
        assert farm is not None
        farm.halt(row.lima_name)
        for _ in range(3):
            await manager.health_pass()  # the hub's `live` stands for its answer
        spared = dict(manager._failures)
        hub.entry(row.id, "silent")
        await manager.health_pass()  # no `live` link: probed, and it does not answer
        return spared, dict(manager._failures)

    spared, after = harness.run(body)
    assert spared == {}
    assert after == {row.id: 1}
    assert [target for method, target, _ in hub.calls if method == "GET"] == [guest_hub.STATES_TARGET] * 5
    assert hub.posts() == []  # the guest has no `GUEST-HUB-LINK`, and the VM holds an enrolled link anyway


def test_the_hubs_bound_ends_the_spare(harness: Harness) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=False)
        hub.entry(row.id)
        await manager.health_pass()
        farm = harness.fake.farm
        assert farm is not None
        farm.halt(row.lima_name)
        links = manager.env.guest_links
        assert links is not None
        links.answered[row.id] = NOW - timedelta(seconds=600)  # the own answer is as old as the hub's bound
        await manager.health_pass()
        return dict(manager._failures)

    assert harness.run(body) == {row.id: 1}


@pytest.mark.parametrize(
    "fail",
    [HubTransportError("hub_unreachable"), HubRefusal(500, "internal"), HubRefusal(404, "not_found")],
)
def test_a_read_that_fails_spares_no_vm(harness: Harness, fail: BaseException) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        hub.entry(row.id)
        await manager.health_pass()
        farm = harness.fake.farm
        assert farm is not None
        farm.halt(row.lima_name)
        hub.fail = fail
        await manager.health_pass()
        return dict(manager._failures)

    assert harness.run(body) == {row.id: 1}
    assert any(name == "vm.guest_states_unread" for name, _ in logs)
    assert hub.posts() == []


def test_a_guest_without_a_link_is_handed_a_code_once_per_lifetime(harness: Harness) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        for _ in range(3):
            await manager.health_pass()
            await settled(manager.env.guest_links)
        return dict(manager._failures)

    assert harness.run(body) == {}
    assert hub.posts() == [{"vm_kind": "session", "vm_id": row.id}]
    assert ("vm.guest_link", {"vm_id": row.id}) in logs


def test_a_named_delay_holds_every_new_code(harness: Harness) -> None:
    running(harness)
    hub = Hub()
    hub.grant = HubRefusal(429, "rate_limited", retry_after=30)
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        for _ in range(3):
            await manager.health_pass()
            await settled(manager.env.guest_links)
        return manager.env.guest_links

    links = harness.run(body)
    assert len(hub.posts()) == 1
    assert links.link_after == NOW + timedelta(seconds=30)


def test_without_the_switch_no_route_is_called(harness: Harness) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        links = manager.env.guest_links
        assert links is not None
        links.desired = lambda: {"guest_links": "yes"}  # no boolean: as off
        await manager.health_pass()
        links.end(row.id)
        return dict(manager._failures)

    assert harness.run(body) == {}
    assert hub.calls == []


# -- the forms of the hub's answers --------------------------------------------------------------------------------


def test_the_states_take_the_contracts_form_only() -> None:
    entry = {"vm_id": "vm-0a1b2c3d", "link": LINK, "state": "live", "enrolled": True}
    found = states_of({"links": [entry], "report_s": 30, "own_ask_max_s": 600})
    assert found.links["vm-0a1b2c3d"] == guest_hub.Entry("live", True)
    assert found.own_ask_max_s == 600
    assert found.own_ask_fault is None
    whole = {"links": [], "report_s": 30}
    assert states_of({**whole, "own_ask_max_s": True}) == guest_hub.States({}, None, "unreadable")
    assert states_of({**whole, "own_ask_max_s": 3601}) == guest_hub.States({}, None, "unreadable")
    assert states_of(whole) == guest_hub.States({}, None, "missing")
    for bad in (
        {**whole, "links": "none"},
        {**whole, "links": [entry, entry]},
        {**whole, "links": [{**entry, "vm_id": "wvm-0a1b2c3d"}]},
        {**whole, "links": [{**entry, "enrolled": False}]},
        {**whole, "links": [{**entry, "extra": 1}]},
        {**whole, "links": [entry] * 129},
        # the answer itself outside the contract (Review 2 of #2885 at fff51d75): no field it does not name, `report_s`
        # present and its constant
        {"links": [entry], "own_ask_max_s": 600},
        {**whole, "own_ask_max_s": 600, "report_s": 31},
        {**whole, "own_ask_max_s": 600, "report_s": True},
        {**whole, "own_ask_max_s": 600, "spare": True},
    ):
        with pytest.raises(HubTransportError):
            states_of(bad)


def test_a_code_takes_the_contracts_form_only() -> None:
    grant = {"link": LINK, "code": CODE, "expires_at": "2026-11-21T12:10:00.000Z", "hub": "https://hub.example.com"}
    found = code_of(grant)
    assert (found.code, found.hub, found.expires_text) == (CODE, "https://hub.example.com", grant["expires_at"])
    assert found.expires_at == datetime.fromisoformat("2026-11-21T12:10:00+00:00")
    for bad in (
        {**grant, "hub": "https://hub.example.com/path"},
        {**grant, "code": "short"},
        {**grant, "expires_at": "2026-02-31T12:10:00.000Z"},
        {key: value for key, value in grant.items() if key != "link"},
    ):
        with pytest.raises(HubTransportError):
            code_of(bad)


def test_the_deletion_of_a_session_vm_ends_its_links_beside_it(harness: Harness) -> None:
    row = running(harness)
    hub = Hub()
    logs: list[tuple[str, dict[str, str | int]]] = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=False)
        links = manager.env.guest_links
        assert links is not None
        links.heard(row.id)
        deleted = await manager.env.delete(row)
        await asyncio.gather(*links.ends)
        return deleted, dict(links.answered)

    deleted, answered = harness.run(body)
    assert deleted is not None
    assert deleted.state == "deleted"
    assert answered == {}  # a deleted VM's own answer spares nothing any more
    ends = [(method, body) for method, target, body in hub.calls if target == guest_hub.END_ROUTE]
    assert ends == [("POST", {"vm_id": row.id})]
    assert logs == []


def test_the_end_is_sent_again_only_after_a_named_delay() -> None:
    calls: list[str] = []
    slept: list[float] = []
    answers: list[BaseException | None] = [HubRefusal(429, "rate_limited", retry_after=2), None]

    async def request(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        calls.append(target)
        answer = answers.pop(0)
        if answer is not None:
            raise answer
        return {}

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    async def holds_change(_vm_id: str) -> bool:
        return True

    async def main() -> None:
        links = SessionLinks(
            request=request,
            desired=lambda: {"guest_links": True},
            holds_change=holds_change,
            now=lambda: NOW,
            log=lambda _name, _fields: None,
            sleep=sleep,
        )
        links.end("vm-0a1b2c3d")
        await asyncio.gather(*links.ends)

    asyncio.run(main())
    assert calls == [guest_hub.END_ROUTE, guest_hub.END_ROUTE]
    assert slept == [2.0]


# -- the paths of one VM without the health pass ---------------------------------------------------------------------

VM_A = "vm-0a1b2c3d"
VM_B = "vm-0a1b2c3e"
Logs = list[tuple[str, dict[str, str | int]]]


class Guest:
    """The guest's `POST /v1/hub-link`: every code it was handed, and the failure it answers with."""

    def __init__(self, fail: BaseException | None = None) -> None:
        self.handed: list[str] = []
        self.fail = fail

    async def hub_link(self, code: str, hub: str, expires_text: str, *, timeout: float) -> None:
        self.handed.append(code)
        if self.fail is not None:
            raise self.fail


def unit_links(hub: Hub, logs: Logs, *, holds: bool | BaseException = True) -> SessionLinks:
    """Session links over `hub` at the fixed time `NOW`, `guest_links` named."""

    async def holds_change(_vm_id: str) -> bool:
        if isinstance(holds, BaseException):
            raise holds
        return holds

    return SessionLinks(
        request=hub,
        desired=lambda: {"guest_links": True},
        holds_change=holds_change,
        now=lambda: NOW,
        log=lambda name, fields: logs.append((name, fields)),
    )


def test_a_bound_the_device_cannot_apply_is_logged_once_per_change() -> None:
    hub = Hub()
    logs: Logs = []

    async def main() -> list[int | None]:
        links = unit_links(hub, logs)
        found = []
        for own in (None, None, 600, 600, "600"):
            hub.own_ask = own
            states = await links.read({VM_A})
            found.append(None if states is None else states.own_ask_max_s)
        return found

    found = asyncio.run(main())
    assert found == [None, None, 600, 600, None]
    assert logs == [
        ("vm.guest_own_ask", {"state": "unreadable", "cause": "decision_missing"}),
        ("vm.guest_own_ask", {"state": "named"}),
        ("vm.guest_own_ask", {"state": "unreadable", "cause": "decision_missing"}),
    ]


def test_a_read_without_the_field_names_it_missing() -> None:
    logs: Logs = []

    async def request(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        return {"links": [], "report_s": 30}

    async def main() -> tuple[bool, bool]:
        links = unit_links(Hub(), logs)
        links.request = request
        states = await links.read({VM_A})
        links.heard(VM_A)
        return links.spares(VM_A, states), links.wants_code(VM_A, states)

    # the documented fallback of an answer without the hub's bound: no VM is spared, and none is handed a code
    assert asyncio.run(main()) == (False, False)
    assert logs == [("vm.guest_own_ask", {"state": "missing", "cause": "decision_missing"})]


@pytest.mark.parametrize(
    "answer",
    [
        {"links": [{"vm_id": VM_A, "link": LINK, "state": "live", "enrolled": True}], "own_ask_max_s": 600},
        {"links": [], "report_s": 30, "own_ask_max_s": 600, "spare": [VM_A]},
        {"links": [], "report_s": "30", "own_ask_max_s": 600},
    ],
)
def test_an_answer_outside_the_contract_spares_no_vm_and_hands_no_code(answer: dict[str, Any]) -> None:
    logs: Logs = []

    async def request(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        return answer

    async def main() -> tuple[bool, bool]:
        links = unit_links(Hub(), logs)
        links.request = request
        links.heard(VM_A)
        states = await links.read({VM_A})
        return links.spares(VM_A, states), links.wants_code(VM_A, states)

    assert asyncio.run(main()) == (False, False)
    assert logs == [("vm.guest_states_unread", {"cause": "reason=guest_links_invalid"})]


def test_a_read_forgets_the_vms_that_stopped() -> None:
    logs: Logs = []

    async def main() -> SessionLinks:
        links = unit_links(Hub(), logs)
        links.answered = {VM_A: NOW, VM_B: NOW}
        links.code_until = {VM_A: NOW, VM_B: NOW}
        links.without_change = {VM_A, VM_B}
        await links.read({VM_B})
        return links

    links = asyncio.run(main())
    assert links.answered == {VM_B: NOW}
    assert links.code_until == {VM_B: NOW}
    assert links.without_change == {VM_B}


def test_an_unreadable_golden_record_hands_no_code() -> None:
    hub, guest = Hub(), Guest()
    logs: Logs = []

    async def main() -> None:
        await unit_links(hub, logs, holds=OSError("gone")).link(VM_A, cast(Any, guest))

    asyncio.run(main())
    assert logs == [("vm.guest_link_unread", {"vm_id": VM_A, "cause": "error=OSError"})]
    assert hub.calls == []
    assert guest.handed == []


def test_a_guest_without_the_change_is_asked_no_code_while_it_runs() -> None:
    hub, guest = Hub(), Guest()
    logs: Logs = []

    async def main() -> tuple[bool, bool]:
        links = unit_links(hub, logs, holds=False)
        states = await links.read({VM_A})
        before = links.wants_code(VM_A, states)
        await links.link(VM_A, cast(Any, guest))
        return before, links.wants_code(VM_A, states)

    assert asyncio.run(main()) == (True, False)
    assert hub.posts() == []
    assert guest.handed == []


def test_a_held_device_asks_no_code_in_the_link_either() -> None:
    hub, guest = Hub(), Guest()
    logs: Logs = []

    async def main() -> None:
        links = unit_links(hub, logs)
        links.link_after = NOW + timedelta(seconds=1)
        await links.link(VM_A, cast(Any, guest))

    asyncio.run(main())
    assert hub.posts() == []
    assert guest.handed == []


def test_a_failed_hand_over_is_logged_and_binds_the_code() -> None:
    hub = Hub()
    logs: Logs = []
    guest = Guest(GuestError("guest_unreachable", "hub_link"))

    async def main() -> SessionLinks:
        links = unit_links(hub, logs)
        await links.link(VM_A, cast(Any, guest))
        return links

    links = asyncio.run(main())
    assert guest.handed == [CODE]
    assert logs == [("vm.guest_link_unhanded", {"vm_id": VM_A, "cause": "code=guest_unreachable"})]
    assert links.code_until == {VM_A: datetime.fromisoformat("2099-01-01T00:00:00+00:00")}


def refused(refusal: BaseException) -> tuple[SessionLinks, Logs, bool]:
    """The links after one refused code of `VM_A`, the hub's bound (600) read before it, and whether the round of
    codes went on after it."""
    hub = Hub()
    logs: Logs = []
    hub.grant = refusal

    async def main() -> tuple[SessionLinks, bool]:
        links = unit_links(hub, logs)
        await links.read({VM_A, VM_B})
        going = await links.link(VM_A, cast(Any, Guest()))
        return links, going

    links, going = asyncio.run(main())
    return links, logs, going


STATES = guest_hub.States({}, 600)


def test_a_404_holds_the_codes_of_that_vm_alone_for_the_delay_the_hub_names() -> None:
    links, logs, going = refused(HubRefusal(404, "not_found", retry_after=30))
    assert links.code_until == {VM_A: NOW + timedelta(seconds=30)}
    assert links.link_after is None
    assert (links.wants_code(VM_A, STATES), links.wants_code(VM_B, STATES)) == (False, True)
    assert logs[-1] == ("vm.guest_link_unread", {"vm_id": VM_A, "cause": "status=404 code=not_found", "held_s": 30})
    assert going is False  # the round stops at the first refusal


def test_another_refusal_with_a_delay_holds_every_new_code_of_the_device() -> None:
    links, logs, _ = refused(HubRefusal(429, "rate_limited", retry_after=600))
    assert links.link_after == NOW + timedelta(seconds=600)
    assert links.code_until == {}
    assert links.wants_code(VM_B, STATES) is False
    assert logs[-1][1]["held_s"] == 600


@pytest.mark.parametrize(
    "refusal",
    [HubRefusal(400, "request_invalid"), HubRefusal(404, "not_found"), HubRefusal(409, "conflict")],
)
def test_a_refusal_without_a_delay_is_no_decision_and_the_vm_is_asked_itself(refusal: HubRefusal) -> None:
    """A hub of the previous release (`400`), a route that is off (`404`) or any refusal that names no delay holds
    nothing of the device's own: `decision_missing`, and the VM gets no further code while it runs (E-76)."""
    links, logs, going = refused(refusal)
    assert links.no_code == {VM_A}
    assert (links.link_after, links.code_until) == (None, {})
    assert (links.wants_code(VM_A, STATES), links.wants_code(VM_B, STATES)) == (False, True)
    cause = f"status={refusal.status} code={refusal.code}"
    assert logs[-1] == ("vm.guest_link_unread", {"vm_id": VM_A, "refusal": cause, "cause": "decision_missing"})
    assert going is False


def test_a_vm_without_a_decision_is_forgotten_once_it_stops() -> None:
    hub = Hub()
    logs: Logs = []

    async def main() -> set[str]:
        links = unit_links(hub, logs)
        links.no_code = {VM_A, VM_B}
        await links.read({VM_B})
        return links.no_code

    assert asyncio.run(main()) == {VM_B}


def test_a_hub_call_that_fails_hands_no_code() -> None:
    links, logs, going = refused(RuntimeError("broken"))
    assert links.code_until == {}
    assert logs[-1] == ("vm.guest_link_unread", {"vm_id": VM_A, "cause": "error=RuntimeError"})
    assert going is False


def test_an_end_the_hub_does_not_know_is_not_sent_again() -> None:
    hub = Hub()
    logs: Logs = []
    hub.fail = HubRefusal(404, "not_found", retry_after=5)

    async def main() -> None:
        links = unit_links(hub, logs)
        links.end(VM_A)
        await asyncio.gather(*links.ends)

    asyncio.run(main())
    assert len(hub.calls) == 1
    assert logs == [("vm.guest_end_unsent", {"vm_id": VM_A, "cause": "status=404 code=not_found"})]


def test_an_end_stops_once_the_switch_is_off() -> None:
    hub = Hub()
    logs: Logs = []
    hub.fail = HubRefusal(429, "rate_limited", retry_after=2)
    switch = {"guest_links": True}

    async def sleep(_seconds: float) -> None:
        switch["guest_links"] = False

    async def main() -> None:
        links = unit_links(hub, logs)
        links.desired = lambda: switch
        links.sleep = sleep
        links.end(VM_A)  # sent once, then the switch goes off during the hub's delay
        links.end(VM_B)  # the switch goes off before its task runs: nothing is sent
        await asyncio.gather(*links.ends)

    asyncio.run(main())
    assert hub.calls == [("POST", guest_hub.END_ROUTE, {"vm_id": VM_A})]
    assert logs == []


def test_a_pass_without_a_running_vm_cancels_the_read(harness: Harness) -> None:
    hub = Hub()
    logs: Logs = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        await manager.health_pass()
        return dict(manager._failures)

    assert harness.run(body) == {}
    assert hub.calls == []


# -- the device's request to the hub (`vm.tasks.hub_request`) -------------------------------------------------------


class Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def request(self, method: str, target: str, body: dict[str, Any] | None) -> Mapping[str, Any]:
        self.calls.append((method, target, body))
        return {"links": []}


def test_the_hub_request_of_a_device_that_is_not_enrolled_fails() -> None:
    with pytest.raises(HubTransportError) as raised:
        asyncio.run(tasks.hub_request(SimpleNamespace(identity=None), "GET", guest_hub.STATES_TARGET, None))
    assert raised.value.reason == "not_enrolled"


def test_the_hub_request_goes_through_the_devices_hub_client() -> None:
    client = Client()
    sync = SyncRuntime(
        client=cast(Any, client), pusher=cast(Any, None), ws=cast(Any, None), storage_key=b"", wall=lambda: 0.0
    )
    context = SimpleNamespace(identity=object(), sync_runtime=sync)
    got = asyncio.run(tasks.hub_request(context, "GET", guest_hub.STATES_TARGET, None))
    asyncio.run(tasks.hub_request(context, "POST", guest_hub.END_ROUTE, {"vm_id": VM_A}))
    assert got == {"links": []}
    assert client.calls == [("GET", guest_hub.STATES_TARGET, None), ("POST", guest_hub.END_ROUTE, {"vm_id": VM_A})]


# -- every deletion ends the links (Review 2 of #2885 at fff51d75, finding 1) --------------------------------------


@pytest.mark.parametrize("known", [False, True])
def test_the_reconciliation_ends_the_links_of_a_missing_instance(harness: Harness, known: bool) -> None:
    """An instance moved away outside the runner is found missing at the start: its row is deleted like every deletion
    and the hub ends its links, also when the device state is not known yet (then once it is)."""
    row = running(harness)
    hub = Hub()
    logs: Logs = []
    farm = harness.fake.farm
    assert farm is not None
    farm.halt(row.lima_name)
    del harness.fake.instances[row.lima_name]
    state: dict[str, Any] = {"desired": {"guest_links": True} if known else None}

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=False)
        links = manager.env.guest_links
        assert links is not None
        links.desired = lambda: state["desired"]
        counts = await manager.reconcile()
        waiting = set(links.ends_waiting)
        state["desired"] = {"guest_links": True}
        await manager.health_pass()  # no VM runs any more: the ends that waited for the device state go out
        await asyncio.gather(*links.ends)
        return counts, waiting, set(links.ends_waiting)

    counts, waiting, after = harness.run(body, reconcile=False)
    assert counts["missing"] == 1
    assert waiting == (set() if known else {row.id})
    assert after == set()
    assert [body for _, target, body in hub.calls if target == guest_hub.END_ROUTE] == [{"vm_id": row.id}]
    assert harness.sql("SELECT state FROM runner.vm WHERE id = %s", (row.id,)) == [{"state": "deleted"}]


def test_ends_that_wait_for_the_device_state_are_sent_or_dropped() -> None:
    hub = Hub()
    logs: Logs = []
    state: dict[str, Any] = {"desired": None}

    async def main() -> None:
        links = unit_links(hub, logs)
        links.desired = lambda: state["desired"]
        links.end(VM_A)
        links.flush_ends()  # still unknown: it waits
        assert links.ends_waiting == {VM_A}
        state["desired"] = {"guest_links": False}
        links.flush_ends()  # the routes are off: dropped, the hub's age bound ends the link
        state["desired"] = None
        links.end(VM_B)
        state["desired"] = {"guest_links": True}
        links.flush_ends()
        links.flush_ends()  # nothing waits any more
        await asyncio.gather(*links.ends)

    asyncio.run(main())
    assert hub.calls == [("POST", guest_hub.END_ROUTE, {"vm_id": VM_B})]


# -- the codes are work of their own (Review 2 of #2885 at fff51d75, finding 2) -------------------------------------


class Opened(Guest):
    """A guest's control client as `VmEnv.client` opens it for the work of the codes."""

    async def __aenter__(self) -> Opened:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


async def opener() -> Any:
    return Opened()


def blocking(hub: Hub, gate: asyncio.Event) -> Any:
    """The hub's request whose codes do not answer until `gate` is set; its read and its ends answer at once."""

    async def request(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        hub.calls.append((method, target, body))
        if method == "GET":
            return {"links": [], "report_s": 30, "own_ask_max_s": 600}
        if target == guest_hub.END_ROUTE:
            return {}
        await gate.wait()
        raise HubTransportError("hub_unreachable")

    return request


def test_the_health_pass_never_waits_for_the_hubs_codes(harness: Harness) -> None:
    """The hub's code does not answer: the pass ends long before the bound of that ask, and the VM's deletion cancels
    the ask."""
    row = running(harness)
    hub = Hub()
    logs: Logs = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        links = manager.env.guest_links
        assert links is not None
        links.request = blocking(hub, asyncio.Event())
        async with asyncio.timeout(guest_hub.LINK_S / 2):
            await manager.health_pass()
        async with asyncio.timeout(guest_hub.LINK_S):
            while not hub.posts():  # the work opens the VM's client, then asks the hub, which does not answer
                await asyncio.sleep(0.01)
        asked = links.current
        worker = links.worker
        links.end(row.id)
        await settled(links)
        await asyncio.gather(*links.ends)
        return asked, worker is not None and worker.cancelled(), dict(manager._failures)

    asked, cancelled, failures = harness.run(body)
    assert (asked, cancelled, failures) == (row.id, True, {})
    assert hub.posts() == [{"vm_kind": "session", "vm_id": row.id}]


def test_many_vms_whose_codes_do_not_answer_cost_the_pass_nothing() -> None:
    """128 VMs queued while the hub's codes do not answer: queuing never waits, each VM is queued once, at most
    `LINKS_MAX`, and one code is asked at a time."""
    hub = Hub()
    logs: Logs = []

    async def main() -> tuple[float, str | None, int]:
        links = unit_links(hub, logs)
        links.request = blocking(hub, asyncio.Event())
        loop = asyncio.get_running_loop()
        started = loop.time()
        for number in range(guest_hub.LINKS_MAX + 2):
            links.want(f"vm-{number:08x}", opener)
        links.want("vm-00000000", opener)  # queued already
        took = loop.time() - started
        for _ in range(3):
            await asyncio.sleep(0)  # the work starts its first ask
        found = (took, links.current, len(links.queue))
        links.want(str(links.current), opener)  # asked now: not queued again
        assert len(links.queue) == found[2]
        links.queue.clear()
        assert links.worker is not None
        links.worker.cancel()
        await settled(links)
        return found

    took, current, queued = asyncio.run(main())
    # queuing is synchronous and asks nothing itself (one post below); its time is printed, judged by no test (ADR-3753)
    print(f"queuing {guest_hub.LINKS_MAX + 3} wants: {took * 1000:.1f} ms")
    assert current == "vm-00000000"
    assert queued == guest_hub.LINKS_MAX - 1
    assert len(hub.posts()) == 1


def test_the_round_of_codes_stops_at_the_first_failure() -> None:
    hub = Hub()
    hub.grant = HubTransportError("hub_unreachable")
    logs: Logs = []

    async def main() -> dict[str, Any]:
        links = unit_links(hub, logs)
        links.want(VM_A, opener)
        links.want(VM_B, opener)
        await settled(links)
        return dict(links.queue)

    assert asyncio.run(main()) == {}
    assert hub.posts() == [{"vm_kind": "session", "vm_id": VM_A}]  # the next pass queues VM_B again


def test_a_queued_code_of_a_deleted_vm_is_dropped() -> None:
    hub = Hub()
    logs: Logs = []

    async def main() -> None:
        links = unit_links(hub, logs)
        links.request = blocking(hub, asyncio.Event())
        links.want(VM_A, opener)
        links.want(VM_B, opener)
        for _ in range(3):
            await asyncio.sleep(0)
        links.end(VM_B)  # queued: dropped
        links.end(VM_A)  # asked now: cancelled
        await settled(links)
        await asyncio.gather(*links.ends)

    asyncio.run(main())
    assert hub.posts() == [{"vm_kind": "session", "vm_id": VM_A}]


def test_a_client_that_cannot_be_opened_is_logged_and_the_round_goes_on() -> None:
    hub = Hub()
    logs: Logs = []

    async def broken() -> Any:
        raise GuestError("guest_unreachable", "health")

    async def main() -> None:
        links = unit_links(hub, logs)
        links.want(VM_A, broken)
        links.want(VM_B, opener)
        await settled(links)

    asyncio.run(main())
    assert logs[0] == ("vm.guest_link_unhanded", {"vm_id": VM_A, "cause": "error=GuestError"})
    assert hub.posts() == [{"vm_kind": "session", "vm_id": VM_B}]


# -- the hub's withdrawal ends the work of the codes (Review 2 of #2885 at c0c70e16, finding 1) ----------------------


@pytest.mark.parametrize("withdrawn", ["switch", "route"])
def test_a_withdrawal_drops_the_queued_codes_and_cancels_the_one_asked(withdrawn: str) -> None:
    """The next read finds `guest_links` withdrawn (or its route off): no queued code is asked any more, and the code
    asked now is cancelled."""
    hub = Hub()
    logs: Logs = []
    state: dict[str, Any] = {"guest_links": True}

    async def main() -> tuple[int, bool]:
        links = unit_links(hub, logs)
        links.desired = lambda: state
        asking = blocking(hub, asyncio.Event())
        links.request = asking
        links.want(VM_A, opener)
        links.want(VM_B, opener)
        for _ in range(3):
            await asyncio.sleep(0)  # VM_A is asked, VM_B waits
        worker = links.worker
        if withdrawn == "switch":
            state["guest_links"] = False
        else:

            async def off(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
                if method == "GET":
                    raise HubRefusal(404, "not_found")
                return cast(Mapping[str, Any], await asking(method, target, body))

            links.request = off
        assert await links.read({VM_A, VM_B}) is None
        await settled(links)
        return len(links.queue), worker is not None and worker.cancelled()

    assert asyncio.run(main()) == (0, True)
    assert hub.posts() == [{"vm_kind": "session", "vm_id": VM_A}]


@pytest.mark.parametrize("before", [True, False])
def test_no_code_is_asked_or_handed_once_the_hub_withdrew_the_links(before: bool) -> None:
    """The hub's current instruction is checked before the code is asked and again before it is handed."""
    hub = Hub()
    logs: Logs = []
    state: dict[str, Any] = {"guest_links": True}
    guest = Guest()

    async def request(method: str, target: str, body: Mapping[str, Any] | None) -> Mapping[str, Any]:
        answer = await hub(method, target, body)
        state["guest_links"] = False  # withdrawn while the code was asked
        return answer

    async def main() -> bool:
        links = unit_links(hub, logs)
        links.desired = lambda: state
        if before:
            state["guest_links"] = False
        else:
            links.request = request
        return await links.link(VM_A, cast(Any, guest))

    assert asyncio.run(main()) is False
    assert guest.handed == []
    assert hub.posts() == ([] if before else [{"vm_kind": "session", "vm_id": VM_A}])
    assert logs == ([] if before else [("vm.guest_link_unhanded", {"vm_id": VM_A, "cause": "withdrawn"})])


# -- a stopped VM's code is dropped at once, also in a pass without a running VM (Review 2 of #2885 at e06400ac) ----


def test_a_stopped_vms_queued_code_is_dropped_and_its_asked_code_cancelled_at_once() -> None:
    """`prune` drops the queued code of a VM that stopped and cancels the one asked for a VM that stopped, without
    waiting for a read of the hub; a VM that still runs keeps its place."""
    hub = Hub()
    logs: Logs = []

    async def main() -> tuple[list[str], bool, list[str], str | None]:
        links = unit_links(hub, logs)
        links.request = blocking(hub, asyncio.Event())
        links.want(VM_A, opener)
        links.want(VM_B, opener)
        for _ in range(3):
            await asyncio.sleep(0)  # VM_A is asked, VM_B waits
        worker = links.worker
        links.prune({VM_B})  # VM_A stopped: its ask is cancelled, VM_B keeps its place
        kept = list(links.queue)
        for _ in range(3):
            await asyncio.sleep(0)
        links.prune(set())  # VM_B stopped as well: queued or asked, it is dropped
        await settled(links)
        return kept, worker is not None and worker.cancelled(), list(links.queue), links.current

    assert asyncio.run(main()) == ([VM_B], True, [], None)
    assert hub.posts()[0] == {"vm_kind": "session", "vm_id": VM_A}


def test_a_pass_without_a_running_vm_drops_the_code_of_a_vm_that_stopped(harness: Harness) -> None:
    """The pass that finds no VM running ends at once and cancels its read; the code queued and the code asked for
    VMs that stopped are dropped all the same."""
    hub = Hub()
    logs: Logs = []

    async def body(manager: VmManager) -> Any:
        links_of(manager, hub, logs, holds=True)
        links = manager.env.guest_links
        assert links is not None
        links.request = blocking(hub, asyncio.Event())
        links.want(VM_A, opener)
        links.want(VM_B, opener)
        for _ in range(3):
            await asyncio.sleep(0)  # VM_A is asked, VM_B waits
        worker = links.worker
        await manager.health_pass()
        await settled(links)
        return list(links.queue), worker is not None and worker.cancelled(), links.current

    assert harness.run(body) == ([], True, None)
    assert hub.posts() == [{"vm_kind": "session", "vm_id": VM_A}]
