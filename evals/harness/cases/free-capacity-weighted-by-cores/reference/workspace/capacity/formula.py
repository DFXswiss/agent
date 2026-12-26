"""The free capacity of the devices."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Sample:
    """One device in one step: its cores and its measured use; None where the device reported nothing."""

    cpus: int | None
    cpu_ratio: float | None
    mem_ratio: float | None


def device_free(sample: Sample) -> float | None:
    """The free share 0..1 of one device."""
    if sample.cpu_ratio is None or sample.mem_ratio is None:
        return None
    return (1 - min(sample.cpu_ratio, 1.0)) * (1 - min(sample.mem_ratio, 1.0))


def total_free(step: Sequence[Sample]) -> float | None:
    """The free capacity in percent of the devices of a step: the average of their free shares weighted by their cores.
    None without a device, or when one has no figure or no known cores. Summed with `math.fsum`, so the order of the
    devices never changes the figure."""
    weighted = []
    for sample in step:
        free = device_free(sample)
        if free is None or sample.cpus is None or sample.cpus <= 0:
            return None
        weighted.append((sample.cpus, free))
    if not weighted:
        return None
    return 100 * math.fsum(cpus * free for cpus, free in weighted) / sum(cpus for cpus, _ in weighted)
