"""The size of a VM in the agent tool (owner rule of 2026-12-14, `agent_platform.vmsize`): packages of 1 CPU core,
2 GiB RAM and 15 GiB disk, N = 1 to 12; the 12 sizes are taken, everything else is `vm_size_invalid` with the fixed
sentence and one reason; old size names only as history."""

from __future__ import annotations

import pytest

from agent_platform import vmsize
from agent_platform.errors import CODES, PlatformError

SENTENCE = (
    "A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12, "
    "7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB)."
)


def refusal(value: object, memory: object = None) -> dict[str, object]:
    def check() -> None:
        vmsize.memory_of(vmsize.cpus_of(value), memory)

    with pytest.raises(PlatformError) as caught:
        check()
    assert caught.value.code == "vm_size_invalid"
    shown = caught.value.to_json()
    assert str(shown["message"]).startswith(SENTENCE + " ")
    assert str(shown["next"]).startswith(SENTENCE)
    return dict(caught.value.fields)


def test_the_sentence_and_the_code() -> None:
    assert vmsize.SENTENCE == SENTENCE
    assert "vm_size_invalid" in CODES


@pytest.mark.parametrize("cpus", range(1, 13))
def test_the_twelve_sizes(cpus: int) -> None:
    assert vmsize.cpus_of(cpus) == cpus
    assert vmsize.cpus_of(str(cpus)) == cpus
    assert vmsize.memory_of(cpus, None) == 2048 * cpus
    assert vmsize.memory_of(cpus, 2 * cpus) == 2048 * cpus
    assert vmsize.memory_of(cpus, f"{2 * cpus}GiB") == 2048 * cpus
    # the disk comes free with the cores like the RAM: 15 GiB per core (owner decision of 2026-12-14)
    assert vmsize.disk_gib(cpus) == 15 * cpus
    assert vmsize.disk_of(cpus, None) == 15 * cpus
    assert vmsize.disk_of(cpus, 15 * cpus) == 15 * cpus
    assert vmsize.disk_of(cpus, f"{15 * cpus}GiB") == 15 * cpus
    assert cpus in vmsize.ALLOWED


@pytest.mark.parametrize(("cpus", "disk"), [(4, 50), (8, "100GiB"), (12, 200), (1, 16), (2, "x")])
def test_a_disk_that_is_not_15_gib_per_core(cpus: int, disk: object) -> None:
    with pytest.raises(PlatformError) as caught:
        vmsize.disk_of(cpus, disk)
    assert caught.value.fields == {
        "reason": f"disk {disk} is not 15 GiB per core",
        "message": f"{SENTENCE} disk {disk} is not 15 GiB per core",
    }


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "cores missing"),
        ("", "cores missing"),
        (0, "cores out of range: 0"),
        (13, "cores out of range: 13"),
        ("13", "cores out of range: 13"),
        (-4, "cores out of range: -4"),
        (True, "cores out of range: true"),
        (4.0, "cores out of range: 4.0"),
        ("four", "cores out of range: four"),
        ("standard", "size names are gone: standard"),
        ("Large", "size names are gone: Large"),
        ("xlarge", "size names are gone: xlarge"),
        ("session", "size names are gone: session"),
    ],
)
def test_a_refused_size(value: object, reason: str) -> None:
    fields = refusal(value)
    assert fields == {"reason": reason, "message": f"{SENTENCE} {reason}"}


@pytest.mark.parametrize(("cpus", "memory"), [(4, 4), (4, "16GiB"), (1, 1), (12, 25), (2, "x")])
def test_a_ram_that_is_not_twice_the_cores(cpus: int, memory: object) -> None:
    assert refusal(cpus, memory)["reason"] == f"RAM {memory} is not twice the cores"


def test_records_name_their_cores_or_their_old_size() -> None:
    assert vmsize.size_label({"cpus": 6, "memory_mib": 12288}) == "6 cores / 12 GiB"
    assert vmsize.size_label({"cpus": 3}) == "3 cores / 6 GiB"
    assert vmsize.size_label({"size": "large"}) == "large"
    assert vmsize.size_label({}) is None
    assert vmsize.cpus_of_record({"cpus": 7}) == 7
    assert [vmsize.cpus_of_record({"size": name}) for name in ("standard", "large", "xlarge")] == [4, 8, 12]
    assert vmsize.cpus_of_record({"size": "huge"}) is None
