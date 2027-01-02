"""U-HUB-contexts (timing, ADR-1191 section 6): the four device routes that carry a prompt of a conflict, each on the
path that does the most for it, and the hold of the global audit lock by the guard's step that orders the notices of
several conflicts at once (ADR-608 section 7, ADR-1517 section 14).

- The assignment of the conflict watch with as many links as one read assigns, every one a told conflict that is due for
  a reminder, and the report of as many of them as one report holds, every one `reminded`, or as many standstills as
  one report shows to a person.
- The list of the notices with one prompt of as many conflicts as a notice names, and its report that delivers them all.
- The step of the guard that reads, orders and audits these conflicts (`openpulls.store._others_due`, `_with_others`).

Every single call stays below the maximum. Each path has a test of its own with one address, so
`scripts/measure_response_time.py` measures exactly these paths."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import watch
from agent_hub.crypto.encoding import format_time
from agent_hub.http import limits, maximum
from agent_hub.openpulls import jobs, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_audit_lock_hold_timing import Holds, holds
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.openpulls.test_conflict_nudge import _other
from tests.platform.hub.openpulls.test_openpulls import LATER, _now, _sweep
from tests.platform.hub.openpulls.test_wakes import _idle, _shown
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

__all__ = ["holds"]  # the fixture of the audit lock's measure

pytestmark = [pytest.mark.timing]

CALLS, WARM = 40, 3
BOUND_S = maximum.DEFAULT_SECONDS
TASKS = watch.ASSIGNED_MAX // watch.REMIND_NAMED
"""The resting tasks, each with as many conflicts as one reminder names: together one full read."""
CONFLICTS = store.OTHERS_MAX + 1
"""The conflicts of the one task of the guard: its own and as many others as one notice takes with it."""
KEY = "B" * 42 + "Q"
WATCHED = ("hub.pr_link", "hub.pr_link_watch", "hub.session", "hub.session_transition", "hub.task")
GUARDED = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task", "hub.core_pull_shown", "hub.core_pull_order")


@pytest.fixture(autouse=True)
def _unlimited(monkeypatch: pytest.MonkeyPatch) -> None:
    """The routes are measured, not the rate limits of one client; the sweep starts at the first pull request."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    jobs._after[0] = store.FIRST
    jobs.LEFT.clear()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def _measured(name: str, call: Callable[[], object], reset: Callable[[], object] = lambda: None) -> None:
    """Every one of `CALLS` calls below the maximum, after `WARM` calls that do not count; `reset` runs before each,
    outside the timer."""
    spent: list[float] = []
    for _ in range(WARM + CALLS):
        reset()
        started = time.perf_counter()
        call()
        spent.append(time.perf_counter() - started)
    found = sorted(spent[WARM:])
    print(f"\n{name}: median {found[CALLS // 2] * 1000:.1f} ms, max {found[-1] * 1000:.1f} ms over {CALLS} calls")
    assert found[-1] < BOUND_S, f"{name} took {found[-1] * 1000:.1f} ms"


def _standing(
    ops: Ops,
    owner: psycopg.Connection[Any],
    database: HubDatabase,
    *,
    tasks: int = TASKS,
    each: int = watch.REMIND_NAMED,
) -> None:
    """`tasks` resting tasks with `each` links each, every one in a conflict its session was told of two hours
    before."""
    told = _now(ops) - timedelta(hours=2)
    for _ in range(tasks):
        task, session = ops.session()
        ops.desk.transition(session, "idle")
        owner.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed)"
            " SELECT %s, 1, rpad(md5(%s || n), 42, 'x') || 'A', %s, %s, %s, repeat('A', 379)"
            " FROM generate_series(1, %s) n",
            (ops.scene.wg, task, task, session, told, each),
        )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at, conflict_since,"
        " conflict_at, told_key, told_at, told_session_id) SELECT l.wg_id, l.epoch, l.tag, 'conflict', %(key)s, %(at)s,"
        " %(at)s, %(at)s, %(at)s, %(key)s, %(at)s, l.session_id FROM hub.pr_link l",
        {"key": KEY, "at": told},
    )
    quiet(database, *WATCHED)


def _conflicts(ops: Ops, database: HubDatabase) -> str:
    """One resting task with `CONFLICTS` conflicting pull requests of its own; the session."""
    scene = _idle(ops)
    _shown(ops, scene, "conflict")
    for number in range(1, CONFLICTS):
        _other(ops, scene, f"invented-org/invented-{number}")
    quiet(database, *GUARDED)
    return scene.session


def test_an_assignment_full_of_due_reminders_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _standing(ops, owner, migrated_db)
    device = ops.fleet.client(ops.device)

    def read() -> None:
        answer = device.get("/v1/device/pr-watch", extensions=NOT_CONTRACT)
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert sum("remind" in item for item in found["items"]) == watch.ASSIGNED_MAX
        assert found["remind_text"] == watch.REMIND_TEXT

    _measured(f"the assignment with {watch.ASSIGNED_MAX} due reminders", read)


