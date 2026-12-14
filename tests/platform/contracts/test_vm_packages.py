"""The one catalogue of the VM packages `contracts/vm/packages.json` (rule E-83, ADR-1085 D2, D3, D14): exactly the
twelve sizes of 1 core, 2 GiB RAM and 15 GiB disk per package, the code and sentence of `vm_size_invalid`, the same as
the hub's copy (`agent_hub.vm_size`), as the contract type `vm_cpus` and as the closed error lists."""

from __future__ import annotations

from agent_hub import vm_size
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

CATALOGUE = CONTRACTS / "vm" / "packages.json"
KEYS = {
    "description",
    "cores_min",
    "cores_max",
    "memory_mib_per_core",
    "disk_gib_per_core",
    "error_code",
    "message",
    "packages",
}


def test_the_catalogue_holds_exactly_the_twelve_packages() -> None:
    document = load_json(CATALOGUE)
    assert set(document) == KEYS
    assert "$schema" not in document  # a data file, no schema (test_ctr02.test_data_files_are_not_schemas)
    assert (document["cores_min"], document["cores_max"]) == (1, 12)
    assert (document["memory_mib_per_core"], document["disk_gib_per_core"]) == (2048, 15)
    per_core = (document["memory_mib_per_core"], document["disk_gib_per_core"])
    assert document["packages"] == [
        {"cpus": cpus, "memory_mib": per_core[0] * cpus, "disk_gib": per_core[1] * cpus}
        for cpus in range(document["cores_min"], document["cores_max"] + 1)
    ]


def test_the_hub_keeps_the_same_catalogue_and_sentence() -> None:
    document = load_json(CATALOGUE)
    found = tuple((item["cpus"], item["memory_mib"], item["disk_gib"]) for item in document["packages"])
    assert found == vm_size.CATALOGUE
    assert (document["cores_min"], document["cores_max"]) == (vm_size.MIN_CPUS, vm_size.MAX_CPUS)
    assert (document["memory_mib_per_core"], document["disk_gib_per_core"]) == (
        vm_size.MIB_PER_CPU,
        vm_size.DISK_GIB_PER_CPU,
    )
    assert document["message"] == vm_size.SENTENCE


def test_the_contracts_take_exactly_the_catalogue(contracts: Contracts) -> None:
    document = load_json(CATALOGUE)
    schema = contracts.schemas["common.json"]["$defs"]["vm_cpus"]
    assert (schema["minimum"], schema["maximum"]) == (document["cores_min"], document["cores_max"])
    codes = {row["code"] for row in load_json(CONTRACTS / "enums" / "error-codes.json")["codes"]}
    assert document["error_code"] in codes
    assert document["error_code"] in load_json(CONTRACTS / "enums" / "operation-error-codes.json")["codes"]
