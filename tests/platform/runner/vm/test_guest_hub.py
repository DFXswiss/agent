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
from typing import Any

import pytest

from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vm import guest_hub
from agent_runner.vm.guest_hub import SessionLinks, code_of, states_of
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings

from .guests import NOW, ORG, SETTINGS, WG_A, Harness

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
            return {"links": self.links, "own_ask_max_s": self.own_ask}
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


def running(harness: Harness) -> Any:
    harness.add_golden()
    harness.settings = VmSettings(**{**SETTINGS.__dict__, "pool_size": 0})

    async def body(manager: VmManager) -> Any:
        return await manager.ensure_vm(ORG, WG_A)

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
    found = states_of({"links": [entry], "own_ask_max_s": 600})
    assert found.links["vm-0a1b2c3d"] == guest_hub.Entry("live", True)
    assert found.own_ask_max_s == 600
    assert states_of({"links": [], "own_ask_max_s": True}).own_ask_max_s is None
    assert states_of({"links": []}).own_ask_max_s is None
    for bad in (
        {"links": "none"},
        {"links": [entry, entry]},
        {"links": [{**entry, "vm_id": "wvm-0a1b2c3d"}]},
        {"links": [{**entry, "enrolled": False}]},
        {"links": [{**entry, "extra": 1}]},
        {"links": [entry] * 129},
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
