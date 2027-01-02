"""U-RUN-vm: the operator's root in the guest VMs follows the device, not the golden (ADR-465 section 6 and its
addendum; 05-runner.md sections 1.3, 3.1 and 3.2).

The runner hands every start of a guest VM the Lima parameter `AGENT_GUEST_OPERATOR_ROOT` (`on` or `off`, from
`GUEST_OPERATOR_ROOT`) - the first start of a clone and every restart - but only to an instance whose template declares
it: Lima 2.x refuses to start an instance with a parameter no provisioning script uses, so a VM of an older golden is
started as before and keeps the rule it was built with. The guest's `agent-guest-harden.service` writes the root rule
only for exactly `on` (`tests/platform/images`).

Lima is the fake of `guests.py` with real guest control processes; it refuses an undeclared parameter like Lima and
records the value each guest booted with. The store is a real PostgreSQL database.
"""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
from pathlib import Path
from typing import Any

import pytest

from agent_guest import profiler
from agent_runner.errors import RunnerError
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.lima import LimaError
from agent_runner.vm.pool import (
    CONFIG_MISSING,
    OPERATOR_ROOT_PARAM,
    UNREADABLE,
    operator_root_booted,
    operator_root_params,
)
from agent_runner.vm.records import GoldenRef
from tests.platform.guest import pyspy_fake

from .guests import GOLDEN, LIMA_YAML, LIMA_YAML_OPERATOR_ROOT, ORG, PREFIX, SETTINGS, WG_A, WG_B, Harness, hub_start

GOLDEN_REF = GoldenRef(version=GOLDEN, lima_name=f"{PREFIX}golden-{GOLDEN}")


def starts(harness: Harness, lima_name: str) -> list[list[str]]:
    return [argv for argv, _ in harness.fake.calls if argv[0] == "start" and argv[-1] == lima_name]


def operator_sets(argv: list[str]) -> list[str]:
    return [value for value in argv if value.startswith(f".param.{OPERATOR_ROOT_PARAM}=")]


@pytest.mark.parametrize(
    ("text", "on", "expected"),
    [
        (LIMA_YAML_OPERATOR_ROOT, True, {OPERATOR_ROOT_PARAM: "on"}),
        (LIMA_YAML_OPERATOR_ROOT, False, {OPERATOR_ROOT_PARAM: "off"}),
        # an earlier start's value in lima.yaml is replaced by the device's current one
        (LIMA_YAML_OPERATOR_ROOT.replace('ROOT: ""', 'ROOT: "on"'), False, {OPERATOR_ROOT_PARAM: "off"}),
        # a golden before the addendum: nothing, whatever the device says
        (LIMA_YAML, True, {}),
        (LIMA_YAML, False, {}),
        # the comment of images/golden.yaml and a provisioning script naming the parameter are no declaration
        ('#   limactl start --set \'.param.AGENT_GUEST_OPERATOR_ROOT="on|off"\'\nparam:\n  X: ""\n', True, {}),
        ('provision:\n- script: |\n    echo "$PARAM_AGENT_GUEST_OPERATOR_ROOT"\n', True, {}),
    ],
)
def test_operator_root_params_only_for_a_template_that_declares_it(
    tmp_path: Path, text: str, on: bool, expected: dict[str, str]
) -> None:
    (tmp_path / "lima.yaml").write_text(text, encoding="utf-8")
    assert operator_root_params(str(tmp_path), on) == expected


def test_operator_root_params_of_an_unreadable_configuration_fail_the_start(tmp_path: Path) -> None:
    """Fail closed: never a start without the parameter, which would boot the value of an earlier start; a missing
    file has a code of its own (the caller checks whether the instance still exists)."""
    with pytest.raises(RunnerError) as missing:
        operator_root_params(str(tmp_path), False)
    assert missing.value.code == CONFIG_MISSING
    (tmp_path / "lima.yaml").mkdir()  # exists, but cannot be read as a file
    with pytest.raises(RunnerError) as unreadable:
        operator_root_params(str(tmp_path), False)
    assert unreadable.value.code == "vm_config_unreadable"
    (tmp_path / "lima.yaml").rmdir()
    (tmp_path / "lima.yaml").write_bytes(b'param:\n  AGENT_GUEST_OPERATOR_ROOT: "\xff"\n')  # no UTF-8
    with pytest.raises(RunnerError) as garbled:
        operator_root_params(str(tmp_path), False)
    assert garbled.value.code == "vm_config_unreadable"
    assert operator_root_booted(str(tmp_path)) == UNREADABLE


