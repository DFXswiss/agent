"""The size of a VM of the runner: N cores, a size of the table of the device's class, RAM and disk from that row
(`agent_runner.vm_size`, rule E-84, ADR-1085 D1, D3, D15). Pure."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runner import vm_size
from agent_runner.vm_size import VmSizeInvalid

ROOT = Path(__file__).resolve().parents[3]

SENTENCE = (
    "A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8, 8/16 or 12/24 (cores/GiB)."
)


def test_the_catalogue_has_the_size_table_of_each_class() -> None:
    assert dict(vm_size.CATALOGUE) == {
        1: (1, 2048, 15),
        2: (2, 4096, 30),
        4: (4, 8192, 60),
        8: (8, 16384, 120),
        12: (12, 24576, 180),
    }
    assert dict(vm_size.catalogue(vm_size.M5)) == {
        1: (1, 2048, 15),
        2: (2, 4096, 30),
        4: (4, 8192, 60),
        8: (8, 16384, 120),
        16: (16, 49152, 240),
    }
    assert vm_size.catalogue() == vm_size.CATALOGUE
    assert vm_size.SENTENCE == SENTENCE
    assert vm_size.CODE == "vm_size_invalid"
    assert vm_size.ALL_SIZES == (1, 2, 4, 8, 12, 16)


def test_the_copy_is_the_one_catalogue_of_the_contracts() -> None:
    """ADR-1085 D14: `contracts/vm/packages.json` is the one catalogue, per device class; the runner ships it byte for
    byte as package data and takes every figure from it (no figure of a class is a constant of the code)."""
    contract = (ROOT / "contracts" / "vm" / "packages.json").read_bytes()
    shipped = (ROOT / "src" / "agent_runner" / vm_size.CATALOGUE_FILE).read_bytes()
    assert shipped == contract
    found = json.loads(contract.decode("utf-8"))
    assert (found["error_code"], found["message"]) == (vm_size.CODE, vm_size.SENTENCE)
    classes = {
        name: (
            entry["sold"],
            entry["overcommit"],
            tuple(entry["chips"]),
            tuple((size["cpus"], size["memory_mib"], size["disk_gib"]) for size in entry["sizes"]),
            entry["legacy_names"],
        )
        for name, entry in found["classes"].items()
    }

    def row(size: vm_size.Size) -> tuple[int, int | str, int]:
        return size.cpus, vm_size.DEVICE_BUDGET if size.memory_mib is None else size.memory_mib, size.disk_gib

    copy = {
        name: (c.sold, c.overcommit, c.chips, tuple(row(s) for s in c.sizes), dict(c.legacy_names))
        for name, c in vm_size.CLASSES.items()
    }
    assert classes == copy


def test_the_classes_of_the_devices() -> None:
    """M6 is sold and never handed out twice; M5 is an operator's own device, never sold, handed out several times
    over. Without a class every value is the one of M6; an unknown class is refused."""
    assert (vm_size.sold(vm_size.M6), vm_size.sold(vm_size.M5)) == (True, False)
    assert (vm_size.overcommit(vm_size.M6), vm_size.overcommit(vm_size.M5)) == (False, True)
    assert [vm_size.vm_class(value) for value in (None, "M6", "M5")] == ["M6", "M6", "M5"]
    for value in ("M4", "m5", "", 5, True):
        with pytest.raises(ValueError, match="vm_class"):
            vm_size.vm_class(value)
    # a declaration names exactly the RAM and disk of the size in the class's table
    assert vm_size.memory_of(4, 8192) == 8192
    assert vm_size.memory_of(16, 49152, vm_class=vm_size.M5) == 49152
    # 15 GiB per core on every class (#1858): the former M5 disk of 4 cores (50 GiB) follows from no class any more
    assert vm_size.disk_of(4, 60, vm_class=vm_size.M5) == 60
    assert vm_size.disk_of(16, 240, vm_class=vm_size.M5) == 240
    for vm_class in (vm_size.M5, vm_size.M6, None):
        with pytest.raises(VmSizeInvalid):
            vm_size.disk_of(4, 50, vm_class=vm_class)
    assert vm_size.disk_of(16, 240, vm_class=None) == 240  # some class offers it: the device's class decides later
    with pytest.raises(VmSizeInvalid):
        vm_size.memory_of(4, 24576)


def test_each_class_offers_its_own_sizes() -> None:
    """12 cores only on M6, 16 only on M5 (ADR-1085 D15)."""
    assert vm_size.cpus(12, vm_size.M6) == 12
    assert vm_size.cpus(16, vm_size.M5) == 16
    assert vm_size.cpus(16) == 16  # any class: the device's class decides when the VM is sized
    # Review 1 of 817a5f5: the reason names the device's class and its sizes; the fixed sentence stays the offer of the
    # class sold, which other organizations are given
    with pytest.raises(VmSizeInvalid) as caught:
        vm_size.cpus(12, vm_size.M5)
    assert caught.value.reason == "cores not offered on class M5: 12 (offered: 1, 2, 4, 8, 16)"
    assert caught.value.message == f"{SENTENCE} cores not offered on class M5: 12 (offered: 1, 2, 4, 8, 16)."
    with pytest.raises(VmSizeInvalid, match=r"cores not offered on class M6: 16 \(offered: 1, 2, 4, 8, 12\)\.$"):
        vm_size.cpus(16, vm_size.M6)
    assert vm_size.requested({"cpus": 16}, vm_class=vm_size.M5) == 16


def test_no_former_disk_quota_is_left_on_the_device() -> None:
    """#1855: the work VMs' own disk quota of a class handed out several times over, which counted the former disks
    (50, 100, 200 GiB), is gone with every other disk model of the device's own: the measured disk decides."""
    assert not hasattr(vm_size, "former_disk_gib")
    assert not hasattr(vm_size, "FORMER_DISK_GIB")


