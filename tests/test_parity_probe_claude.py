"""Parity probe of the pull request path: one pure helper and its two tests, used by nothing else."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.no_pg


def clamp(value: int, low: int, high: int) -> int:
    """Return `value` limited to the closed range from `low` to `high`."""
    if low > high:
        raise ValueError(f"low {low} is above high {high}")
    return max(low, min(value, high))


@pytest.mark.parametrize(
    ("value", "expected"),
    [(-1, 0), (0, 0), (5, 5), (10, 10), (11, 10)],
)
def test_clamp_limits_a_value_to_the_range(value: int, expected: int) -> None:
    assert clamp(value, 0, 10) == expected


def test_clamp_refuses_an_empty_range() -> None:
    with pytest.raises(ValueError, match="low 2 is above high 1"):
        clamp(0, 2, 1)
