"""The one catalogue of the VM sizes `contracts/vm/packages.json` (rule E-84, ADR-1085 D2, D3, D14, D15, D16): one
size table per device class with whether it is sold and handed out several times over, its chips and the former size
names of its CI files, the code and sentence of `vm_size_invalid`; the same as the hub's copy (`agent_hub.vm_size`), as
the contract types `vm_cpus` and `vm_class` and as the closed error lists."""

from __future__ import annotations

import re
from typing import Any

import pytest

from agent_hub import vm_size
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

CATALOGUE = CONTRACTS / "vm" / "packages.json"
KEYS = {"description", "classes", "work_vm", "error_code", "message"}
CLASS_KEYS = {"sold", "overcommit", "chips", "sizes", "run_disk_gib", "legacy_names"}


def test_the_catalogue_names_the_size_table_of_each_class() -> None:
    document = load_json(CATALOGUE)
    assert set(document) == KEYS
    assert "$schema" not in document  # a data file, no schema (test_ctr02.test_data_files_are_not_schemas)
    assert all(set(item) == CLASS_KEYS for item in document["classes"].values())
    # owner decisions of 2026-12-14: M6 is sold and never handed out more than once; 12 cores get all the VM memory
    assert document["classes"]["M6"] == {
        "sold": True,
        "overcommit": False,
        "chips": ["M6"],
        "sizes": [
            {"cpus": 1, "memory_mib": 2048, "disk_gib": 15},
            {"cpus": 2, "memory_mib": 4096, "disk_gib": 30},
            {"cpus": 4, "memory_mib": 8192, "disk_gib": 60},
            {"cpus": 8, "memory_mib": 16384, "disk_gib": 120},
            {"cpus": 12, "memory_mib": "device_budget", "disk_gib": 180},
        ],
        # ADR-1085 addendum of 2026-12-22: the VM of every CI check has this disk, whatever its cores
        "run_disk_gib": 15,
        "legacy_names": {"standard": 4, "large": 8, "xlarge": 12},
    }
    # the operator's own devices: never charged, handed out several times over as before the packages
    assert document["classes"]["M5"] == {
        "sold": False,
        "overcommit": True,
        "chips": ["M5"],
        "sizes": [
            # owner decision of 2026-12-19 (#1858): 15 GiB of disk per core, as on M6
            {"cpus": 1, "memory_mib": 2048, "disk_gib": 15},
            {"cpus": 2, "memory_mib": 4096, "disk_gib": 30},
            {"cpus": 4, "memory_mib": 8192, "disk_gib": 60},
            {"cpus": 8, "memory_mib": 16384, "disk_gib": 120},
            {"cpus": 16, "memory_mib": 49152, "disk_gib": 240},
        ],
        "run_disk_gib": 15,
        "legacy_names": {"standard": 4, "large": 8, "xlarge": 16},
    }
    # only M6 is sold; the fixed sentence names the five sizes of M6 with the RAM a VM gets today (24 GiB at 12: all
    # the device's VM memory is not built, ADR-1085 "What stays open", and the sentence promises nothing more)
    assert [name for name, item in document["classes"].items() if item["sold"]] == [vm_size.SOLD]
    assert document["message"].endswith("1/2, 2/4, 4/8, 8/16 or 12/24 (cores/GiB).")
    assert "all the VM memory" not in document["message"]
    # a chip belongs to one class at most, and a former name maps to a size of its class
    chips = [chip for item in document["classes"].values() for chip in item["chips"]]
    assert len(chips) == len(set(chips))
    for item in document["classes"].values():
        assert set(item["legacy_names"].values()) <= {size["cpus"] for size in item["sizes"]}


def test_the_hub_keeps_the_same_catalogue_and_sentence() -> None:
    document = load_json(CATALOGUE)

    def row(size: dict[str, Any]) -> tuple[int, int | None, int]:
        memory = size["memory_mib"]
        return size["cpus"], None if memory == vm_size.DEVICE_BUDGET else memory, size["disk_gib"]

    found = {
        name: (
            item["sold"],
            item["overcommit"],
            tuple(item["chips"]),
            tuple(row(size) for size in item["sizes"]),
            item["legacy_names"],
            item["run_disk_gib"],
        )
        for name, item in document["classes"].items()
    }
    kept = {
        name: (
            item.sold,
            item.overcommit,
            item.chips,
            tuple((size.cpus, size.memory_mib, size.disk_gib) for size in item.sizes),
            dict(item.legacy_names),
            item.run_disk_gib,
        )
        for name, item in vm_size.CLASSES.items()
    }
    assert found == kept
    assert document["message"] == vm_size.SENTENCE
    assert document["error_code"] == "vm_size_invalid"
    assert document["work_vm"] == {"cpus": list(vm_size.WORK_CPUS), "message": vm_size.WORK_SENTENCE}


def test_the_work_vm_view_offers_one_core_and_leaves_the_class_table() -> None:
    """ADR-2054 (owner decision of 2026-12-22, "grössere arbeits vm dürfen gar nicht angeboten werden"): the work-VM
    view offers exactly 1 core, a size of every class with the RAM and disk of its row, and its sentence names the rule
    and no larger size; the class table, which this rule does not touch, keeps its rows."""
    document = load_json(CATALOGUE)
    assert document["work_vm"]["cpus"] == [1]
    message = document["work_vm"]["message"]
    assert "exactly 1 CPU core, 2 GiB RAM and 15 GiB disk" in message
    assert "KONZEPT E-97" in message
    assert "ADR-2054" in message
    for item in document["classes"].values():
        assert item["sizes"][0] == {"cpus": 1, "memory_mib": 2048, "disk_gib": 15}
    assert vm_size.SIZES == (1, 2, 4, 8, 12)
    assert not re.search(r"\b(?:2|4|8|12|16)(?: CPU)? cores?\b|\b1, 2\b", message)


@pytest.mark.parametrize("vm_class", ["M6", "M5"])
def test_ram_and_disk_follow_the_table_per_class(vm_class: str) -> None:
    for size in load_json(CATALOGUE)["classes"][vm_class]["sizes"]:
        memory = size["memory_mib"] if isinstance(size["memory_mib"], int) else 2048 * size["cpus"]
        assert (vm_size.memory_mib(size["cpus"], vm_class), vm_size.disk_gib(size["cpus"], vm_class)) == (
            memory,
            size["disk_gib"],
        )


def test_the_contracts_take_exactly_the_catalogue(contracts: Contracts) -> None:
    document = load_json(CATALOGUE)
    common = contracts.schemas["common.json"]["$defs"]
    every = sorted({size["cpus"] for item in document["classes"].values() for size in item["sizes"]})
    assert common["vm_cpus"]["enum"] == every
    # a class name is checked by its form only (ADR-1085 D16: a new class is an entry of the catalogue, no contract
    # change); every class of the catalogue has that form
    assert "enum" not in common["vm_class"]
    assert common["vm_class"]["pattern"] == vm_size.CLASS_FORMAT.pattern
    assert all(vm_size.CLASS_FORMAT.match(name) for name in document["classes"])
    codes = {row["code"] for row in load_json(CONTRACTS / "enums" / "error-codes.json")["codes"]}
    assert document["error_code"] in codes
    assert document["error_code"] in load_json(CONTRACTS / "enums" / "operation-error-codes.json")["codes"]