@pytest.mark.parametrize("cached", [True, False])
def test_a_restart_of_a_vanished_instance_is_still_reported_as_gone(harness: Harness, cached: bool) -> None:
    """HOT-38 stays as it was: an instance deleted outside the runner is reported by the start itself
    (`LimaNotFound`), also when the runner still holds its old directory - never taken for an unreadable `lima.yaml`
    and set aside as broken."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    directory = harness.fake.directory(old.lima_name)
    harness.fake.instances.pop(old.lima_name)
    shutil.rmtree(directory)

    async def body(manager: VmManager) -> Any:
        manager._reconciled.set()
        if cached:
            manager.env.dirs[old.lima_name] = str(directory)  # as reconcile and the sampler leave it
        with pytest.raises(RunnerError) as gone:
            await hub_start(manager, WG_A, vm=old.id)
        return gone.value.code, gone.value.name

    assert harness.run(body, reconcile=False) == ("vm_start_failed", "instance_missing")
    assert {vm["id"]: vm["state"] for vm in harness.vms()}[old.id] == "deleted"
    assert harness.sql("SELECT vm_id FROM runner.vm_broken") == []  # gone, not set aside (HOT-34)
    assert not any(fields.get("code") == "vm_config_unreadable" for _, fields in harness.logs)


@pytest.mark.parametrize("cached", [True, False])
def test_an_existing_configuration_that_cannot_be_read_fails_the_start(harness: Harness, cached: bool) -> None:
    """A `lima.yaml` that is there but cannot be read is no vanished instance: `vm_config_unreadable`, no second
    lookup, and the start never goes ahead without the parameter."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.add_golden()
    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    path = harness.fake.directory(row.lima_name) / "lima.yaml"
    path.unlink()
    path.mkdir()  # exists, but cannot be read as a file

    async def body(manager: VmManager) -> Any:
        if not cached:
            manager.env.dirs.clear()
        else:
            await manager.env.instance_dir(row.lima_name)
        lookups = sum(1 for argv, _ in harness.fake.calls if argv[0] == "list")
        with pytest.raises(RunnerError) as refused:
            await manager.env.guest_params(row.lima_name)
        return refused.value.code, sum(1 for argv, _ in harness.fake.calls if argv[0] == "list") - lookups

    code, lookups = harness.run(body, reconcile=False)
    assert code == "vm_config_unreadable"
    assert lookups == (0 if cached else 1)


def test_a_restart_retries_a_failed_lookup_like_a_failed_start(harness: Harness) -> None:
    """One failed `limactl list` while the parameters are looked up is a failed attempt: the VM is stopped and started
    again with the parameter, never set aside for it (HOT-34 keeps the retry)."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=False, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    booted = len(starts(harness, old.lima_name))

    async def body(manager: VmManager) -> None:
        manager.env.dirs.clear()
        harness.fake.fail["list"] = (1, "", "FATA[0000] boom\n")  # the next lookup only
        await manager._start_assigned(old)

    harness.run(body, reconcile=False)
    failed = [fields for name, fields in harness.logs if name == "vm.start_failed" and fields["vm_id"] == old.id]
    assert [fields["attempt"] for fields in failed] == [1]
    [restart] = starts(harness, old.lima_name)[booted:]
    assert operator_sets(restart) == [f'.param.{OPERATOR_ROOT_PARAM}="off"']
    assert harness.fake.operator_root[old.lima_name] == "off"


def test_a_failed_lookup_never_starts_without_the_parameter(harness: Harness) -> None:
    """Fail closed: when `limactl list` fails, the start does not go ahead without the parameter (the guest would boot
    with the value of an earlier start), and a warm VM counts as stale."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.add_golden()
    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    failed = (1, "", "FATA[0000] boom\n")  # the fake answers the next `limactl list` with it, once

    async def body(manager: VmManager) -> Any:
        manager.env.dirs.clear()
        harness.fake.fail["list"] = failed
        with pytest.raises(LimaError):
            await manager.env.guest_params(row.lima_name)
        harness.fake.fail["list"] = failed
        return await manager.env.operator_root_stale(row.lima_name)

    assert harness.run(body, reconcile=False) is True


