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

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from agent_guest import profiler
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import OPERATOR_ROOT_PARAM, operator_root_params
from agent_runner.vm.records import GoldenRef
from tests.platform.guest import pyspy_fake

from .guests import GOLDEN, LIMA_YAML, LIMA_YAML_OPERATOR_ROOT, ORG, PREFIX, SETTINGS, WG_A, Harness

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
        ("#   limactl start --set '.param.AGENT_GUEST_OPERATOR_ROOT=\"on|off\"'\nparam:\n  X: \"\"\n", True, {}),
        ('provision:\n- script: |\n    echo "$PARAM_AGENT_GUEST_OPERATOR_ROOT"\n', True, {}),
    ],
)
def test_operator_root_params_only_for_a_template_that_declares_it(
    tmp_path: Path, text: str, on: bool, expected: dict[str, str]
) -> None:
    (tmp_path / "lima.yaml").write_text(text, encoding="utf-8")
    assert operator_root_params(str(tmp_path), on) == expected


def test_operator_root_params_of_an_unreadable_instance_is_nothing(tmp_path: Path) -> None:
    assert operator_root_params(str(tmp_path), True) == {}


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
        row = await manager.ensure_vm(ORG, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    assert harness.fake.operator_root[old.lima_name] == "on"
    for on, value in ((False, "off"), (True, "on")):
        harness.settings = dataclasses.replace(harness.settings, operator_root=on)

        async def restart(manager: VmManager) -> Any:
            row = await manager.ensure_vm(ORG, WG_A, prefer=[old.id])
            await manager.stop_vm(row.id)
            return row

        assert harness.run(restart).id == old.id
        assert operator_sets(starts(harness, old.lima_name)[-1]) == [f'.param.{OPERATOR_ROOT_PARAM}="{value}"']
        assert harness.fake.operator_root[old.lima_name] == value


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
        async with await manager.env.client(row) as guest:
            return row, await guest.profile({"process": "control", "mode": "dump"})

    row, answer = harness.run(body)
    assert harness.fake.operator_root[row.lima_name] == "off"
    assert profiler.unpack(answer).decode() == pyspy_fake.DUMP
    [call] = pyspy_fake.calls(log)
    assert call[:2] == ["dump", "--pid"] and "--locals" not in call and "sudo" not in call


def test_a_restart_of_a_vm_of_an_older_golden_gets_no_parameter(harness: Harness) -> None:
    harness.settings = dataclasses.replace(SETTINGS, operator_root=True, pool_size=0)
    harness.add_golden()

    async def stopped(manager: VmManager) -> Any:
        row = await manager.ensure_vm(ORG, WG_A)
        return await manager.stop_vm(row.id)

    old = harness.run(stopped)
    row = harness.run(lambda manager: manager.ensure_vm(ORG, WG_A, prefer=[old.id]))
    assert (row.id, row.state) == (old.id, "running")
    assert [operator_sets(argv) for argv in starts(harness, old.lima_name)] == [[], []]
