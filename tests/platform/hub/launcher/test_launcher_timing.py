"""U-HUB-launcher (timing, ADR-2020 section 4, ML-03, rule E-87, ADR-1191): the three routes of the minimal VM launcher
answer each call within the maximum in the hub's process, on a real PostgreSQL, at the volume of
`tests/platform/hub/launcher/timing.py`, and so does each of their statements and one batch of the job
`launcher.expire` (the calls, the volume and the figures: `timing.py`, docs/platform/hub-call-inventory.md)."""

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
def test_every_launcher_route_and_statement_stays_below_the_maximum(
    bench: Bench, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # restored after the test; `Run.calls` raises them for the measured client
        monkeypatch.setitem(limits.PER_MINUTE, kind, limits.PER_MINUTE[kind])
    seconds = timing.seed(owner, bench.device.id, bench.hub.clock())
    print(f"seeded in {seconds:.1f} s")
    quiet(migrated_db, *timing.SEEDED)
    run = timing.Run(bench.hub, bench.device.id, bench.client)
    calls = run.calls()
    statements = run.statements()
    for line in timing.lines(calls):
        print("ms max/p99/median", line)
    for line in timing.statement_lines(statements):
        print("ms statement", line)
    assert not any(timing.over(calls).values()), {name: found for name, found in timing.over(calls).items() if found}
    slow = {name: found for name, found in timing.over(statements).items() if found}
    assert not slow, slow
