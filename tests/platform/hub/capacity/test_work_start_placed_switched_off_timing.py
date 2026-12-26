"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 3 and 6): the job `workplace.switched_off` (ML-18 of
docs/platform/runner-host-inventory.md, `agent_hub.workplace.jobs`) of a hub whose switch `work_vm_anywhere` went off,
at a volume like production's.

The estate is the one of `test_work_start_timing.py` (`_seeded`) plus the `PLACEMENTS` ended placements of
`test_work_start_placed_timing.py` and `RUNNING` running ones, each on one of the newest closed tickets.

Measured in one pass, each printed and asserted below `BOUND`:

- every step from the begin of its transaction to the end of its `COMMIT`: a job is no call, but it holds the rows it
  takes for its step, and a request for one of them waits as long;
- every statement of a step (`TICKETS`, `END_PLACEMENTS`, `GIVE_BACK`) at the job's connection.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.db.pool import transaction
from agent_hub.features import WORK_VM_ANYWHERE, WORK_VM_ONE_CORE_ALL
from agent_hub.workplace import jobs
from tests.platform import feature_switches
from tests.platform.hub.capacity.test_work_start_placed_timing import _HISTORY, PLACEMENTS
from tests.platform.hub.capacity.test_work_start_timing import BOUND, _seeded
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

RUNNING = 600
"""Running placements when the switch goes off (two per device of the estate)."""
_RUNNING = """
WITH t AS (SELECT array_agg(s.id) AS s, array_agg(s.task_id) AS t FROM hub.session s WHERE s.state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device),
  w AS (SELECT array_agg(seq) AS a FROM (SELECT seq FROM hub.work_start WHERE closed_at IS NOT NULL AND kind = 'work'
    ORDER BY seq DESC LIMIT %(count)s) newest)
INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,
  created_at, expires_at, accepted_at, started_at)
SELECT gen_random_uuid(), w.a[i], t.s[1 + i %% cardinality(t.s)], t.t[1 + i %% cardinality(t.t)],
  d.a[1 + i %% cardinality(d.a)], d.a[1 + (i * 7) %% cardinality(d.a)], 2, 4096, 30720, 'running',
  %(now)s - interval '1 hour', %(now)s + interval '1 minute', %(now)s - interval '1 hour', %(now)s - interval '1 hour'
FROM t, d, w, generate_series(1, %(count)s) i
"""
"""One running placement each on the newest closed tickets of the estate (the highest `seq`), as in operation: the whole
history of the tickets lies before them."""
NAMES = {jobs.TICKETS: "tickets", jobs.END_PLACEMENTS: "end placements", jobs.GIVE_BACK: "give back"}


class _Timed:
    """The job's connection, each statement timed from its start to its answer."""

    def __init__(self, connection: Any, statements: dict[str, list[float]]) -> None:
        self.connection = connection
        self.statements = statements

    def execute(self, statement: str, values: dict[str, Any]) -> Any:
        started = time.perf_counter()
        try:
            return self.connection.execute(statement, values)
        finally:
            self.statements.setdefault(NAMES[statement], []).append(time.perf_counter() - started)


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_job_of_a_switched_off_hub_ends_the_running_work_vms_in_short_steps_at_production_volume(
    world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pass ends all `RUNNING` placements in steps of `jobs.STEP`; every step with its `COMMIT` and every statement
    stays within 100 ms (module docstring)."""
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    _seeded(desk, migrated_db)
    with seeding(hub.pool) as connection:
        connection.execute(_HISTORY, {"now": hub.clock(), "count": PLACEMENTS})
        connection.execute(_RUNNING, {"now": hub.clock(), "count": RUNNING})
        connection.execute("ANALYZE hub.work_placement")
    quiet(migrated_db, "hub.work_placement")
    steps: list[float] = []
    statements: dict[str, list[float]] = {}

    @contextlib.contextmanager
    def timed(pool: Any) -> Iterator[_Timed]:
        started = time.perf_counter()
        with transaction(pool) as opened:
            yield _Timed(opened, statements)
        steps.append(time.perf_counter() - started)

    monkeypatch.setattr(jobs, "transaction", timed)
    off = feature_switches.without(WORK_VM_ONE_CORE_ALL, WORK_VM_ANYWHERE)
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=off))
    ended = jobs.switched_off(context)
    print(f"ML-18 switched off job: {ended} ended; every step ms {[round(value * 1000, 1) for value in steps]}")
    for name, found in statements.items():
        print(f"ML-18 switched off job, {name}: every statement ms {[round(value * 1000, 1) for value in found]}")
    assert ended == RUNNING
    full = RUNNING // jobs.STEP
    assert len(steps) == full + 1  # the last one finds nothing left
    assert {name: len(found) for name, found in statements.items()} == {
        "tickets": full + 1,
        "end placements": full,
        "give back": full,
    }
    with hub.pool.connection() as connection:
        live = connection.execute(
            "SELECT count(*) FROM hub.work_placement WHERE state IN ('placed', 'accepted', 'running')"
        ).fetchone()
    assert live == (0,)
    assert max(steps) < BOUND, steps
    assert all(max(found) < BOUND for found in statements.values()), statements
