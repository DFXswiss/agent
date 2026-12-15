"""VM requests without a size and sessions of a guest older than the VM sizes in cores (KONZEPT E-84 point 2, owner
decision of 2026-12-15, ADR-1085 addendum): a refused size reaches an older guest at once as an error code its
contracts know, and a request of any guest that names no size gets the default the hub names in the device state
(`default_cpus`, 1 core); the runner chooses no size itself."""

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
        ({"default_cpus": 1}, 1),
        ({"default_cpus": 16}, 16),
        ({"default_cpus": None}, None),
        ({}, None),  # an older hub
        (None, None),
        ({"default_cpus": 3}, None),  # no size of any class
        ({"default_cpus": True}, None),
        ({"default_cpus": "1"}, None),
    ],
)
def test_the_runner_reads_the_hubs_default_size(desired: Any, expected: int | None) -> None:
    assert vm_size.default_cpus(desired) == expected


@pytest.mark.parametrize(("requested", "hub", "expected"), [(None, 1, 1), (2, 1, 2), (None, None, None)])
def test_a_test_run_without_a_size_gets_the_hubs_default(
    monkeypatch: pytest.MonkeyPatch, requested: int | None, hub: int | None, expected: int | None
) -> None:
    """`test.run` without `cpus` and without a declaration, of any guest: the hub's default of 1 core (KONZEPT E-84
    point 2); named cores win; a visible refusal while the hub names no default."""

    async def declared(*_args: Any) -> None:
        return None

    monkeypatch.setattr(testrun.resources, "declared", declared)

    def size_for(need: Any, cpus: int | None = None) -> Any:
        return None if cpus is None else SimpleNamespace(cpus=cpus)

    def default_cpus() -> int:
        if hub is None:
            raise OperationFailed(vm_size.CODE, message=vm_size.message(vm_size.DEFAULT_MISSING))
        return hub

    runs: Any = SimpleNamespace(workvms=SimpleNamespace(size_for=size_for, default_cpus=default_cpus))
    params = {"kind": "unit", "command": "true"}
    choose = testrun.TestRuns._choice
    if expected is None:
        with pytest.raises(OperationFailed) as caught:
            asyncio.run(choose(runs, Path("x.tar"), params, requested))
        assert caught.value.message == vm_size.message(vm_size.DEFAULT_MISSING)
    else:
        assert asyncio.run(choose(runs, Path("x.tar"), params, requested)).cpus == expected
