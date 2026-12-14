"""The one catalogue of the VM packages `contracts/vm/packages.json` (rule E-84, ADR-1085 D2, D3, D14; the device
classes of the owner decision of 2026-12-14): the bounds 1 to 12, per class the RAM and disk per core and whether it
is sold, the code and sentence of `vm_size_invalid`; the same as the hub's copy (`agent_hub.vm_size`), as the contract
types `vm_cpus` and `vm_class` and as the closed error lists."""

from __future__ import annotations

import pytest

from agent_hub import vm_size
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

CATALOGUE = CONTRACTS / "vm" / "packages.json"
KEYS = {"description", "cores_min", "cores_max", "classes", "error_code", "message"}


def test_the_catalogue_names_the_bounds_and_the_two_classes() -> None:
    document = load_json(CATALOGUE)
    assert set(document) == KEYS
    assert "$schema" not in document  # a data file, no schema (test_ctr02.test_data_files_are_not_schemas)
    assert (document["cores_min"], document["cores_max"]) == (1, 12)
    assert document["classes"] == {
        # owner decision of 2026-12-14: whoever buys 12 cores of M6 gets all the VM memory of the device
        "M6": {
            "memory_mib_per_core": 2048,
            "disk_gib_per_core": 15,
            "sold": True,
            "interim": False,
            "top_size_memory": "device_budget",
        },
        # owner decision of 2026-12-14: the interim ratio of M5 is that of M6, also for 12 cores
        "M5": {
            "memory_mib_per_core": 2048,
            "disk_gib_per_core": 15,
            "sold": False,
            "interim": True,
            "top_size_memory": "per_core",
        },
    }
    # only M6 is sold; the fixed sentence names its RAM (2 GiB per core up to 11, all the device's VM memory at 12)
    assert [name for name, item in document["classes"].items() if item["sold"]] == [vm_size.SOLD]
    assert "1/2, 2/4" in document["message"]
    assert "11/22 (cores/GiB), and 12 cores get all the VM memory of the device." in document["message"]
    assert "12/24" not in document["message"]


def test_the_hub_keeps_the_same_catalogue_and_sentence() -> None:
    document = load_json(CATALOGUE)
    assert (document["cores_min"], document["cores_max"]) == (vm_size.MIN_CPUS, vm_size.MAX_CPUS)
    found = {
        name: (
            item["memory_mib_per_core"],
            item["disk_gib_per_core"],
            item["sold"],
            item["interim"],
            item["top_size_memory"],
        )
        for name, item in document["classes"].items()
    }
    kept = {
        name: (item.memory_mib_per_core, item.disk_gib_per_core, item.sold, item.interim, item.top_size_memory)
        for name, item in vm_size.CLASSES.items()
    }
    assert found == kept
    assert document["message"] == vm_size.SENTENCE
    assert document["error_code"] == "vm_size_invalid"


@pytest.mark.parametrize(
    ("vm_class", "cpus", "memory", "disk"),
    [
        ("M6", 1, 2048, 15),
        ("M6", 4, 8192, 60),
        ("M6", 12, 24576, 180),
        ("M5", 1, 2048, 15),
        ("M5", 4, 8192, 60),
        ("M5", 12, 24576, 180),
    ],
)
def test_ram_and_disk_follow_the_cores_per_class(vm_class: str, cpus: int, memory: int, disk: int) -> None:
    item = load_json(CATALOGUE)["classes"][vm_class]
    assert (item["memory_mib_per_core"] * cpus, item["disk_gib_per_core"] * cpus) == (memory, disk)
    assert (vm_size.memory_mib(cpus, vm_class), vm_size.disk_gib(cpus, vm_class)) == (memory, disk)
    assert (cpus, memory, disk) in vm_size.catalogue(vm_class)


def test_the_contracts_take_exactly_the_catalogue(contracts: Contracts) -> None:
    document = load_json(CATALOGUE)
    common = contracts.schemas["common.json"]["$defs"]
    assert (common["vm_cpus"]["minimum"], common["vm_cpus"]["maximum"]) == (
        document["cores_min"],
        document["cores_max"],
    )
    assert common["vm_class"]["enum"] == list(document["classes"])
    codes = {row["code"] for row in load_json(CONTRACTS / "enums" / "error-codes.json")["codes"]}
    assert document["error_code"] in codes
    assert document["error_code"] in load_json(CONTRACTS / "enums" / "operation-error-codes.json")["codes"]
