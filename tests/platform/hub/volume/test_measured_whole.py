"""The volume test fails when the hub's own measurement fails (`measured_whole` in `test_hub_calls_at_volume.py`):
`agent_hub.http.timing` catches its exceptions and only counts them (`Timings.failures`), so a request or statement
could otherwise go unmeasured and read as fast. This checks the assertion without a scene, a database or the marker
`volume`, so it runs in the hub suite."""

from __future__ import annotations

import pytest

from agent_hub.http import timing
from tests.platform.hub.volume.test_hub_calls_at_volume import Bench, Call, Cell, measured_whole


def test_a_failed_measurement_fails_the_cell_and_names_the_call() -> None:
    failed = timing.Snapshot(routes=(), statements=(), failures=2)
    with pytest.raises(AssertionError, match=r"^GET /v1/me/host: the hub's measurement failed 2 times"):
        Cell().add(Call("V27", "GET", "/v1/me/host", Bench.host), failed)


def test_a_failed_measurement_fails_the_baseline_and_a_whole_one_passes() -> None:
    with pytest.raises(AssertionError, match=r"^the machine baseline: the hub's measurement failed 1 times"):
        measured_whole(timing.Snapshot(routes=(), statements=(), failures=1), "the machine baseline")
    measured_whole(timing.Snapshot(routes=(), statements=(), failures=0), "the machine baseline")
