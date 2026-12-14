"""U-HUB-core (VM packages): the twelve sizes of a Lima VM, their derived values and the refusal `vm_size_invalid`
with its fixed sentence and reason (13-work-vm.md section 2, `agent_hub.vm_size`)."""

from __future__ import annotations

import pytest

from agent_hub import vm_size


def test_the_catalogue_holds_exactly_the_twelve_sizes() -> None:
    assert vm_size.CATALOGUE == (
        (1, 2048, 15),
        (2, 4096, 30),
        (3, 6144, 45),
        (4, 8192, 60),
        (5, 10240, 75),
        (6, 12288, 90),
        (7, 14336, 105),
        (8, 16384, 120),
        (9, 18432, 135),
        (10, 20480, 150),
        (11, 22528, 165),
        (12, 24576, 180),
    )


@pytest.mark.parametrize("cpus", list(range(1, 13)))
def test_every_package_size_is_accepted(cpus: int) -> None:
    assert vm_size.check_cpus(cpus) == cpus
    assert vm_size.memory_mib(cpus) == 2 * 1024 * cpus
    assert vm_size.packages(cpus, vm_size.memory_mib(cpus)) == cpus


@pytest.mark.parametrize(
    ("value", "code", "reason"),
    [
        (None, "cores_missing", "cores missing"),
        (0, "cores_out_of_range", "cores out of range: 0"),
        (13, "cores_out_of_range", "cores out of range: 13"),
        (-1, "cores_out_of_range", "cores out of range: -1"),
        (4.0, "cores_out_of_range", "cores out of range: 4.0"),
        (True, "cores_out_of_range", "cores out of range: True"),
        ([4], "cores_out_of_range", "cores out of range: [4]"),
        ("standard", "size_name", "size names are gone: standard"),
        ("large", "size_name", "size names are gone: large"),
        ("xlarge", "size_name", "size names are gone: xlarge"),
        ("session", "size_name", "size names are gone: session"),
        ("4", "cores_out_of_range", "cores out of range: 4"),
        ("huge", "cores_out_of_range", "cores out of range: huge"),
    ],
)
def test_every_other_size_is_refused_with_the_fixed_sentence(value: object, code: str, reason: str) -> None:
    with pytest.raises(vm_size.VmSizeInvalid) as raised:
        vm_size.check_cpus(value)
    assert (raised.value.code, raised.value.reason) == (code, reason)
    assert str(raised.value) == f"{vm_size.SENTENCE} {reason}"
    assert str(raised.value).startswith("A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB:")
    error = vm_size.invalid(raised.value, "/cpus")
    assert (error.code, error.status, error.detail) == ("vm_size_invalid", 400, {"pointers": ["/cpus"], "reason": code})


def test_a_long_value_is_cut_in_the_reason() -> None:
    with pytest.raises(vm_size.VmSizeInvalid) as raised:
        vm_size.check_cpus("x" * 100)
    assert raised.value.reason == "cores out of range: " + "x" * 32


def test_old_names_and_the_billed_packages_of_older_vms() -> None:
    assert vm_size.OLD_NAMES == {"standard": 4, "large": 8, "xlarge": 12}
    assert vm_size.HISTORY_CAPACITY["xlarge"] == (16, 32768, 200)
    # an older VM with more RAM than twice its cores counts the RAM in whole packages
    assert vm_size.packages(4, 8193) == 5
    assert vm_size.packages(2, 1024) == 2
    assert [vm_size.disk_gib(cpus) for cpus in (1, 4, 12)] == [15, 60, 180]
