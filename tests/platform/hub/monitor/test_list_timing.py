"""The list of monitors for a user who reads very many workgroups (timing, ADR-1191): every call of `GET /v1/monitors`
answers within the maximum in the hub's process, on a real PostgreSQL, for a reader of `WORKGROUPS` workgroups and for a
support person with `RELEASED` released ones, also when the call is the first access of all of these at once and records
it: before each such call every release is given again, so it is a first access each time. These calls run twice: right
after the reader's calls, whose connections planned their statements while no access was recorded, with no analyze in
between, and once more after an analyze. The steps of the job that tells the organization of these accesses stay below
the maximum too (`hub-call-inventory/V-PR2834.md`).

The estate: `TASKS` tasks spread evenly over `ALL_WORKGROUPS` workgroups, each with a monitor that ran, except every
hundredth, whose record is not written yet, and silent (`stale`) in every five hundredth; the mode is on for 50,000 of
them - 5,000 in the reader's workgroups, 45,000 in the others, which the read must not touch (`on`) -, off for the
others; `RUNS` runs of the tasks with the newest changes. The reader's workgroups all hold monitors, so none is left out
early. The rows are inserted as the superuser without triggers: the membership log of thousands of workgroups is not
what is measured, and the read takes its rights from the same tables. Every call goes through the approval passkeys
timing test's timer around the hub app's whole ASGI stack (`Timer`). Every request the test sends stays below the
maximum, also the single ones and the `WARM` ones the printed figures leave out (`Timer.over`)."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import limits
from agent_hub.monitor.routes import LIST_MAX
from agent_hub.support import notify
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, CALLS, WARM, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

WORKGROUPS, RELEASED, ALL_WORKGROUPS, TASKS, RUNS = 5_000, 1_000, 10_000, 200_000, 100_000
ON_READ, ON_OTHERS = 10_000, 90_000
"""The mode is on for the tasks up to `ON_READ` in the reader's workgroups, up to `ON_OTHERS` in the others (`on`)."""
WG = "('00000000-0000-7000-8000-' || lpad(to_hex({n}), 12, '0'))::uuid"
TASK = "('00000000-0000-7000-9000-' || lpad(to_hex(n), 12, '0'))::uuid"
TASK_WG = WG.format(n="1 + n %% %(all)s")
VOLUME = f"""
SET session_replication_role = replica;
INSERT INTO hub.wg SELECT {WG.format(n="n")}, %(org)s, false, 1, NULL, 4 FROM generate_series(1, %(all)s) AS n;
INSERT INTO hub.wg_access SELECT {WG.format(n="n")}, %(user)s, 'read', 1, NULL, false
  FROM generate_series(1, %(wgs)s) AS n;
INSERT INTO hub.support_person (user_id, active, changed_at) VALUES (%(person)s, true, %(now)s);
INSERT INTO hub.support_release SELECT {WG.format(n="n")}, %(org)s, 'read', 1, %(now)s
  FROM generate_series(1, %(released)s) AS n;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status,
  status_at, rank)
SELECT {TASK}, %(org)s, {TASK_WG}, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s, 1000000 + n, 'inProgress', %(now)s,
  lpad(to_hex(n), 20, '0') || '1' FROM generate_series(1, %(tasks)s) AS n;
INSERT INTO hub.monitor (task_id, org_id, wg_id, state, interval_s, wakes_per_hour, daily_cost_cap_micro_usd, state_at,
  created_at, updated_at)
SELECT {TASK}, %(org)s, {TASK_WG}, CASE WHEN n %% 500 = 1 THEN 'stale' ELSE 'running' END, 300, 6,
  1000000, %(now)s, %(now)s, %(now)s - n * interval '7 second'
  FROM generate_series(1, %(tasks)s) AS n WHERE n %% 100 <> 3;
INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, wg_id)
SELECT {TASK}, 'monitor', 1, CASE WHEN n <= CASE WHEN 1 + n %% %(all)s <= %(wgs)s THEN %(on_read)s
  ELSE %(on_others)s END THEN 'on' ELSE 'off' END, %(owner)s, 'web', %(now)s - n * interval '5 second', {TASK_WG}
  FROM generate_series(1, %(tasks)s) AS n;
INSERT INTO hub.monitor_run (id, task_id, session_id, device_id, check_version, state, timeout_s, ordered_at,
  reported_at, ended_at)
SELECT gen_random_uuid(), {TASK}, gen_random_uuid(), gen_random_uuid(), 1, 'ok', 60, %(now)s - i * interval '5 minute',
  %(now)s, %(now)s FROM generate_series(1, %(runs)s / 20) AS n CROSS JOIN generate_series(1, 20) AS i;
SET session_replication_role = origin
"""
SEEDED = (
    "hub.wg",
    "hub.wg_access",
    "hub.support_release",
    "hub.task",
    "hub.monitor",
    "hub.task_mode",
    "hub.monitor_run",
)
"""The tables `VOLUME` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
QUERIES: dict[str, dict[str, str]] = {
    "whole answer": {},
    "first page": {"limit": "10"},
    "largest page": {"limit": str(LIST_MAX)},
    "running": {"state": "running", "limit": "10"},
    "off": {"state": "off", "limit": "10"},
    "a state few have": {"state": "stale", "limit": "10"},
    "a state none has": {"state": "degraded", "limit": "10"},
}
NEXT = "next page"
FIRST, TOLD = "support, first access of every release", "job support.tell_access, one step"
UNSEEN = "support, first access of every release, no analyze since the first one"
ACCESSES = ("hub.support_release", "hub.support_access", "hub.support_access_due")


def on(n: int) -> bool:
    """Whether the mode of task `n` is on (`VOLUME`)."""
    return n <= (ON_READ if 1 + n % ALL_WORKGROUPS <= WORKGROUPS else ON_OTHERS)


def expected(workgroups: int) -> tuple[int, dict[str, int]]:
    """The exact figures of the first `workgroups` workgroups: every record and every switched-on task."""
    read = [n for n in range(1, TASKS + 1) if 1 + n % ALL_WORKGROUPS <= workgroups]
    running = [n for n in read if on(n)]
    stale = sum(1 for n in running if n % 500 == 1)
    off = sum(1 for n in read if not on(n) and n % 100 != 3)
    states = {"running": len(running) - stale, "degraded": 0, "stale": stale, "paused": 0, "off": off}
    return len(running) + off, states


def too_slow(name: str, seen: list[float]) -> list[float]:
    """Print the figures of a case; those of its values that reach the bound, in ms."""
    print("ms max/p99/median", name, [round(value, 1) for value in figures(seen)])
    return [round(value * 1000, 1) for value in seen if value >= BOUND_SECONDS]


def first_accesses(ops: Ops, timer: Timer, name: str, call: Callable[[], object]) -> list[float]:
    """`CALLS` calls after `WARM` ones that are each the first access of every release, which is given again before each
    call (not timed); the slow ones. Every call, and each one of the test before these, recorded each release and left
    one row for the job."""
    ((before,),) = ops.desk.rows("SELECT count(*) FROM hub.support_access_due")
    gc.collect()
    start = len(timer.seen) + WARM
    for _ in range(WARM + CALLS):
        ops.desk.execute("UPDATE hub.support_release SET granted_seq = granted_seq + 1")
        call()
    measured = timer.seen[start:]
    assert len(measured) == CALLS
    calls = before + WARM + CALLS
    assert ops.desk.rows("SELECT count(*) FROM hub.support_access") == [(calls * RELEASED,)]
    assert ops.desk.rows("SELECT count(*), min(cardinality(wg_ids)) FROM hub.support_access_due") == [(calls, RELEASED)]
    return too_slow(name, measured)


def job_steps(ops: Ops) -> list[float]:
    """`CALLS` steps of the job over the rows `first_accesses` left, each a transaction; the slow ones."""
    steps: list[float] = []
    with ops.hub.pool.connection() as connection:
        waiting = notify.access_due(connection)
    for due in waiting:
        told: int | None = 0
        while told is not None and len(steps) < CALLS:
            started = time.perf_counter()
            with transaction(ops.hub.pool) as connection:
                told = notify.tell_due(connection, due)
            if told is not None:
                assert told >= notify.STEP_WORKGROUPS  # an admin at least, each workgroup
                steps.append(time.perf_counter() - started)
    assert len(steps) == CALLS
    return too_slow(TOLD, steps)


@pytest.mark.timing
def test_the_list_over_thousands_of_workgroups_answers_every_call_within_the_maximum(
    ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    reader = ops.scene.reader
    values = {"org": ops.scene.org, "user": reader.id, "owner": ops.scene.writer.id, "now": ops.hub.clock()} | {
        "all": ALL_WORKGROUPS,
        "wgs": WORKGROUPS,
        "person": ops.scene.stranger.id,
        "released": RELEASED,
        "tasks": TASKS,
        "on_read": ON_READ,
        "on_others": ON_OTHERS,
        "runs": RUNS,
    }
    with migrated_db.admin() as admin:
        for statement in VOLUME.split(";"):
            admin.execute(statement, {name: value for name, value in values.items() if f"%({name})s" in statement})
        # no analyze after the accesses of the case `UNSEEN`, which would plan anew what a connection kept
        admin.execute("ALTER TABLE hub.support_access SET (autovacuum_enabled = false)")
    quiet(migrated_db, *SEEDED, "hub.support_access")
    timer = Timer(ops.hub.app.middleware_stack)
    monkeypatch.setattr(ops.hub.app, "middleware_stack", timer)

    def call(query: dict[str, str], user: Any = reader) -> dict[str, Any]:
        ops.hub.clock.advance(1)
        response = user.browser.get("/v1/monitors", params=query, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = call({"limit": "10"})
    assert sum(1 for n in range(1, TASKS + 1) if on(n)) == 50_000
    total, states = expected(WORKGROUPS)
    assert (len(first["monitors"]), first["total"], first["truncated"]) == (10, total, True)
    assert first["by_state"] == states
    person = ops.scene.stranger

    def many(name: str, user: Any, query: dict[str, str]) -> list[float]:
        for _ in range(WARM):
            call(query, user)
        gc.collect()
        start = len(timer.seen)
        for _ in range(CALLS):
            call(query, user)
        measured = timer.seen[start:]
        assert len(measured) == CALLS
        return too_slow(name, measured)

    queries = {**QUERIES, NEXT: {"limit": "10", "before": first["next_before"]}}
    over = {name: many(name, reader, query) for name, query in queries.items()}
    # every connection planned its statements while no access was recorded; then thousands are, with no analyze between
    assert ops.desk.rows("SELECT count(*) FROM hub.support_access") == [(0,)]
    supported = call({"limit": "10"}, person)
    assert (len(supported["monitors"]), supported["truncated"]) == (10, True)
    assert (supported["total"], supported["by_state"]) == expected(RELEASED)
    assert ops.desk.rows("SELECT count(*) FROM hub.support_access") == [(RELEASED,)]
    over[UNSEEN] = first_accesses(ops, timer, UNSEEN, lambda: call({"limit": "10"}, person))
    quiet(migrated_db, *ACCESSES)
    over |= {f"support, {name}": many(f"support, {name}", person, query) for name, query in QUERIES.items()}
    over[FIRST] = first_accesses(ops, timer, FIRST, lambda: call({"limit": "10"}, person))
    over[TOLD] = job_steps(ops)
    slow = timer.over()  # every request since the timer is in place, also the single ones and the warm ones
    assert not slow, (slow, over)
    assert not any(over.values()), (slow, over)