def test_a_restart_with_an_unreadable_configuration_does_not_start(harness: Harness) -> None:
    """A stopped VM that booted with `on`, on a device switched off, whose `lima.yaml` cannot be read: no `limactl
    start` without the parameter; the restart fails, and the hub's next VM boots with the device's value."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    booted = len(starts(harness, old.lima_name))
    path = harness.fake.directory(old.lima_name) / "lima.yaml"
    path.rename(path.with_name("lima.yaml.away"))
    harness.settings = dataclasses.replace(harness.settings, operator_root=False)

    async def refused(manager: VmManager) -> Any:
        with pytest.raises(RunnerError) as failed:
            await hub_start(manager, WG_A, vm=old.id)
        return failed.value.code

    assert harness.run(refused) == "vm_start_failed"
    row = harness.run(lambda manager: hub_start(manager, WG_A, new=True))
    assert len(starts(harness, old.lima_name)) == booted  # never started without the parameter
    assert ("vm.restart_failed", {"vm_id": old.id, "code": "vm_config_unreadable"}) in harness.logs
    assert harness.fake.operator_root[row.lima_name] == "off"


def test_guest_params_of_an_unknown_instance_is_nothing(harness: Harness) -> None:
    """The start of a missing instance reports it itself (`LimaNotFound`, HOT-38); the lookup adds no other error."""
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True)

    async def body(manager: VmManager) -> Any:
        return await manager.env.guest_params(f"{PREFIX}arp-00000000")

    assert harness.run(body) == {}


@pytest.mark.parametrize(("on", "value"), [(True, "on"), (False, "off")])
def test_a_clone_of_a_new_golden_boots_with_the_devices_setting(harness: Harness, on: bool, value: str) -> None:
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=on)
    harness.add_golden()

    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    [start] = starts(harness, row.lima_name)
    assert operator_sets(start) == [f'.param.{OPERATOR_ROOT_PARAM}="{value}"']
    assert harness.fake.operator_root[row.lima_name] == value
    # unlike the control token, the value is no secret and stays in lima.yaml: every later boot applies it again
    lima_yaml = (harness.fake.directory(row.lima_name) / "lima.yaml").read_text(encoding="utf-8")
    assert f'  {OPERATOR_ROOT_PARAM}: "{value}"' in lima_yaml
    assert '  AGENT_GUEST_CONTROL_TOKEN: ""' in lima_yaml


def test_a_clone_of_an_older_golden_gets_no_parameter_and_still_starts(harness: Harness) -> None:
    """Migration: until the device has built a golden of the addendum, its clones start exactly as before (the guest
    keeps the rule of its golden); passing the parameter would make Lima refuse the start."""
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True)
    harness.add_golden()

    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    assert row.state == "pool"
    [start] = starts(harness, row.lima_name)
    assert operator_sets(start) == []
    assert harness.fake.operator_root[row.lima_name] == ""


def test_a_restart_applies_the_devices_current_setting(harness: Harness) -> None:
    """A device that switches the operator's root off (or on) changes every VM of a new golden at its next boot."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    assert harness.fake.operator_root[old.lima_name] == "on"
    for on, value in ((False, "off"), (True, "on")):
        harness.settings = dataclasses.replace(harness.settings, operator_root=on)

        async def restart(manager: VmManager) -> Any:
            row = await hub_start(manager, WG_A, vm=old.id)
            await manager.stop_vm(row.id)
            return row

        assert harness.run(restart).id == old.id
        assert operator_sets(starts(harness, old.lima_name)[-1]) == [f'.param.{OPERATOR_ROOT_PARAM}="{value}"']
        assert harness.fake.operator_root[old.lima_name] == value


