"""U-HUB-launcher (timing, ADR-2020 section 4, ML-03, rule E-87, ADR-1191 section 3): no route of the minimal VM
launcher and no pass of the job `launcher.expire` waits for the global audit lock. While another transaction holds it,
every call answers within the maximum at the hub and every pass ends within the maximum; the rows that could not be
appended wait in `hub.audit_read_wait` and are all appended once the lock is free
(`tests/platform/hub/launcher/timing.py`, `LockedRun`; the figures: docs/platform/hub-call-inventory.md)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.launcher import timing
from tests.platform.hub.launcher.support import Bench
from tests.platform.hub.quiet import quiet


@pytest.mark.timing
def test_no_launcher_route_and_no_pass_of_the_job_waits_for_the_audit_lock(
    bench: Bench, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client; restored afterwards
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    timing.seed(owner, bench.device.id, bench.hub.clock())
    quiet(migrated_db, *timing.SEEDED)
    run = timing.Run(bench.hub, bench.device.id, bench.client)
    measured = timing.LockedRun(run).calls()
    for line in timing.lines(measured):
        print("ms max/p99/median", line)
    slow = {name: found for name, found in timing.over(measured).items() if found}
    assert not slow, slow
