"""The tile of the start page: the figure of the newest step, rounded, with its colour."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from capacity.formula import Sample, total_free

LOW = 20


def tile(step: Sequence[Sample]) -> dict[str, Any]:
    free = total_free(step)
    if free is None:
        return {"percent": None, "low": False}
    return {"percent": round(free), "low": free < LOW}