@pytest.mark.parametrize(
    ("value", "booted"),
    [
        ('"on"', "on"),
        ("off", "off"),
        ("'on'", "on"),
        ('""', ""),
        ("", ""),
        ('"off"  # a comment the template carried', "off"),
        # declared, but no value to read: never taken for the device's value (fail closed)
        ('"on', UNREADABLE),
        ("on off", UNREADABLE),
    ],
)
def test_operator_root_booted_reads_what_lima_wrote(tmp_path: Path, value: str, booted: str) -> None:
    (tmp_path / "lima.yaml").write_text(f"param:\n  {OPERATOR_ROOT_PARAM}: {value}\n", encoding="utf-8")
    assert operator_root_booted(str(tmp_path)) == booted


@pytest.mark.parametrize("on", [True, False])
def test_an_unreadable_value_is_stale_on_every_device(harness: Harness, on: bool) -> None:
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=on)
    harness.add_golden()
    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    path = harness.fake.directory(row.lima_name) / "lima.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace(f'{OPERATOR_ROOT_PARAM}: "', f'{OPERATOR_ROOT_PARAM}: "x" "'), encoding="utf-8")

    async def stale(manager: VmManager) -> Any:
        return await manager.env.operator_root_stale(row.lima_name)

    assert harness.run(stale) is True


def test_operator_root_booted_of_an_older_or_unreadable_instance(tmp_path: Path) -> None:
    # unreadable: never taken for the device's value (fail closed)
    assert operator_root_booted(str(tmp_path)) == UNREADABLE
    # a golden without the parameter: nothing to compare
    (tmp_path / "lima.yaml").write_text(LIMA_YAML, encoding="utf-8")
    assert operator_root_booted(str(tmp_path)) is None


def test_a_pool_vm_of_the_other_setting_is_replaced(harness: Harness) -> None:
    """A device switched off never hands out a warm VM that booted with the operator's root (and one switched on gets
    a warm VM with it): the pool drops it like a VM of another size (HOT-32) and refills."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True)
    harness.add_golden()
    first = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    # unchanged setting: the warm VM stays
    assert harness.run(lambda manager: manager.pool.purge(GOLDEN_REF)) == 0
    harness.settings = dataclasses.replace(SETTINGS, operator_root=False)

    async def switch(manager: VmManager) -> Any:
        removed = await manager.pool.purge(GOLDEN_REF)
        return removed, await manager.pool.fill_one(GOLDEN_REF)

    removed, second = harness.run(switch)
    assert removed == 1
    assert ("vm.pool_operator_root", {"vm_id": first.id, "lima_name": first.lima_name}) in harness.logs
    assert {row["id"]: row["state"] for row in harness.vms()}[first.id] == "deleted"
    assert harness.fake.operator_root[second.lima_name] == "off"
    assert harness.run(lambda manager: manager.pool.purge(GOLDEN_REF)) == 0


def test_a_pool_vm_of_the_other_setting_is_never_handed_out(harness: Harness) -> None:
    """Between a restart with the setting switched off and the next refill the hot path skips the warm VM that booted
    with the operator's root: deleted, and the session gets a fresh clone with `off`."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True)
    harness.add_golden()
    warm = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    harness.settings = dataclasses.replace(SETTINGS, operator_root=False)

    async def take(manager: VmManager) -> Any:
        return await manager.pool.take(GOLDEN_REF, ORG, WG_A)

    assert harness.run(take) is None  # the only warm VM was stale
    assert ("vm.assign_failed", {"vm_id": warm.id, "code": "vm_operator_root_stale"}) in harness.logs
    assert {vm["id"]: vm["state"] for vm in harness.vms()}[warm.id] == "deleted"
    row = harness.run(lambda manager: hub_start(manager, WG_A))
    assert (row.state, harness.fake.operator_root[row.lima_name]) == ("running", "off")
    # a warm VM of the current value is handed out as before
    fresh = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    taken = harness.run(lambda manager: manager.pool.take(GOLDEN_REF, ORG, WG_B))
    assert taken is not None
    assert taken.id == fresh.id


