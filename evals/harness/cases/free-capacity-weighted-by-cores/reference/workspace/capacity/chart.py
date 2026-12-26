"""The line of the chart: one point per step."""

from __future__ import annotations

from collections.abc import Sequence

from capacity.formula import Sample, total_free


def points(steps: Sequence[Sequence[Sample]]) -> list[float | None]:
    return [total_free(step) for step in steps]