def test_a_report_full_of_reminders_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _standing(ops, owner, migrated_db)
    device = ops.fleet.client(ops.device)
    rows = ops.desk.rows("SELECT tag, session_id::text FROM hub.pr_link ORDER BY tag LIMIT %s", watch.ITEMS_MAX)
    items: list[dict[str, Any]] = [
        {
            "wg_id": str(ops.scene.wg),
            "epoch": 1,
            "tag": tag,
            "state": "conflict",
            "conflict_key": KEY,
            "told_session_id": session,
        }
        for tag, session in rows
    ]

    def reminded() -> None:
        """Each report names the time of the last prompt, which the one before it moved, so every one counts."""
        ops.hub.clock.advance(1)
        found = ops.desk.rows("SELECT tag, told_at FROM hub.pr_link_watch")
        last = {tag: format_time(told_at) for tag, told_at in found}
        for item in items:
            item["reminded"] = last[item["tag"]]

    def report() -> None:
        answer = device.post("/v1/device/pr-watch", json={"items": items}, extensions=NOT_CONTRACT)
        assert answer.status_code == 200, answer.text
        assert {item["wake"] for item in answer.json()["items"]} == {"told"}

    _measured(f"the report of {watch.ITEMS_MAX} reminders", report, reminded)
    counted = ops.desk.rows("SELECT min(reminders), count(*) FROM hub.pr_link_watch WHERE reminders > 0")
    assert counted == [(WARM + CALLS, watch.ITEMS_MAX)]


def test_a_report_at_the_most_standstills_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The report that reads the most standstills one report records, each of a task of its own with its attention
    record derived in the request (`watch.SHOWN_PER_REPORT`); before each call none is recorded."""
    _standing(ops, owner, migrated_db, tasks=watch.ITEMS_MAX, each=1)
    device = ops.fleet.client(ops.device)
    owner.execute("UPDATE hub.task SET state = 'idle'")
    rows = ops.desk.rows("SELECT tag, session_id::text FROM hub.pr_link ORDER BY tag")
    items = [
        {
            "wg_id": str(ops.scene.wg),
            "epoch": 1,
            "tag": tag,
            "state": "conflict",
            "conflict_key": KEY,
            "told_session_id": session,
        }
        for tag, session in rows
    ]

    def unrecorded() -> None:
        owner.execute("UPDATE hub.pr_link_watch SET reminders = 2, remind_limit_at = NULL, remind_limit_task = NULL")
        owner.execute("DELETE FROM hub.task_attention")

    def report() -> None:
        answer = device.post("/v1/device/pr-watch", json={"items": items}, extensions=NOT_CONTRACT)
        assert answer.status_code == 200, answer.text

    _measured(f"the report of {watch.SHOWN_PER_REPORT} standstills", report, unrecorded)
    shown = ops.desk.rows("SELECT count(*) FROM hub.pr_link_watch WHERE remind_limit_at IS NOT NULL")
    assert shown == [(watch.SHOWN_PER_REPORT,)]


def test_the_notice_of_many_conflicts_is_listed_below_the_maximum(ops: Ops, migrated_db: HubDatabase) -> None:
    _conflicts(ops, migrated_db)
    assert _sweep(ops, _now(ops) + LATER)["notice"] == 1
    device = ops.fleet.client(ops.device)

    def read() -> None:
        answer = device.get("/v1/device/notices", extensions=NOT_CONTRACT)
        assert answer.status_code == 200, answer.text
        assert [len(item["covers"]) for item in answer.json()["notices"]] == [CONFLICTS]

    _measured(f"the list with one notice of {CONFLICTS} conflicts", read)


def test_the_report_of_a_notice_of_many_conflicts_stays_below_the_maximum(ops: Ops, migrated_db: HubDatabase) -> None:
    session = _conflicts(ops, migrated_db)
    assert _sweep(ops, _now(ops) + LATER)["notice"] == 1
    device = ops.fleet.client(ops.device)
    covers = [str(row[0]) for row in ops.desk.rows("SELECT id FROM hub.core_pull_order ORDER BY ordered_at, id")]
    body = {"kind": "pull", "outcome": "delivered", "session_id": session, "covers": covers}

    def undelivered() -> None:
        ops.desk.execute("UPDATE hub.core_pull_order SET delivered_at = NULL, delivered_by = NULL")

    def report() -> None:
        answer = device.post(f"/v1/device/notices/{covers[0]}", json=body, extensions=NOT_CONTRACT)
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"state": "delivered"}

    _measured(f"the report of one notice of {CONFLICTS} conflicts", report, undelivered)
    handed = ops.desk.rows("SELECT count(*) FROM hub.core_pull_order WHERE delivered_at IS NOT NULL")
    assert handed == [(CONFLICTS,)]


def test_the_step_that_orders_many_conflicts_holds_the_audit_lock_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, holds: Holds
) -> None:
    """The others are read before the lock; under it each is asked again, ordered and audited. Every round starts
    without an order; the other steps of the pass find theirs ordered."""
    _conflicts(ops, migrated_db)
    at = _now(ops) + LATER
    with holds.guard:
        holds.open.clear()
        holds.holds.clear()
    rounds = 10
    for _ in range(rounds):
        jobs._after[0] = store.FIRST
        found = _sweep(ops, at)
        assert (found["notice"], sum(found.values())) == (1, CONFLICTS)
        assert ops.desk.rows("SELECT count(*) FROM hub.core_pull_order") == [(CONFLICTS,)]
        owner.execute("DELETE FROM hub.core_pull_order")
    kept = sorted(value for name, values in holds.holds.items() if name.startswith("openpulls/") for value in values)
    assert len(kept) >= rounds
    print(f"\naudit lock, {CONFLICTS} conflicts: {len(kept)} holds, max {kept[-1]:.1f} ms")
    assert kept[-1] < maximum.DEFAULT_MS, f"held for {kept[-1]:.1f} ms"
