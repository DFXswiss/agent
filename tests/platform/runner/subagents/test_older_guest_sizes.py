"""Sessions of a guest older than the VM sizes in cores (the transition of KONZEPT E-84 of 2026-12-15, ADR-1085
addendum): a refused size reaches them at once as an error code their contracts know, and a new work VM they name no
size for gets the cores the hub names in the device state (`older_guest_cpus`); the runner chooses no size itself."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.operations.extensions import OperationFailed
from agent_runner.subagents import guest_features
from agent_runner.workvm import testrun

ROOT = Path(__file__).resolve().parents[4]


def test_an_older_guest_reads_vm_size_invalid_as_params_invalid() -> None:
    """The guest validates its answers against its contracts: one without `ADR-1085-vm-cpus` refused an answer with
    `vm_size_invalid`, so its `workvm.request` stayed `pending` for good."""
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "vm_size_invalid", "message": "m"}}
    assert guest_features.without_size_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.without_size_codes({"status": "ok"}) == {"status": "ok"}
    assert guest_features.code_for("vm_size_invalid", forks=True, moves=True, sizes=False) == "params_invalid"
    assert guest_features.code_for("vm_size_invalid", forks=True, moves=True) == "vm_size_invalid"
    assert guest_features.size_code(None) is None
    assert guest_features.VM_CPUS.name == "ADR-1085-vm-cpus"
    assert (ROOT / "src/agent_guest/contract_changes/ADR-1085-vm-cpus.json").is_file()


def test_the_operation_answer_of_an_older_guest_names_params_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    everything = [path.stem for path in (ROOT / "src/agent_guest/contract_changes").glob("*.json")]
    changes = {"vm-old": [name for name in everything if name != "ADR-1085-vm-cpus"], "vm-new": everything}

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        return vm_id is None or guest_features.supports(("0.32.0", changes[vm_id]), version)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    refused = {"operation_id": "o", "status": "rejected", "error": {"code": "vm_size_invalid", "message": "m"}}
    nothing: Any = None
    old = asyncio.run(guest_features.answer_for(nothing, "vm-old", refused))
    assert old["error"] == {"code": "params_invalid", "message": "m"}
    assert asyncio.run(guest_features.answer_for(nothing, "vm-new", refused)) == refused


def test_every_gate_of_an_answer_has_its_older_form() -> None:
    """`answer_for` applies the older form of every gate in one table (`older_forms`), the size codes among them."""
    gates = [feature for feature, _form in guest_features.older_forms()]
    assert len(gates) == len(set(map(repr, gates))) == 13
    assert (guest_features.VM_CPUS, guest_features.without_size_codes) in guest_features.older_forms()


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        ({"older_guest_cpus": 4}, 4),
        ({"older_guest_cpus": 16}, 16),
        ({"older_guest_cpus": None}, None),
        ({}, None),  # an older hub
        (None, None),
        ({"older_guest_cpus": 3}, None),  # no size of any class
        ({"older_guest_cpus": True}, None),
        ({"older_guest_cpus": "4"}, None),
    ],
)
def test_the_runner_reads_the_hubs_size_for_an_older_guest(desired: Any, expected: int | None) -> None:
    assert vm_size.older_guest_cpus(desired) == expected


@pytest.mark.parametrize(("vm_id", "hub", "expected"), [("vm-old", 4, 4), ("vm-new", 4, None), ("vm-old", None, None)])
def test_a_test_run_of_an_older_guest_without_cores_gets_the_hubs_size(
    monkeypatch: pytest.MonkeyPatch, vm_id: str, hub: int | None, expected: int | None
) -> None:
    """`test.run` without `cpus` and without a declaration: the hub's size for a guest without the cores, `cores
    missing` for one with them, and a visible refusal while the hub names no size."""

    async def current_guest(_db: Any, found: str | None, version: Any = guest_features.CURRENT) -> bool:
        return found == "vm-new"

    async def declared(*_args: Any) -> None:
        return None

    monkeypatch.setattr(testrun, "current_guest", current_guest)
    monkeypatch.setattr(testrun.resources, "declared", declared)

    def size_for(need: Any, requested: int | None = None) -> Any:
        return None if requested is None else SimpleNamespace(cpus=requested)

    def older_guest_cpus() -> int:
        if hub is None:
            raise OperationFailed(vm_size.CODE, message=vm_size.message(vm_size.OLDER_GUEST_MISSING))
        return hub

    workvms = SimpleNamespace(size_for=size_for, older_guest_cpus=older_guest_cpus, deps=SimpleNamespace(db=None))
    runs: Any = SimpleNamespace(workvms=workvms)
    params = {"kind": "unit", "command": "true"}
    session: Any = SimpleNamespace(vm_id=vm_id)
    choose = testrun.TestRuns._choice
    if expected is None:
        with pytest.raises(OperationFailed) as caught:
            asyncio.run(choose(runs, Path("x.tar"), params, None, session))
        reason = vm_size.CORES_MISSING if hub is not None else vm_size.OLDER_GUEST_MISSING
        assert caught.value.message == vm_size.message(reason)
    else:
        assert asyncio.run(choose(runs, Path("x.tar"), params, None, session)).cpus == expected
