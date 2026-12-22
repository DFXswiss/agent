"""The time of the counts of the hub's starts (`agent_hub.health.restarts`, task 01a29f27), marked `timing`:
`GET /v1/platform/fleet` (`hub_starts`) and `agent_hub.prom` count the starts from the memory of the process, so every
single count, with the most starts the hub keeps (`WINDOW_LIMIT`), stays far within the hub's budget of 100 ms
(`agent_hub.http.timing.BUDGET_SECONDS`, ADR-1191). It runs in the job `timing` of `platform-runner.yml`, one test at a
time with its call untraced (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from agent_hub.health import restarts
from agent_hub.http import timing

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
ROUNDS = 100
"""Counts measured; every single one is judged, not their mean."""


@pytest.mark.timing
def test_every_single_count_stays_within_the_budget() -> None:
    state = restarts.State(
        starts=tuple((NOW - timedelta(seconds=60 * index), False) for index in range(restarts.WINDOW_LIMIT)),
        events={"max": 1, "oom": 1, "oom_kill": 1},
        started=True,
    )
    slowest = 0.0
    for _ in range(ROUNDS):
        begun = time.perf_counter()
        served = state.served(NOW)
        restarts.prom_lines(state, NOW)
        slowest = max(slowest, time.perf_counter() - begun)
    assert served is not None
    assert served["starts_24h"] == restarts.WINDOW_LIMIT
    assert slowest < timing.BUDGET_SECONDS, f"slowest count {slowest * 1000:.1f} ms"
