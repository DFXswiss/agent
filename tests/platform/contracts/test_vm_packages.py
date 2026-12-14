"""The one catalogue of the VM packages `contracts/vm/packages.json` (rule E-83, ADR-1085 D3, D14): exactly the twelve
sizes of 1 core, 2 GiB RAM and 15 GiB disk per package, the sentence of `vm_size_invalid`, the same as the hub's copy
(`agent_hub.vm_size`) and as the contract type `vm_cpus`."""

from __future__ import annotations

from agent_hub import vm_size
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

CATALOGUE = CONTRACTS / "vm" / "packages.json"


def test_the_catalogue_holds_exactly_the_twelve_packages() -> None:
    document = load_json(CATALOGUE)
    assert set(document) == {"description", "sentence", "packages"}
    assert "$schema" not in document  # a data file, no schema (test_ctr02.test_data_files_are_not_schemas)
    assert document["packages"] == [
        {"cpus": cpus, "memory_mib": 2048 * cpus, "disk_gib": 15 * cpus} for cpus in range(1, 13)
    ]


def test_the_hub_keeps_the_same_catalogue_and_sentence() -> None:
    document = load_json(CATALOGUE)
    found = tuple((item["cpus"], item["memory_mib"], item["disk_gib"]) for item in document["packages"])
    assert found == vm_size.CATALOGUE
    assert document["sentence"] == vm_size.SENTENCE


def test_the_contract_type_takes_exactly_the_catalogue(contracts: Contracts) -> None:
    schema = contracts.schemas["common.json"]["$defs"]["vm_cpus"]
    cpus = [item["cpus"] for item in load_json(CATALOGUE)["packages"]]
    assert (schema["minimum"], schema["maximum"]) == (min(cpus), max(cpus))
