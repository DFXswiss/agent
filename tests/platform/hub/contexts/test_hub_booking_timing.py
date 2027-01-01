"""ADR-1191 for ADR-1316 work package P8, second slice (`agent_hub.tasks.hub_booking`): every booking a pass makes - its
transaction with the lock of the task, the reads under it, the write of the link and of its booking, the audit row,
the review facts of a merge and the rule of the task, with its commit - stays below the maximum at a volume like
production's.

The volume is that of `test_hub_outcomes_timing.py` (the core pull requests' timing seed, every link of the workgroup
covered, a third of the pull requests merged and a third closed on GitHub, a sixth of the links booked `merged` at
another time: `JOIN`, `ENDS`). The decisions of one pass name the links to book (`Decision.book`); the first
`hub_outcomes.BOOK_MAX` of them are booked one by one, each measured as a whole, as `hub_outcomes._book` runs them.
Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.sessions.effects import Effects
from agent_hub.tasks import hub_booking, hub_outcomes
from tests.platform.hub.automerge.reasons_timing import BOUND_SECONDS, REPO, SEEDED, prepare
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_hub_outcomes_timing import ENDS, _run
from tests.platform.hub.contexts.test_pr_watch_pull_timing import JOIN
from tests.platform.hub.quiet import quiet

CURRENT = """
UPDATE hub.core_pull SET read_at = %(now)s WHERE org_id = %(org)s;
UPDATE hub.pr_link SET outcome_seen_at = LEAST(outcome_seen_at, %(now)s) WHERE wg_id = %(wg)s AND outcome IS NOT NULL
"""
"""The reader read every row at the pass's time, after the hub saw the booked outcomes: every row is current
(`hub_outcomes.current`), so the pass names as many bookings as before."""


def _to_book(connection: psycopg.Connection[Any], now: Any) -> list[tuple[Any, Any]]:
    """The bookings one pass names, read window by window as `hub_outcomes.walk` reads them (nothing is written)."""
    found: list[tuple[Any, Any]] = []
    cursor = hub_outcomes.START
    for _ in range(hub_outcomes.MAX_PAGES):
        with connection.transaction():
            keys = hub_outcomes.window_keys(connection, cursor)
            decisions = [hub_outcomes.decide(item, now) for item in hub_outcomes.window_rows(connection, keys)]
        found.extend(decision.book for decision in decisions if decision.book is not None)
        if len(keys) < hub_outcomes.PAGE:
            return found
        cursor = keys[-1]
    return found


@pytest.mark.timing
def test_every_booking_of_a_pass_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg), "repo": REPO}
    _run(JOIN, owner, values)
    _run(ENDS, owner, values)
    hub.clock.advance(300)
    now = hub.clock()
    _run(CURRENT, owner, {**values, "now": now})
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    took: list[float] = []
    booked = 0
    with migrated_db.connect(migrated_db.writer_role) as connection:
        bookings = _to_book(connection, now)
        assert len(bookings) >= hub_outcomes.BOOK_MAX, len(bookings)
        for key, outcome in bookings[: hub_outcomes.BOOK_MAX]:
            began = time.perf_counter()
            with connection.transaction():
                booked += hub_booking.book(connection, key, outcome, now, Effects())
            took.append((time.perf_counter() - began) * 1000)
    figures = sorted(took, reverse=True)
    print(f"\nms bookings ({len(took)}): max {figures[0]:.1f}, median {figures[len(figures) // 2]:.1f}")
    assert booked == hub_outcomes.BOOK_MAX
    over = [round(value, 1) for value in took if value >= BOUND_SECONDS * 1000]
    assert not over, over
