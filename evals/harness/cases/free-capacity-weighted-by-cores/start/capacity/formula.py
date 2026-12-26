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


def total_free(values: Sequence[float | None]) -> float | None:
    """The free capacity in percent of the devices of a step; None without one or when one has no figure."""
    if not values or any(value is None for value in values):
        return None
    return 100 * math.prod(value for value in values if value is not None)
