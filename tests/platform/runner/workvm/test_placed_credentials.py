"""Vault items and SSH keys only for a VM whose device may read them (rule E-62, ADR-101 section S1c,
`WorkVms.credentials_allowed`): the runner that would open the item checks the target of a placed VM against its own
verified logs, whatever the hub placed. A platform device, a device those logs do not know and a runner without a
placed side are refused before the hub is asked and before anything is opened; an own device of the organization gets
the item. A VM of this device is as before (`test_vault_jobs.py`, `test_ssh_jobs.py`); SSH keys of a VM on an own
device: `test_placed_lost_calls.py`."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.vaultuse import ssh
from agent_runner.workvm.manager import PLATFORM_DEVICE, RELEASE_IT, CallFailed, WorkVms

from .kit import World, session
from .test_placed_source import HubSide, party_knowing, recorded, wire
from .test_ssh_jobs import Relays
from .test_vault_jobs import ENV, ITEM, RUN, SECRET, VAULT, placed, run_ctx, runs, steps, world

__all__ = ["placed", "steps", "world"]

EXEC: dict[str, Any] = {"cpus": 4, "command": "./deploy.sh", "sync": "none"}
NOT_OWN = pytest.mark.parametrize("own", [False, None], ids=["platform-device", "unknown-device"])


async def refused(vms: WorkVms, **arguments: Any) -> tuple[str, str]:
    with pytest.raises(CallFailed) as failed:
        await vms.call(ENV, session(), "workvm_exec", EXEC | arguments)
    return failed.value.error, failed.value.message


@NOT_OWN
def test_no_item_is_opened_for_a_vm_on_a_device_that_is_not_proven_an_own_one(
    world: World, placed: list[Any], own: bool | None
) -> None:
    async def body(vms: WorkVms) -> tuple[str, str]:
        wire(world, vms, HubSide(), party_knowing(own))
        await recorded(vms)
        return await refused(vms, vault=VAULT)

    assert world.run(body) == ("forbidden", PLATFORM_DEVICE + RELEASE_IT)
    assert (placed, world.started, world.shell_calls) == ([], [], [])
    assert f"vault_refused session_id={session().id} error=rights_denied" in "\n".join(world.logs)


@NOT_OWN
def test_no_ssh_key_is_opened_for_a_vm_on_a_device_that_is_not_proven_an_own_one(
    world: World, monkeypatch: pytest.MonkeyPatch, own: bool | None
) -> None:
    """The device that runs the VM could ask for signatures while the relay is open."""
    opened: list[Any] = []

    async def open_keys(*asked: Any) -> list[ssh.Key]:
        opened.append(asked)
        return []

    monkeypatch.setattr(ssh, "open_keys", open_keys)
    relays = Relays()

    async def body(vms: WorkVms) -> tuple[str, str]:
        wire(world, vms, HubSide(), party_knowing(own))
        relays.wire(vms)
        await recorded(vms)
        return await refused(vms, ssh_keys=[ITEM])

    assert world.run(body) == ("forbidden", PLATFORM_DEVICE + RELEASE_IT)
    assert (opened, relays.started, world.started, world.shell_calls) == ([], [], [], [])
    assert f"ssh_refused session_id={session().id} error=platform_device" in "\n".join(world.logs)


def test_a_runner_that_cannot_take_part_opens_no_item_for_a_placed_vm(world: World, placed: list[Any]) -> None:
    """No placed side, or one without this device's identity and logs: nothing proves the target."""

    async def body(vms: WorkVms) -> list[bool]:
        wire(world, vms, HubSide())  # no party
        vm = await recorded(vms)
        found = [vms.credentials_allowed(vm)]
        vms.deps.placed = None
        return [*found, vms.credentials_allowed(vm)]

    assert world.run(body) == [False, False]
    assert placed == []


def test_a_vm_on_an_own_device_of_the_organization_gets_the_items(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own=True))
        await recorded(vms)
        return await vms.call(ENV, session(), "workvm_exec", EXEC | {"vault": VAULT})

    assert world.run(body)["output"] == "deployed\n"
    assert len(placed) == 1
    assert [entry["value"] for entry in world.started[0]["vault"]] == [SECRET, SECRET]


def test_a_command_without_a_credential_runs_on_every_device(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own=False))
        await recorded(vms)
        return await vms.call(ENV, session(), "workvm_exec", dict(EXEC))

    assert world.run(body)["output"] == "deployed\n"
    assert placed == []


@pytest.mark.parametrize("own", [True, False, None], ids=["own-device", "platform-device", "unknown-device"])
def test_a_test_run_opens_its_items_only_for_a_vm_on_an_own_device(
    world: World, placed: list[Any], steps: list[str], own: bool | None
) -> None:
    """The VM of a run the hub placed as a work VM: the run ends unstarted with the reason as its tail."""
    world.scripts["npm test"] = (b"1 passed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own))
        return await runs(vms).execute(run_ctx(dict(RUN)))

    result = world.run(body)
    if own:
        assert (result["state"], steps) == ("passed", ["precheck", "obtain", "place"])
        assert [entry["value"] for entry in world.started[0]["vault"]] == [SECRET]
        return
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vault_refused", PLATFORM_DEVICE)
    assert (steps, placed, world.started) == (["precheck", "obtain"], [], [])
