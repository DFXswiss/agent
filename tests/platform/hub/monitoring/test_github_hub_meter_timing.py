"""E-87 / ADR-1191 for the job `github_budgets.hub_meter` (ADR-1914 section 2a): every pass - the hub's own clients'
figures and holds written into the hour, the changes of the limit and the defects of the holds, with the statements of
the fold, in one transaction - holds the bound of 100 ms at a volume above production's.

The tables a pass writes are seeded and quieted first at the volume of `github_capacity_volume`:
`hub.github_budget_hour` (a year of hours of `BUDGETS` identities), `hub.github_call_hour` (the breakdown) and
`hub.audit` (`AUDIT_ROWS` rows; the holds' audit rows read the chain's head). Then the job runs `RUNS` passes, each
with `HUB_IDENTITIES` installations in both resources, counted requests, `HUB_LABELS` endpoints and holds in every lane
(each hold an audit row and a counter row); each whole pass - one transaction - is measured, and its statements by the
suite's guard. The bound is asserted for every single pass; the figures are printed (`pytest -s`).

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import gc
import time

import httpx
import pytest

from agent_hub import github_calls
from agent_hub.github_budgets import hub_meter, jobs
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_capacity import sent

HUB_IDENTITIES = 4
"""The hub's own installations a pass writes (ADR-1914 section 2a): the reader's, the DFX App's and two more."""

HUB_LABELS = 100
"""The callers and endpoints one identity's requests name in one pass, above what the hub's jobs send in ten seconds:
together four times `hub_meter.CALLS_PER_PASS`, so every pass writes as many rows as one may."""


def _asked(calls: github_calls.Calls, identity: str) -> None:
    """One request of `identity` for each of `HUB_LABELS` endpoints, for the breakdown (ADR-1914 addendum)."""
    for number in range(HUB_LABELS):
        path = "/repos/o/n/" + "/".join(["pulls", *("x" for _ in range(number))])
        request = httpx.Request("GET", f"https://api.github.test{path}", extensions=github_calls.identified(identity))
        calls.count(github_calls.READER, request, "ok")


def _hub_meter_passes(watch: Watch) -> list[float]:
    """`RUNS` passes of the job `github_budgets.hub_meter` (review finding 1), each timed as a whole."""
    reset = int(watch.now().timestamp()) + 1800
    seconds: list[float] = []
    for run in range(volume.RUNS):
        calls = github_calls.Calls()
        meter = hub_meter.Meter(calls, wall=lambda: watch.now().timestamp())  # so each reading is of a live window
        for number in range(1, HUB_IDENTITIES + 1):
            identity = f"installation:{number}"
            _asked(calls, identity)
            for resource in ("core", "graphql"):
                for lane in ("read", "write"):
                    remaining = 4000 - run
                    sent(calls, identity, resource, lane)  # S0 counts the request, the meter takes it from there
                    meter.reading(identity, resource, limit=5000, remaining=remaining, reset=reset)
                    meter.held(identity, resource, lane=lane, seconds=30 + run)
                meter.held(identity, resource, lane="background", seconds=5)
        begun = time.perf_counter()
        assert jobs.flush_hub_meter(watch.hub, meter) == HUB_IDENTITIES * 2
        seconds.append(time.perf_counter() - begun)
    return seconds


@pytest.mark.timing
def test_every_hub_meter_pass_holds_the_bound(watch: Watch, migrated_db: HubDatabase) -> None:
    volume.seed(watch, migrated_db, volume.HOUR_TABLE, volume.CALL_TABLE, volume.AUDIT_TABLE)
    gc.collect()  # the garbage of the seeding, noise the job does not cause (as `autofix/test_autofix_timing.py`)
    passes = _hub_meter_passes(watch)
    volume.figures("job github_budgets.hub_meter", passes)
    over = volume.over(passes)
    assert not over, f"github_budgets.hub_meter: {len(over)} passes over 100 ms: {over}"
