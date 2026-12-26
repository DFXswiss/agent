"""The line of the chart: one point per step."""

from __future__ import annotations

from collections.abc import Sequence

from capacity.formula import Sample, device_free, total_free


def points(steps: Sequence[Sequence[Sample]]) -> list[float | None]:
    return [total_free([device_free(sample) for sample in step]) for step in steps]
