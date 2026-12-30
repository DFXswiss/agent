"""ADR-2939, ADR-1191: every pass of the job `automerge.build_hours` stays within the maximum, as a whole and in its one
statement, on a real PostgreSQL with years of hours of the builds of merge facts.

`HOURS` hours of `LABELS` combinations each are seeded, more than the four years an hour table is planned for, and
every measured pass writes `ROWS_PER_PASS` rows: into an hour that has them already (an update each) and into one that
does not. Marked `timing`: it runs only in a measuring run."""

from __future__ import annotations

import gc
import itertools
import time

import pytest

from agent_hub.automerge import buildhours
from agent_hub.http import timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS
from tests.platform.hub.automerge.test_hubfacts_requests import Desk, stored
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

__all__ = ["stored"]
HOURS, LABELS, PASSES = 40_000, 25, 40
SEED = f"""
INSERT INTO hub.core_pull_build_hour SELECT date_trunc('hour', now()) - n * '1 hour'::interval, 'pulls.ready',
  'changed', 'part', 'behind', (ARRAY['comments', 'reviews', 'timeline', 'head', 'flows'])[1 + k % 5],
  (ARRAY['kept', 'renewed', 'superseded', 'moved', 'failed'])[1 + k / 5], 3, 30, 10, 20
  FROM generate_series(1, {HOURS}) n, generate_series(0, {LABELS} - 1) k
"""
REASONS = (buildhours.LOST, buildhours.BEHIND, buildhours.ROWS, buildhours.FLOOR, buildhours.UNLISTED)
TRIGGERS = (buildhours.MOVED, buildhours.CHANGED, buildhours.AGED, buildhours.ASKED, buildhours.RETRY)


def _builds() -> None:
    """One build under each of more labels than a pass writes."""
    jobs = (buildhours.READ, buildhours.READY)
    for job, trigger, reason, part in itertools.product(jobs, TRIGGERS, REASONS, buildhours.PARTS):
        with buildhours.measured(job, trigger) as build:
            build.proof.gave([part], reason)
            buildhours.ended(buildhours.KEPT)


@pytest.mark.timing
def test_every_pass_of_the_build_hours_holds_the_bound(
    stored: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    with migrated_db.admin() as admin:
        admin.execute(SEED.encode())
        [[seeded]] = admin.execute(b"SELECT count(*) FROM hub.core_pull_build_hour").fetchall()
    assert seeded == HOURS * LABELS
    quiet(migrated_db, "hub.core_pull_build_hour")
    context = stored.context
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    gc.collect()
    passes: list[float] = []
    for number in range(PASSES):
        if number % 4 == 0:  # the first two passes of an hour insert, the next two update
            context.clock.advance(3600)
        if number % 2 == 0:
            buildhours.BUILDS.clear()
            _builds()
        begun = time.perf_counter()
        assert buildhours.flush(context) == buildhours.ROWS_PER_PASS
        passes.append(time.perf_counter() - begun)
    statements = figures.snapshot().statements
    print("pass ms largest", round(max(passes) * 1000, 1), [(s.shape.text[:60], s.largest) for s in statements])
    assert timing.shape_of(buildhours.UPSERT).digest in {item.shape.digest for item in statements}
    assert [item.largest for item in statements if item.largest >= BOUND_SECONDS] == []
    assert [seconds for seconds in passes if seconds >= BOUND_SECONDS] == []
