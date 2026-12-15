"""Sessions of a guest older than the VM sizes in cores (ADR-1085 addendum of 2026-12-15): a refused size reaches them
at once as an error code their contracts know, and their former size names are judged as the cores of the device's
class."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.operations.extensions import CheckFailed, OperationFailed
from agent_runner.operations.pipeline import Pipeline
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


@pytest.mark.parametrize(
    ("vm_class", "params", "expected"),
    [
        (vm_size.M6, {"size": "standard"}, {"cpus": 4}),
        (vm_size.M6, {"size": "large", "scope": "session"}, {"cpus": 8, "scope": "session"}),
        (vm_size.M6, {"size": "xlarge"}, {"cpus": 12}),
        (vm_size.M5, {"size": "xlarge"}, {"cpus": 16}),
        (vm_size.M6, {"size": "large", "cpus": 2}, {"cpus": 2}),
        (vm_size.M6, {"scope": "task"}, {"scope": "task"}),
    ],
)
def test_the_former_size_names_become_cores_of_the_class(
    vm_class: str, params: dict[str, object], expected: dict[str, object]
) -> None:
    assert vm_size.older_guest_params(params, vm_class) == expected


@pytest.mark.parametrize("name", ["huge", 4, None])
def test_a_value_that_is_no_former_size_name_is_refused(name: object) -> None:
    with pytest.raises(vm_size.VmSizeInvalid) as caught:
        vm_size.older_guest_params({"size": name})
    assert caught.value.message.startswith(vm_size.SENTENCE)
    assert "size names are gone" in caught.value.message


def test_the_former_default_size_is_the_standard_of_the_class() -> None:
    assert vm_size.former_default() == vm_size.CLASSES[vm_size.M6].legacy_names["standard"] == 4
    assert vm_size.former_default(vm_size.M5) == 4


def _pipeline(vm_class: str) -> Any:
    config = SimpleNamespace(vm_class=vm_class)
    return SimpleNamespace(env=SimpleNamespace(db=None, context=SimpleNamespace(config=config)))


def _op(op_type: str, params: dict[str, Any], vm_id: str = "vm-old") -> Any:
    return SimpleNamespace(type=op_type, params=params, vm_id=vm_id)


@pytest.fixture
def guests(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def current_guest(_db: Any, vm_id: str | None, version: Any = guest_features.CURRENT) -> bool:
        asked.append(str(vm_id))
        return vm_id == "vm-new"

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return asked


def test_the_pipeline_judges_the_size_name_of_an_older_guest_as_cores(guests: list[str]) -> None:
    """The formal checks refused `size` with `vm_size_invalid` (`checks._size_check`); for a guest whose contract
    offers only the size names they now judge its cores in the device's class."""
    run = Pipeline._sized_params
    found = asyncio.run(run(_pipeline(vm_size.M5), _op("workvm.request", {"size": "xlarge"})))
    assert found == {"cpus": 16}
    found = asyncio.run(run(_pipeline(vm_size.M6), _op("test.run", {"size": "standard", "kind": "unit"})))
    assert found == {"cpus": 4, "kind": "unit"}
    assert guests == ["vm-old", "vm-old"]


def test_the_pipeline_keeps_the_parameters_of_every_other_request(guests: list[str]) -> None:
    run = Pipeline._sized_params
    newer = {"size": "large"}  # a guest with the cores: the size name stays and is refused by the formal checks
    assert asyncio.run(run(_pipeline(vm_size.M6), _op("workvm.request", newer, "vm-new"))) is newer
    plain = {"cpus": 2}
    assert asyncio.run(run(_pipeline(vm_size.M6), _op("workvm.request", plain))) is plain
    other = {"size": "large"}
    assert asyncio.run(run(_pipeline(vm_size.M6), _op("browser.open", other))) is other
    assert guests == ["vm-new"]  # the guest is asked only for a sized type that names a size


@pytest.mark.parametrize(("vm_id", "expected"), [("vm-old", 4), ("vm-new", None)])
def test_a_test_run_of_an_older_guest_without_cores_gets_the_former_default_size(
    monkeypatch: pytest.MonkeyPatch, vm_id: str, expected: int | None
) -> None:
    """`test.run` without `cpus` and without a declaration: the former default size for a guest without the cores,
    `cores missing` for one with them."""

    async def current_guest(_db: Any, found: str | None, version: Any = guest_features.CURRENT) -> bool:
        return found == "vm-new"

    async def declared(*_args: Any) -> None:
        return None

    monkeypatch.setattr(testrun, "current_guest", current_guest)
    monkeypatch.setattr(testrun.resources, "declared", declared)

    def size_for(need: Any, requested: int | None = None) -> Any:
        return None if requested is None else SimpleNamespace(cpus=requested)

    deps = SimpleNamespace(db=None, settings=SimpleNamespace(vm_class=vm_size.M6))
    runs: Any = SimpleNamespace(workvms=SimpleNamespace(size_for=size_for, deps=deps))
    params = {"kind": "unit", "command": "true"}
    session: Any = SimpleNamespace(vm_id=vm_id)
    choose = testrun.TestRuns._choice
    if expected is None:
        with pytest.raises(OperationFailed) as caught:
            asyncio.run(choose(runs, Path("x.tar"), params, None, session))
        assert caught.value.message == vm_size.message(vm_size.CORES_MISSING)
    else:
        assert asyncio.run(choose(runs, Path("x.tar"), params, None, session)).cpus == expected


def test_the_pipeline_refuses_an_unknown_size_name_on_its_pointer(guests: list[str]) -> None:
    with pytest.raises(CheckFailed) as caught:
        asyncio.run(Pipeline._sized_params(_pipeline(vm_size.M6), _op("workvm.request", {"size": "huge"})))
    error = caught.value.error()
    assert error["code"] == "vm_size_invalid"
    assert error["pointers"] == ["/params/size"]
