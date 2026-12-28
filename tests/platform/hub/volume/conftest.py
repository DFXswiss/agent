"""The scenes at a volume like production's: in a measuring run of the response times every overrun their report
names fails the test at its end (`overrun.judge`, ADR-3753); in every other run it is only reported."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.platform.hub.volume import overrun


@pytest.fixture(autouse=True)
def overruns_judged() -> Iterator[None]:
    """Start each test without an overrun of an earlier one, and judge its own after it."""
    overrun.FOUND.clear()
    yield
    overrun.judge()
