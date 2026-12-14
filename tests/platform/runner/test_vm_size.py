"""The size of a VM of the runner: N packages of 1 CPU core and 2 GiB RAM, 1 <= N <= 12 (`agent_runner.vm_size`,
owner rule of 2026-12-14). Pure."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runner import vm_size
from agent_runner.vm_size import VmSizeInvalid

ROOT = Path(__file__).resolve().parents[3]

SENTENCE = (
    "A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12,"
    " 7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB)."
)


def test_the_catalogue_has_the_twelve_sizes() -> None:
    assert dict(vm_size.CATALOGUE) == {n: (n, 2048 * n, 15 * n) for n in range(1, 13)}
    assert vm_size.catalogue() == vm_size.CATALOGUE
    assert vm_size.SENTENCE == SENTENCE
    assert vm_size.CODE == "vm_size_invalid"


def test_the_copy_is_the_one_catalogue_of_the_contracts() -> None:
    """ADR-1085 D14: `contracts/vm/packages.json` is the one catalogue; the runner keeps a copy this test compares."""
    found = json.loads((ROOT / "contracts" / "vm" / "packages.json").read_text(encoding="utf-8"))
    assert (found["cores_min"], found["cores_max"]) == (vm_size.MIN_CPUS, vm_size.MAX_CPUS)
    assert (found["memory_mib_per_core"], found["disk_gib_per_core"]) == (vm_size.MIB_PER_CPU, vm_size.GIB_PER_CPU)
    assert (found["error_code"], found["message"]) == (vm_size.CODE, vm_size.SENTENCE)
    packages = {entry["cpus"]: (entry["cpus"], entry["memory_mib"], entry["disk_gib"]) for entry in found["packages"]}
    assert packages == dict(vm_size.CATALOGUE)


@pytest.mark.parametrize("cpus", range(1, 13))
def test_every_allowed_size_is_accepted(cpus: int) -> None:
    assert vm_size.cpus(cpus) == cpus
    assert vm_size.requested({"cpus": cpus}) == cpus
    assert vm_size.memory_of(cpus, 2048 * cpus) == 2048 * cpus
    assert vm_size.label(cpus) == f"{cpus} CPU / {2 * cpus} GiB"


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (0, "cores out of range: 0"),
        (13, "cores out of range: 13"),
        (-1, "cores out of range: -1"),
        (16, "cores out of range: 16"),
        (True, "cores out of range: True"),
        (4.0, "cores out of range: 4.0"),
        ("4", "cores out of range: 4"),
        (None, "cores missing"),
    ],
)
def test_other_cores_are_vm_size_invalid(value: object, reason: str) -> None:
    with pytest.raises(VmSizeInvalid) as caught:
        vm_size.cpus(value)
    assert caught.value.code == "vm_size_invalid"
    assert caught.value.reason == reason
    assert caught.value.message == f"{SENTENCE} {reason}."
    assert str(caught.value) == caught.value.message


def test_a_request_names_cores_or_nothing_never_a_size_name() -> None:
    assert vm_size.requested({}) is None
    assert vm_size.requested({"command": "x"}) is None
    for name in ("standard", "large", "xlarge", "session"):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.requested({"size": name})
        assert caught.value.reason == f"size names are gone: {name}"
        with pytest.raises(VmSizeInvalid):
            vm_size.requested({"size": name, "cpus": 4})  # a size name is refused also next to cores
    for value, reason in ((0, "cores out of range: 0"), (13, "cores out of range: 13"), (None, "cores missing")):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.requested({"cpus": value})
        assert caught.value.reason == reason
    assert vm_size.requested({"vm_cpus": 6}, "vm_cpus") == 6


def test_ram_must_be_twice_the_cores() -> None:
    for cores, mib in ((4, 4096), (4, 16384), (1, 1024), (12, 32768), (2, 4095)):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.memory_of(cores, mib)
        assert caught.value.reason == f"RAM {mib}MiB is not twice the cores"
    with pytest.raises(VmSizeInvalid, match=r"RAM 8GiB is not twice the cores\.$"):
        vm_size.memory_of(8, 8192, "8GiB")


def test_derived_values() -> None:
    assert [vm_size.memory_mib(n) for n in (1, 4, 12)] == [2048, 8192, 24576]
    assert [vm_size.disk_gib(n) for n in (1, 4, 5, 8, 9, 12)] == [15, 60, 75, 120, 135, 180]
    assert vm_size.label(16, 32768) == "16 CPU / 32 GiB"
    assert vm_size.label(1, 1536) == "1 CPU / 1.5 GiB"


def test_old_names_for_history_and_configuration_only() -> None:
    assert dict(vm_size.OLD_NAMES) == {"standard": 4, "large": 8, "xlarge": 12}
    assert [vm_size.from_old_name(name) for name in ("standard", "large", "xlarge")] == [4, 8, 12]
    with pytest.raises(VmSizeInvalid, match=r"size names are gone: huge\.$"):
        vm_size.from_old_name("huge")


def test_a_reason_shows_a_long_or_odd_value_cut_and_printable() -> None:
    with pytest.raises(VmSizeInvalid) as caught:
        vm_size.cpus("x" * 100)
    assert caught.value.reason == "cores out of range: " + "x" * 61 + "..."
    with pytest.raises(VmSizeInvalid) as odd:
        vm_size.requested({"size": "groß\n"})
    assert odd.value.reason == "size names are gone: gro??"
