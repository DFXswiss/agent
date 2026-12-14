"""The size of a VM in the agent tool (owner rules of 2026-12-14, `agent_platform.vmsize`) against the package
catalogue `contracts/vm/packages.json`, the single source: its bounds, memory and disk per core, error code and
sentence are the tool's; every size of the catalogue is taken, everything else is `vm_size_invalid` with the sentence
and one reason; old size names only as history. No size is typed here: they all come from the catalogue."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_platform import vmsize
from agent_platform.errors import CODES, PlatformError

CATALOGUE: dict[str, Any] = json.loads(
    (Path(__file__).resolve().parents[3] / "contracts" / "vm" / "packages.json").read_text(encoding="utf-8")
)
LOW, HIGH = int(CATALOGUE["cores_min"]), int(CATALOGUE["cores_max"])
SIZES = range(LOW, HIGH + 1)
MIB = int(CATALOGUE["memory_mib_per_core"])
GIB = MIB // 1024
DISK = int(CATALOGUE["disk_gib_per_core"])
SENTENCE = str(CATALOGUE["message"])


def refusal(value: object, memory: object = None) -> dict[str, object]:
    def check() -> None:
        vmsize.memory_of(vmsize.cpus_of(value), memory)

    with pytest.raises(PlatformError) as caught:
        check()
    assert caught.value.code == CATALOGUE["error_code"]
    assert str(caught.value.to_json()["message"]).startswith(SENTENCE + " ")
    return dict(caught.value.fields)


def test_the_tool_is_the_catalogue() -> None:
    assert (vmsize.MIN_CPUS, vmsize.MAX_CPUS) == (LOW, HIGH)
    expected = (MIB, DISK, CATALOGUE["error_code"])
    assert expected == (vmsize.MIB_PER_CPU, vmsize.DISK_GIB_PER_CPU, vmsize.CODE)
    assert vmsize.SENTENCE == SENTENCE
    assert tuple(SIZES) == vmsize.ALLOWED
    assert vmsize.CODE in CODES


@pytest.mark.parametrize("cpus", SIZES)
def test_every_size_of_the_catalogue(cpus: int) -> None:
    assert vmsize.cpus_of(cpus) == cpus
    assert vmsize.cpus_of(str(cpus)) == cpus
    assert vmsize.memory_of(cpus, None) == MIB * cpus
    assert vmsize.memory_of(cpus, GIB * cpus) == MIB * cpus
    assert vmsize.memory_of(cpus, f"{GIB * cpus}GiB") == MIB * cpus
    # the disk comes free with the cores like the RAM (owner decision of 2026-12-14)
    assert vmsize.disk_gib(cpus) == DISK * cpus
    assert vmsize.disk_of(cpus, None) == DISK * cpus
    assert vmsize.disk_of(cpus, DISK * cpus) == DISK * cpus
    assert vmsize.disk_of(cpus, f"{DISK * cpus}GiB") == DISK * cpus


@pytest.mark.parametrize(
    ("cpus", "disk"), [(LOW, DISK * LOW + 1), (HIGH, DISK * HIGH - 1), (HIGH, f"{DISK * LOW}GiB"), (LOW, "x")]
)
def test_a_disk_that_is_not_the_disk_per_core(cpus: int, disk: object) -> None:
    with pytest.raises(PlatformError) as caught:
        vmsize.disk_of(cpus, disk)
    reason = f"disk {disk} is not {DISK} GiB per core"
    assert caught.value.fields == {"reason": reason, "message": f"{SENTENCE} {reason}"}


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "cores missing"),
        ("", "cores missing"),
        (LOW - 1, f"cores out of range: {LOW - 1}"),
        (HIGH + 1, f"cores out of range: {HIGH + 1}"),
        (str(HIGH + 1), f"cores out of range: {HIGH + 1}"),
        (-4, "cores out of range: -4"),
        (True, "cores out of range: true"),
        (float(LOW), f"cores out of range: {float(LOW)}"),
        ("four", "cores out of range: four"),
        ("standard", "size names are gone: standard"),
        ("Large", "size names are gone: Large"),
        ("xlarge", "size names are gone: xlarge"),
        ("session", "size names are gone: session"),
    ],
)
def test_a_refused_size(value: object, reason: str) -> None:
    assert refusal(value) == {"reason": reason, "message": f"{SENTENCE} {reason}"}


@pytest.mark.parametrize(
    ("cpus", "memory"), [(LOW, GIB * LOW + 1), (HIGH, f"{GIB * HIGH - 1}GiB"), (HIGH, LOW), (LOW, "x")]
)
def test_a_ram_that_is_not_twice_the_cores(cpus: int, memory: object) -> None:
    assert refusal(cpus, memory)["reason"] == f"RAM {memory} is not twice the cores"


def test_records_name_their_cores_or_their_old_size() -> None:
    assert vmsize.size_label({"cpus": HIGH, "memory_mib": MIB * HIGH}) == f"{HIGH} cores / {GIB * HIGH} GiB"
    assert vmsize.size_label({"cpus": LOW}) == f"{LOW} cores / {GIB * LOW} GiB"
    assert vmsize.size_label({"size": "large"}) == "large"
    assert vmsize.size_label({}) is None
    assert vmsize.cpus_of_record({"cpus": HIGH}) == HIGH
    # ADR-1085 D4: the old names in cores, history only
    assert [vmsize.cpus_of_record({"size": name}) for name in ("standard", "large", "xlarge")] == [4, 8, HIGH]
    assert vmsize.cpus_of_record({"size": "huge"}) is None
