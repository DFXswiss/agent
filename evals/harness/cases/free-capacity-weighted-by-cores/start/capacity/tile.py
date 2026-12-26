"""The tile of the start page: the figure of the newest step, rounded, with its colour."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from capacity.formula import Sample, device_free

LOW = 20


def tile(step: Sequence[Sample]) -> dict[str, Any]:
    free = 100.0
    for sample in step:
        share = device_free(sample)
        if share is None:
            return {"percent": None, "low": False}
        free *= share
    if not step:
        return {"percent": None, "low": False}
    return {"percent": round(free), "low": free < LOW}