def test_a_take_cancelled_during_the_check_leaves_no_half_assigned_vm(harness: Harness) -> None:
    """The check runs after the row was taken (`assigning`, the workgroup's): a cancellation there deletes it like one
    during the assignment, so it never holds the workgroup or a slot until the next start of the daemon."""
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.add_golden()
    warm = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))

    async def body(manager: VmManager) -> None:
        async def cancelled(_name: str) -> bool:
            raise asyncio.CancelledError

        manager.env.operator_root_stale = cancelled  # type: ignore[method-assign,assignment]
        with pytest.raises(asyncio.CancelledError):
            await manager.pool.take(GOLDEN_REF, ORG, WG_A)

    harness.run(body)
    assert {vm["id"]: vm["state"] for vm in harness.vms()}[warm.id] == "deleted"


def test_a_pool_vm_of_an_older_golden_or_without_its_instance_is_not_judged(harness: Harness) -> None:
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True)
    harness.add_golden()
    row = harness.run(lambda manager: manager.pool.fill_one(GOLDEN_REF))
    harness.settings = dataclasses.replace(SETTINGS, operator_root=False)
    assert harness.run(lambda manager: manager.pool.purge(GOLDEN_REF)) == 0  # no parameter: nothing to compare

    async def missing(manager: VmManager) -> Any:
        return await manager.env.operator_root_stale(f"{PREFIX}arp-00000000")

    assert harness.run(missing) is False
    assert {vm["id"]: vm["state"] for vm in harness.vms()}[row.id] == "pool"


def test_a_profile_is_taken_on_a_device_without_the_operators_root(
    harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator's capture needs no sudo of the Lima default user: the runner asks the guest's control process
    (root) over the control socket with the control token (`POST /v1/profile`, the path of `process.profile`), which
    runs the pinned py-spy itself. So `agent-platform device profile` works on a VM booted with `off` too."""
    monkeypatch.setattr(profiler, "PY_SPY", str(pyspy_fake.install(tmp_path)))
    log = tmp_path / "calls.jsonl"
    for name, value in pyspy_fake.environment(log).items():
        monkeypatch.setenv(name, value)
    harness.fake.lima_yaml = LIMA_YAML_OPERATOR_ROOT
    harness.add_golden()  # SETTINGS: the operator's root is off

    async def body(manager: VmManager) -> Any:
        row = await manager.pool.fill_one(GOLDEN_REF)
        before = len(harness.fake.calls)
        async with await manager.env.client(row) as guest:
            answer = await guest.profile({"process": "control", "mode": "dump"})
        return row, answer, harness.fake.calls[before:]

    row, answer, during = harness.run(body)
    assert harness.fake.operator_root[row.lima_name] == "off"
    assert profiler.unpack(answer).decode() == pyspy_fake.DUMP
    [call] = pyspy_fake.calls(log)
    assert call[:2] == ["dump", "--pid"]
    assert "--locals" not in call
    assert "sudo" not in call
    # the capture reached the guest only through its control socket: no `limactl shell`, so no sudo of the Lima user
    assert [argv for argv, _ in during if argv[0] in ("shell", "copy")] == []


def test_a_restart_of_a_vm_of_an_older_golden_gets_no_parameter(harness: Harness) -> None:
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await hub_start(manager, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    row = harness.run(lambda manager: hub_start(manager, WG_A, vm=old.id))
    assert (row.id, row.state) == (old.id, "running")
    assert [operator_sets(argv) for argv in starts(harness, old.lima_name)] == [[], []]
