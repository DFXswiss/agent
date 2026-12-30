"""Standalone unit tests for the pull request parity probe."""

import pytest

pytestmark = pytest.mark.no_pg


def _nonnegative_difference(total: int, used: int) -> int:
    return max(0, total - used)


def test_nonnegative_difference_returns_remaining_amount() -> None:
    assert _nonnegative_difference(9, 4) == 5


def test_nonnegative_difference_floors_at_zero() -> None:
    assert _nonnegative_difference(4, 9) == 0
    assert _nonnegative_difference(4, 4) == 0