def test_the_largest_size_of_m6_takes_the_device_budget() -> None:
    assert vm_size.takes_budget(12, vm_size.M6)
    assert not vm_size.takes_budget(16, vm_size.M5)
    assert vm_size.memory_mib(12, vm_size.M6, 28_672) == 28_672
    assert vm_size.memory_mib(12, vm_size.M6) == 24_576  # unknown budget: the least the device promises
    assert vm_size.memory_mib(16, vm_size.M5, 500_000) == 49_152


@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12])
def test_every_size_of_the_class_sold_is_accepted(cpus: int) -> None:
    assert vm_size.cpus(cpus, vm_size.M6) == cpus
    assert vm_size.requested({"cpus": cpus}) == cpus
    assert vm_size.memory_of(cpus, 2048 * cpus) == 2048 * cpus
    assert vm_size.label(cpus) == f"{cpus} CPU / {2 * cpus} GiB"


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (0, "cores not offered: 0"),
        (3, "cores not offered: 3"),
        (13, "cores not offered: 13"),
        (-1, "cores not offered: -1"),
        (True, "cores not offered: True"),
        (4.0, "cores not offered: 4.0"),
        ("4", "cores not offered: 4"),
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
    for value, reason in ((0, "cores not offered: 0"), (13, "cores not offered: 13"), (None, "cores missing")):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.requested({"cpus": value})
        assert caught.value.reason == reason
    assert vm_size.requested({"vm_cpus": 8}, "vm_cpus") == 8


def test_ram_must_follow_from_the_cores() -> None:
    for cores, mib in ((4, 4096), (4, 16384), (1, 1024), (12, 32768), (2, 4095)):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.memory_of(cores, mib)
        assert caught.value.reason == f"RAM {mib}MiB does not follow from the cores"
    with pytest.raises(VmSizeInvalid, match=r"RAM 8GiB does not follow from the cores\.$"):
        vm_size.memory_of(8, 8192, "8GiB")


def test_the_disk_must_follow_from_the_cores() -> None:
    assert [vm_size.disk_of(n, 15 * n) for n in (1, 2, 4, 8, 12)] == [15, 30, 60, 120, 180]
    for cores, gib in ((1, 20), (4, 50), (8, 100), (12, 200), (4, 0)):
        with pytest.raises(VmSizeInvalid) as caught:
            vm_size.disk_of(cores, gib)
        assert caught.value.code == "vm_size_invalid"
        assert caught.value.reason == f"disk {gib}GiB does not follow from the cores"


def test_derived_values() -> None:
    assert [vm_size.memory_mib(n) for n in (1, 4, 12)] == [2048, 8192, 24576]
    assert [vm_size.disk_gib(n) for n in (1, 4, 8, 12)] == [15, 60, 120, 180]
    assert [vm_size.disk_gib(n, vm_size.M5) for n in (1, 2, 4, 8, 16)] == [15, 30, 60, 120, 240]
    assert vm_size.disk_gib(5) == 75  # a size no table holds (history): 15 GiB per core
    assert vm_size.label(16, 32768) == "16 CPU / 32 GiB"
    assert vm_size.label(1, 1536) == "1 CPU / 1.5 GiB"


def test_old_names_by_the_class() -> None:
    assert dict(vm_size.OLD_NAMES) == {"standard": 4, "large": 8, "xlarge": 12}
    assert [vm_size.from_old_name(name) for name in ("standard", "large", "xlarge")] == [4, 8, 12]
    assert [vm_size.from_old_name(name, vm_size.M5) for name in ("standard", "large", "xlarge")] == [4, 8, 16]
    assert vm_size.legacy_names() == {"standard", "large", "xlarge"}
    with pytest.raises(VmSizeInvalid, match=r"size names are gone: huge\.$"):
        vm_size.from_old_name("huge")


def test_a_reason_shows_a_long_or_odd_value_cut_and_printable() -> None:
    with pytest.raises(VmSizeInvalid) as caught:
        vm_size.cpus("x" * 100)
    assert caught.value.reason == "cores not offered: " + "x" * 61 + "..."
    with pytest.raises(VmSizeInvalid) as odd:
        vm_size.requested({"size": "groß\n"})
    assert odd.value.reason == "size names are gone: gro??"
