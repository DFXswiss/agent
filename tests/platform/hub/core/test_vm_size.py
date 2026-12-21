"""U-HUB-core (VM packages): the offered sizes of a Lima VM (1, 2, 4, 8 and 12 cores), their derived values and the
refusal `vm_size_invalid` with its fixed sentence and reason (13-work-vm.md section 2, `agent_hub.vm_size`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_hub import vm_size


def test_the_hub_names_the_default_size_of_a_request_without_a_size() -> None:
    """KONZEPT E-84 point 2 (owner decision of 2026-12-15, "wenn man nichts mitgibt bekommt man 1 Kern"): the hub, not
    the runner, names the cores of a VM request that names none - 1 core on every class, none without a class."""
    assert vm_size.DEFAULT_CPUS == 1
    assert vm_size.default_cpus("M6") == vm_size.default_cpus("M5") == 1
    assert vm_size.default_cpus(None) is None
    assert vm_size.default_cpus("M9") is None


def test_the_catalogue_holds_exactly_the_offered_sizes() -> None:
    """Owner decision of 2026-12-14: only the sizes that make sense are offered."""
    assert vm_size.SIZES == (1, 2, 4, 8, 12)
    assert vm_size.CATALOGUE == (
        (1, 2048, 15),
        (2, 4096, 30),
        (4, 8192, 60),
        (8, 16384, 120),
        (12, 24576, 180),
    )


@pytest.mark.parametrize("cpus", [1, 2, 4, 8, 12])
def test_every_offered_size_is_accepted(cpus: int) -> None:
    assert vm_size.check_cpus(cpus) == cpus
    assert vm_size.memory_mib(cpus) == 2 * 1024 * cpus
    assert vm_size.packages(cpus, vm_size.memory_mib(cpus)) == cpus


@pytest.mark.parametrize(
    ("value", "code", "reason"),
    [
        (None, "cores_missing", "cores missing"),
        (0, "cores_not_offered", "cores not offered: 0"),
        (3, "cores_not_offered", "cores not offered: 3"),
        (5, "cores_not_offered", "cores not offered: 5"),
        (9, "cores_not_offered", "cores not offered: 9"),
        (11, "cores_not_offered", "cores not offered: 11"),
        (13, "cores_not_offered", "cores not offered: 13"),
        (-1, "cores_not_offered", "cores not offered: -1"),
        (4.0, "cores_not_offered", "cores not offered: 4.0"),
        (True, "cores_not_offered", "cores not offered: True"),
        ([4], "cores_not_offered", "cores not offered: [4]"),
        ("standard", "size_name", "size names are gone: standard"),
        ("large", "size_name", "size names are gone: large"),
        ("xlarge", "size_name", "size names are gone: xlarge"),
        ("session", "size_name", "size names are gone: session"),
        ("4", "cores_not_offered", "cores not offered: 4"),
        ("huge", "cores_not_offered", "cores not offered: huge"),
    ],
)
def test_every_other_size_is_refused_with_the_fixed_sentence(value: object, code: str, reason: str) -> None:
    with pytest.raises(vm_size.VmSizeInvalid) as raised:
        vm_size.check_cpus(value)
    assert (raised.value.code, raised.value.reason) == (code, reason)
    assert str(raised.value) == f"{vm_size.SENTENCE} {reason}"
    assert str(raised.value).startswith(
        "A VM size is one of 1, 2, 4, 8 or 12 CPU cores; RAM is 2 GiB per core: 1/2, 2/4, 4/8, 8/16 or 12/24"
        " (cores/GiB)."
    )
    error = vm_size.invalid(raised.value, "/cpus")
    assert (error.code, error.status, error.detail) == ("vm_size_invalid", 400, {"pointers": ["/cpus"], "reason": code})


def test_a_long_value_is_cut_in_the_reason() -> None:
    with pytest.raises(vm_size.VmSizeInvalid) as raised:
        vm_size.check_cpus("x" * 100)
    assert raised.value.reason == "cores not offered: " + "x" * 32


@pytest.mark.parametrize(("needed", "offered"), [(1, 1), (2, 2), (3, 4), (5, 8), (8, 8), (9, 12), (12, 12), (13, None)])
def test_the_next_offered_size(needed: int, offered: int | None) -> None:
    assert vm_size.next_size(needed) == offered


@pytest.mark.parametrize(
    ("vm_class", "cpus", "memory", "disk"),
    [
        ("M6", 1, 2048, 15),
        ("M6", 2, 4096, 30),
        ("M6", 4, 8192, 60),
        ("M6", 8, 16384, 120),
        ("M6", 12, 24576, 180),
        # owner decision of 2026-12-19 (#1858): 15 GiB of disk per core on M5 as on M6
        ("M5", 1, 2048, 15),
        ("M5", 2, 4096, 30),
        ("M5", 4, 8192, 60),
        ("M5", 8, 16384, 120),
        ("M5", 16, 49152, 240),
    ],
)
def test_ram_and_disk_follow_the_size_table_of_the_class(vm_class: str, cpus: int, memory: int, disk: int) -> None:
    assert (vm_size.memory_mib(cpus, vm_class), vm_size.disk_gib(cpus, vm_class)) == (memory, disk)
    assert (cpus, memory, disk) in vm_size.catalogue(vm_class)
    assert vm_size.CLASSES[vm_class].sold is (vm_class == vm_size.SOLD)
    assert vm_size.CLASSES[vm_class].overcommit is (vm_class != vm_size.SOLD)


def test_each_class_offers_its_own_sizes() -> None:
    assert (vm_size.CLASSES["M6"].cpus, vm_size.CLASSES["M5"].cpus) == ((1, 2, 4, 8, 12), (1, 2, 4, 8, 16))
    assert vm_size.ALL_SIZES == (1, 2, 4, 8, 12, 16)
    assert vm_size.offered(["M6"]) == (1, 2, 4, 8, 12)
    assert vm_size.offered(["M6", "M5"]) == (1, 2, 4, 8, 12, 16)
    assert vm_size.check_cpus(16, vm_size.offered(["M6", "M5"])) == 16
    with pytest.raises(vm_size.VmSizeInvalid, match=r"cores not offered: 16$"):
        vm_size.check_cpus(16)  # another organization orders only the sizes sold


@pytest.mark.parametrize(
    ("name", "vm_class"),
    [
        ("Mac mini M6", "M6"),
        ("Mac mini M6 Pro", "M6"),
        ("Mac Studio M5 Ultra", "M5"),
        ("MacBook Pro M5 Max", "M5"),
        ("MacBook Pro M4 Max", None),
        ("Mac mini", None),
        ("build-host", None),
        (None, None),
    ],
)
def test_the_class_derived_from_a_hardware_name_follows_its_chip(name: str | None, vm_class: str | None) -> None:
    """ADR-1085 D15, D16: the class the hub stores once for a new device; a chip no class names gives none (no new
    VM), never a fallback class."""
    assert vm_size.class_of_name(name) == vm_class


def test_the_hub_reads_the_catalogue_it_ships_a_byte_copy_of() -> None:
    """ADR-1085 D14, D16: no class, size or sentence is a constant of the hub; it reads `vm_packages.json`, a byte copy
    of `contracts/vm/packages.json`."""
    root = Path(__file__).resolve().parents[4]
    shipped = (root / "src" / "agent_hub" / vm_size.CATALOGUE_FILE).read_bytes()
    assert shipped == (root / "contracts" / "vm" / "packages.json").read_bytes()
    document = json.loads(shipped)
    assert set(vm_size.CLASSES) == set(document["classes"])
    assert document["message"] == vm_size.SENTENCE
    assert [name for name, found in document["classes"].items() if found["sold"]] == [vm_size.SOLD]
    assert all(vm_size.CLASS_FORMAT.match(name) for name in vm_size.CLASSES)


def test_exactly_one_class_is_sold_or_the_hub_does_not_start() -> None:
    """Review 1 pass 2 of f82abf6 (ADR-1085 D16): a new class that is not sold needs no code change, a second sold
    class does; a catalogue with none or several sold classes is refused with a clear message."""
    m6, m5 = vm_size.CLASSES["M6"], vm_size.CLASSES["M5"]
    assert vm_size.sold_class({"M6": m6, "M5": m5, "M3": m5}) == "M6"  # another class not sold: no code change
    with pytest.raises(vm_size.CatalogueInvalid, match=r"exactly one class sold, it names 2: M6, M7;"):
        vm_size.sold_class({"M6": m6, "M7": m6})
    with pytest.raises(vm_size.CatalogueInvalid, match=r"it names 0: none;"):
        vm_size.sold_class({"M5": m5})


def test_a_class_name_is_checked_against_the_catalogue() -> None:
    assert (vm_size.is_class("M6"), vm_size.is_class("M5")) == (True, True)
    assert not any(vm_size.is_class(value) for value in ("M4", "m6", "Mac mini M6", "", None, 6))
    # only a stored class that is sold is charged; none and an unknown name are not sold
    assert (vm_size.sold("M6"), vm_size.sold("M5"), vm_size.sold(None), vm_size.sold("M9")) == (
        True,
        False,
        False,
        False,
    )
    assert vm_size.class_sql("d") == "d.vm_class"


def test_old_names_and_the_billed_packages_of_older_vms() -> None:
    assert vm_size.OLD_NAMES == {"standard": 4, "large": 8, "xlarge": 12}
    assert vm_size.CLASSES["M5"].legacy_names == {"standard": 4, "large": 8, "xlarge": 16}
    assert vm_size.HISTORY_CAPACITY["xlarge"] == (16, 32768, 200)
    # an older VM with more RAM than twice its cores counts the RAM in whole packages
    assert vm_size.packages(4, 8193) == 5
    assert vm_size.packages(2, 1024) == 2
    assert vm_size.packages(16, 49152) == 16  # the largest size of M5 is its cores
    assert [vm_size.disk_gib(cpus) for cpus in (1, 4, 12)] == [15, 60, 180]


BUDGET = 28_672
"""The VM memory budget a Mac mini M6 reports today (28 GiB)."""


@pytest.mark.parametrize("cpus", [1, 2, 4, 8])
def test_the_smaller_sizes_keep_two_gib_per_core_also_with_a_budget(cpus: int) -> None:
    for vm_class in ("M6", "M5"):
        assert vm_size.memory_mib(cpus, vm_class, BUDGET) == 2048 * cpus


def test_twelve_cores_of_m6_get_all_the_vm_memory_of_the_device() -> None:
    """Owner decision of 2026-12-14 ("wer 12 Kerne kauft bekommt allen RAM"): 12 cores on M6 get the device's VM
    memory budget, still 12 packages and 180 GiB disk; M5 gives its 16 cores the fixed 48 GiB of its table; without a
    known budget the per-core RAM is the least the device promises."""
    assert vm_size.memory_mib(12, "M6", BUDGET) == BUDGET
    assert vm_size.memory_mib(12, "M6") == 24_576
    assert vm_size.memory_mib(16, "M5", 500_000) == 49_152
    assert vm_size.packages(12, BUDGET) == 12  # the price stays 12 packages
    assert vm_size.disk_gib(12) == 180
    assert (vm_size.takes_budget(12, "M6"), vm_size.takes_budget(8, "M6"), vm_size.takes_budget(16, "M5")) == (
        True,
        False,
        False,
    )
    assert (vm_size.top_size_takes_budget("M6"), vm_size.top_size_takes_budget("M5")) == (True, False)
