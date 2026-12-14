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
    """ADR-1085 D14: `contracts/vm/packages.json` is the one catalogue, per device class; the runner ships it byte for
    byte as package data and takes every figure from it (no figure of a class is a constant of the code)."""
    contract = (ROOT / "contracts" / "vm" / "packages.json").read_bytes()
    shipped = (ROOT / "src" / "agent_runner" / vm_size.CATALOGUE_FILE).read_bytes()
    assert shipped == contract
    found = json.loads(contract.decode("utf-8"))
    assert (found["cores_min"], found["cores_max"]) == (vm_size.MIN_CPUS, vm_size.MAX_CPUS)
    assert (found["error_code"], found["message"]) == (vm_size.CODE, vm_size.SENTENCE)
    classes = {
        name: (entry["memory_mib_per_core"], entry["disk_gib_per_core"], entry["sold"], entry.get("interim", False))
        for name, entry in found["classes"].items()
    }
    copy = {
        name: (c.memory_mib_per_core, c.disk_gib_per_core, c.sold, c.interim) for name, c in vm_size.CLASSES.items()
    }
    assert classes == copy


def test_the_classes_of_the_devices() -> None:
    """M6 is sold, 2 GiB and 15 GiB per core; M5 is an operator's own device, never sold, for the time being with the
    ratio of M6 (`interim`). Without a class every value is the one of M6; an unknown class is refused."""
    assert vm_size.catalogue(vm_size.M6) == vm_size.CATALOGUE
    assert dict(vm_size.catalogue(vm_size.M5)) == dict(vm_size.CATALOGUE)  # the interim ratio of M6
    assert (vm_size.CLASSES[vm_size.M6].sold, vm_size.CLASSES[vm_size.M5].sold) == (True, False)
    assert (vm_size.CLASSES[vm_size.M6].interim, vm_size.CLASSES[vm_size.M5].interim) == (False, True)
    assert [vm_size.vm_class(value) for value in (None, "M6", "M5")] == ["M6", "M6", "M5"]
    for value in ("M4", "m5", "", 5, True):
        with pytest.raises(ValueError, match="vm_class"):
            vm_size.vm_class(value)
    # a declaration keeps the package's figures on every device (the public rule): RAM twice the cores
    assert vm_size.memory_of(4, 8192) == 8192
    with pytest.raises(VmSizeInvalid):
        vm_size.memory_of(4, 24576)


def test_only_the_sold_class_never_overbooks_and_the_former_disks_for_the_other() -> None:
    """The disk is never overbooked only on the sold class (M6); a device of another class (M5) counts the former disks
    in today's checks: 50 GiB up to 4 cores, 100 up to 8, 200 above (the former standard, large and xlarge)."""
    assert (vm_size.sold(vm_size.M6), vm_size.sold(vm_size.M5)) == (True, False)
    assert [vm_size.former_disk_gib(n) for n in (1, 4, 5, 8, 9, 12)] == [50, 50, 100, 100, 200, 200]


def test_a_class_of_its_own_ratio_sizes_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Once a class has a ratio of its own (here 6 GiB and 24 GiB per core), every size of it follows that ratio; the
    declarations keep the package's figures."""
    monkeypatch.setattr(vm_size, "CLASSES", {**vm_size.CLASSES, "M5": vm_size.VmClass("M5", 6144, 24, sold=False)})
    assert dict(vm_size.catalogue(vm_size.M5)) == {n: (n, 6144 * n, 24 * n) for n in range(1, 13)}
    assert [vm_size.memory_mib(4, c) for c in (vm_size.M6, vm_size.M5)] == [8192, 24576]
    assert [vm_size.disk_gib(4, c) for c in (vm_size.M6, vm_size.M5)] == [60, 96]
    with pytest.raises(VmSizeInvalid):
        vm_size.memory_of(4, vm_size.memory_mib(4, vm_size.M5))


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


def test_the_disk_must_be_15_gib_per_core() -> None:
    assert [vm_size.disk_of(n, 15 * n) for n in range(1, 13)] == [15 * n for n in range(1, 13)]
    for cores, gib in ((1, 20), (4, 50), (8, 100), (12, 200), (4, 0)):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.disk_of(cores, gib)
        assert caught.value.code == "vm_size_invalid"
        assert caught.value.reason == f"disk {gib}GiB is not 15 GiB per core"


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
