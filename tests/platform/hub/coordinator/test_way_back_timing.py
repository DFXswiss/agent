"""U-HUB-coordinator (timing, ADR-1191 section 6, ADR-1417 addendum "The way back"): the statements and the two routes
of the way back, each call within the maximum on a real PostgreSQL, at a production-like volume. The rows are those of
`test_coordinator_timing._led_beside` - `ENROLLED` tasks of 100 workgroups that lead, each in the mode by the hub with a
driver state of `KEPT` other pull requests, `JOBS` of them with the measured pull request too - and beside them
(`_beside`):

- an open pull request of its own for each of those tasks, and `KEPT` older open ones of the measured task, each driven
  for `SHARING` other tasks too, which keep a state of it at its head;
- `JOBS` tasks the hub stopped leading (`LEFT`), each with an idle main session on the measured device and an
  undelivered notice of its pull request, and a delivered notice of every other pull request;
- `JOBS` pull requests the measured task pushed to, half of them driven by the hub for another task.

`test_coordinator_timing.test_the_way_back_stays_below_the_maximum` measures the same reads for a task with one pull
request. For the slowest call of each route the output says what the hub did in it (`_trace`): two calls of earlier runs
took about 100 ms where the others took less than 10, and no figure told why. Marked `timing`: those tests run only in a
measuring run (CONTRIBUTING, "Tests marked `timing`"); `_trace` has a test of every run."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import jobs, machine, store, withdraw
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.modes import store as modes
from agent_hub.notices import pull as pull_notice
from agent_hub.openpulls import store as guard
from agent_hub.sessions.taskstate import read_task
from agent_hub.supervision import facts
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import HEAD, NUMBER, REPO, _on, _pull, _session
from tests.platform.hub.coordinator.test_coordinator_timing import ENROLLED, JOBS, KEPT, _led_beside, _timed
from tests.platform.hub.monitorops.test_notices_timing import _measure
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

OLDER = 100
"""The number of the measured task's first older pull request: `_led_beside` keeps `OLDER` to `OLDER + KEPT - 1`."""
SHARING = JOBS // KEPT
"""Other tasks the hub drives each older pull request of the measured task for."""
LEFT = range(JOBS + 1, 2 * JOBS + 1)
"""The tasks `led-<n>` of `_led_beside` whose mode the hub ended (`_beside`)."""
_VOLUME = (
    # the older pull requests of the measured task, at the heads the other tasks keep, and one of each other task
    "INSERT INTO hub.core_pull SELECT r.* FROM hub.core_pull p, generate_series(%(older)s, 1000 + %(count)s) n,"
    " LATERAL (SELECT lpad(to_hex(CASE WHEN n < 1000 THEN n - %(older)s ELSE n END), 40, '0') AS sha) h,"
    " LATERAL jsonb_populate_record(NULL::hub.core_pull, to_jsonb(p) || jsonb_build_object('id', gen_random_uuid(),"
    " 'number', n, 'head_sha', h.sha, 'mergeable_head_sha', h.sha, 'changed_files_head', h.sha, 'responsible_task',"
    " CASE WHEN n < 1000 THEN md5('led-1')::uuid END)) r"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND (n < %(older)s + %(kept)s OR n > 1000)",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, %(older)s + n, %(task)s, 'title', now()"
    " FROM generate_series(0, %(kept)s - 1) n",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, %(older)s + n, md5('led-' || t)::uuid, 'title', now()"
    " FROM generate_series(0, %(kept)s - 1) n, generate_series(1, %(sharing)s) t",
    # the pull requests the measured task pushed to: the first half of their tasks is in the mode, the others left it
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 1000 + n, %(task)s, gen_random_uuid(), 'pushed', 'operation', now()"
    " FROM generate_series(%(jobs)s / 2 + 1, %(jobs)s / 2 + %(jobs)s) n",
    # the tasks the hub stopped leading, each with its session and the notice that waits for it
    "UPDATE hub.task_mode m SET state = 'off', reason = 'hub_leads_off', driver_state = m.driver_state"
    " || jsonb_build_object('number', 1000 + n) FROM generate_series(%(first)s::int, %(last)s) n"
    " WHERE m.task_id = md5('led-' || n)::uuid",
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, generate_series(%(first)s::int, %(last)s) n,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object('id',"
    " md5('led-session-' || n)::uuid, 'task_id', md5('led-' || n)::uuid, 'state', 'idle')) r"
    " WHERE s.id = %(session)s",
    "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at)"
    " SELECT gen_random_uuid(), %(org)s, %(repo)s, 1000 + n, lpad(to_hex(1000 + n), 40, '0'), md5('led-' || n)::uuid,"
    " 'notice', md5('led-session-' || n)::uuid, now() - interval '1 hour'"
    " FROM generate_series(%(first)s::int, %(last)s) n",
    # one for the measured pull request, which the hub drives for the others: the listing leaves it out
    "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at)"
    " VALUES (gen_random_uuid(), %(org)s, %(repo)s, %(number)s, %(head)s, md5('led-' || %(first)s)::uuid, 'notice',"
    " md5('led-session-' || %(first)s)::uuid, now() - interval '2 hours')",
    "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
    " delivered_at, delivered_by) SELECT gen_random_uuid(), %(org)s, %(repo)s, 1000 + n,"
    " lpad(to_hex(1000 + n), 40, '0'), md5('led-' || n)::uuid, 'notice', gen_random_uuid(), now() - interval '3 hours',"
    " now() - interval '3 hours', gen_random_uuid() FROM generate_series(%(last)s + 1, %(count)s) n",
)


def _beside(ops: Ops, migrated_db: HubDatabase) -> tuple[str, UUID, datetime]:
    """The rows of the module docstring: the measured task, the repository and the time."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now, _state = _led_beside(ops, migrated_db, task, repo)
    named = {
        "org": ops.desk.org,
        "repo": repo,
        "task": task,
        "session": session,
        "number": NUMBER,
        "head": HEAD,
        "older": OLDER,
        "kept": KEPT,
        "sharing": SHARING,
        "jobs": JOBS,
        "count": ENROLLED,
        "first": LEFT[0],
        "last": LEFT[-1],
    }
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # rows of the past: no trigger runs for them
        for statement in _VOLUME:
            admin.execute(statement, named)
    tables = ("task", "task_mode", "core_pull", "core_pull_task", "core_pull_order", "core_repo", "session")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    return task, UUID(repo), now


def _kept(now: datetime) -> dict[str, Any]:
    """The driver state of the measured task: its newest pull request and `KEPT` older ones, each with a reason of its
    wait, which a mode that goes on names again."""

    def state(number: int, head: str) -> dict[str, Any]:
        found = machine.State(step=machine.REVIEW_1, repo=REPO, number=number, head=head, since=store.in_ms(now))
        return replace(found, wait_reason=machine.REVIEW_RUNNING).json(now)

    older = {store.key_of(REPO, OLDER + n): state(OLDER + n, f"{n:040x}") for n in range(KEPT)}
    return {**state(NUMBER, HEAD), store.OTHERS: older}


def _set_mode(ops: Ops, task: str, state: str, reason: str | None, driver: Mapping[str, Any]) -> None:
    ops.desk.execute(
        "UPDATE hub.task_mode SET state = %s, reason = %s, driver_state = %s WHERE task_id = %s",
        state,
        reason,
        Jsonb(driver),
        task,
    )


def _unchanged() -> None:
    return None


def _reader(ops: Ops, statement: Any, named: Any, rows: int) -> Callable[[], None]:
    """A call that runs one statement in a transaction of its own and finds `rows` rows."""

    def read() -> None:
        with transaction(ops.hub.pool) as connection:
            assert len(connection.execute(statement, named).fetchall()) == rows

    return read


@pytest.mark.timing
def test_the_statements_of_the_way_back_stay_below_100_ms(ops: Ops, migrated_db: HubDatabase) -> None:
    """The page of the withdrawal, for the measured task alone and full (`withdraw._PAGE`); the states other tasks keep
    of its pull requests and whether one is still awaited (`store._ELSEWHERE`, `store._AWAITED`); the present heads of
    its pull requests (`store._OPEN_HEADS`); and the tasks a note makes due (`jobs._NOTED_TASKS`): of a task that left
    the mode, and of `JOBS` such tasks beside `JOBS` noted pull requests."""
    task, repo_id, now = _beside(ops, migrated_db)
    pool, task_id = ops.hub.pool, UUID(task)
    kept = _kept(now)
    older = kept[store.OTHERS][store.key_of(REPO, OLDER)]
    page = {**withdraw._OF, "after": store.FIRST, "limit": withdraw.PAGE}
    left = [row[0] for row in ops.desk.rows("SELECT task_id FROM hub.task_mode WHERE reason = 'hub_leads_off'")]
    numbers = [1000 + n for n in range(1, JOBS + 1)]
    one = {"mode": store.MODE, "tasks": [task_id], "repos": [], "numbers": []}
    many = {"mode": store.MODE, "tasks": left, "repos": [repo_id] * JOBS, "numbers": numbers}
    assert len(left) == JOBS  # the volume is there before the measurement

    def elsewhere() -> None:
        with transaction(pool) as connection:
            assert len(store._elsewhere(connection, task_id)) == KEPT + 1

    def awaited() -> None:
        with transaction(pool) as connection:
            assert store._awaited(connection, task_id, older)  # another task drives it and holds an older state

    _timed(
        (
            ("withdraw._PAGE (one task)", _reader(ops, withdraw._PAGE, page, 1), _unchanged),
            (f"store._ELSEWHERE ({KEPT + 1} pull requests)", elsewhere, _unchanged),
            ("store._AWAITED (an older pull request)", awaited, _unchanged),
            ("store._OPEN_HEADS", _reader(ops, store._OPEN_HEADS, (task_id,), KEPT + 1 + JOBS), _unchanged),
            ("jobs._NOTED_TASKS (many)", _reader(ops, jobs._NOTED_TASKS, many, JOBS), _unchanged),
        )
    )
    _set_mode(ops, task, "off", modes.HUB_LEADS_OFF, kept)
    ops.desk.execute("UPDATE hub.wg_hub_leads SET enabled = false WHERE wg_id = md5('led-wg-7')::uuid")
    _timed(
        (
            ("jobs._NOTED_TASKS (one task that left)", _reader(ops, jobs._NOTED_TASKS, one, JOBS), _unchanged),
            ("withdraw._PAGE (a full page)", _reader(ops, withdraw._PAGE, page, withdraw.PAGE), _unchanged),
        )
    )


@pytest.mark.timing
def test_the_readers_of_the_other_driving_task_stay_below_100_ms(ops: Ops, migrated_db: HubDatabase) -> None:
    """Whether the hub drives a pull request for another task (`store.driven_by_other`) in each statement that asks it:
    the guard's `_BUSY` (`openpulls.store._held`), what the guard owes `JOBS` tasks that left the mode (`owed`), the
    notices of a device (`notices.pull._OPEN`) and the supervision's pull requests of a task (`facts.pulls_of`); and
    whether and when the hub stopped leading an older pull request of the task (`openpulls.store._left_by_hub`,
    `_lead_ended`)."""
    task, repo_id, now = _beside(ops, migrated_db)
    pool, task_id = ops.hub.pool, UUID(task)
    left = [row[0] for row in ops.desk.rows("SELECT task_id FROM hub.task_mode WHERE reason = 'hub_leads_off'")]
    _set_mode(ops, task, "off", modes.HUB_LEADS_OFF, _kept(now))
    with transaction(pool) as connection:
        pulled = replace(cast(guard.Pull, guard.read_pull(connection, repo_id, OLDER)), task_id=task_id)

    def held() -> None:
        with transaction(pool) as connection:
            step, _newest = guard._held(connection, cast(Any, read_task(connection, task_id)), now, pulled)
        assert step is not None  # the hub drives it for one of the others
        assert step.why == "working"

    def left_by_hub() -> None:
        with transaction(pool) as connection:
            assert guard._left_by_hub(connection, pulled)

    def lead_ended() -> None:
        with transaction(pool) as connection:
            assert guard._lead_ended(connection, pulled) is not None

    def owed() -> None:
        with transaction(pool) as connection:
            found, devices = guard.owed(connection, left)
        assert (len(found), [str(device) for device in devices]) == (JOBS, [str(ops.device.id)])

    def supervised() -> None:
        with transaction(pool) as connection:
            assert len(facts.pulls_of(connection, task_id, now - timedelta(days=1))) == JOBS // 2

    listed = _reader(ops, pull_notice._OPEN, (ops.device.id, 2 * JOBS), JOBS)
    _timed(
        (
            ("openpulls._held (an older pull request)", held, _unchanged),
            ("openpulls._left_by_hub (an older pull request)", left_by_hub, _unchanged),
            ("openpulls._lead_ended (an older pull request)", lead_ended, _unchanged),
            (f"openpulls.owed ({JOBS} tasks)", owed, _unchanged),
            ("notices.pull._OPEN", listed, _unchanged),
            ("supervision.facts.pulls_of", supervised, _unchanged),
        )
    )


PAST = 1_000
"""The ended operations and the older state changes of the session with the conflict job (`_past`)."""
_PAST = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,"
    " finished_at) SELECT gen_random_uuid(), s.org_id, s.wg_id, s.task_id, s.id, %(device)s, %(actor)s,"
    " 'github.commit', 'succeeded', a.at, a.at FROM hub.session s, generate_series(1, %(past)s) n,"
    " LATERAL (SELECT %(now)s::timestamptz - make_interval(days => 1, mins => n) AS at) a WHERE s.id = %(session)s",
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reason) SELECT %(session)s, 1000 + n,"
    " CASE WHEN mod(n, 2) = 0 THEN 'idle' ELSE 'working' END, a.at, a.at, 'platform_prompt'"
    " FROM generate_series(1, %(past)s) n,"
    " LATERAL (SELECT %(now)s::timestamptz - make_interval(days => 1, mins => %(past)s - n) AS at) a",
)


@pytest.mark.timing
def test_the_reads_of_a_kept_conflict_job_stay_below_the_maximum(ops: Ops, migrated_db: HubDatabase) -> None:
    """Whether a session may still work on the conflict job of a task that left the mode (`store.still_fixing`), and its
    two statements alone: the states such tasks keep of the pull request (`store._LEFT_CONFLICTS`), beside `JOBS` tasks
    in the mode that keep one too, and what the session does (`store._ON_CONFLICT`), with `PAST` ended operations and as
    many state changes from before the job."""
    task, repo_id, now = _beside(ops, migrated_db)
    [(session,)] = ops.desk.rows("SELECT id FROM hub.session WHERE task_id = %s", task)
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s AND number = %s", repo_id, NUMBER)
    named = {"device": ops.device.id, "actor": ops.scene.writer.id, "past": PAST, "now": now, "session": session}
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # rows of the past: no trigger runs for them
        for statement in _PAST:
            admin.execute(statement, named)
    order = machine.Order(
        id=UUID(uuid7()),
        kind=machine.CONFLICT,
        head=HEAD,
        at=store.in_ms(now),
        delivered_at=store.in_ms(now),
        session_id=UUID(str(session)),
        leads=True,
    )
    job = machine.State(step=machine.CONFLICT, repo=REPO, number=NUMBER, head=HEAD, since=order.at, order=order)
    _set_mode(ops, task, "off", modes.PERSON, {**_kept(now), **job.json(now)})
    quiet(migrated_db, "hub.operation", "hub.session_transition", "hub.task_mode")

    def on_conflict() -> None:
        with transaction(ops.hub.pool) as connection:
            assert store._on_conflict(connection, order, now)

    def fixing() -> None:
        with transaction(ops.hub.pool) as connection:
            assert store.still_fixing(connection, pull_id, now)

    _timed(
        (
            ("store._LEFT_CONFLICTS", _reader(ops, store._LEFT_CONFLICTS, (pull_id,), 1), _unchanged),
            (f"store._ON_CONFLICT ({PAST} ended operations)", on_conflict, _unchanged),
            ("store.still_fixing", fixing, _unchanged),
        )
    )


@pytest.mark.timing
def test_the_mode_routes_stay_below_100_ms(ops: Ops, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    """`DELETE` and `PUT` of the mode `coordinator` by a person, for a task with `KEPT + 1` kept pull requests: the
    switch-off writes a row of each with its own, the switch-on after the hub's end names each reason again, and the one
    after a person's end starts afresh. The mode is set back outside the timer before each call."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    task, _repo_id, now = _beside(ops, migrated_db)
    kept, path = _kept(now), f"/v1/tasks/{task}/modes/coordinator"
    browser = ops.scene.writer.browser

    def ends(state: str, reason: str | None) -> Callable[[], None]:
        return lambda: _set_mode(ops, task, state, reason, kept)

    def off() -> None:
        ok(browser.delete(path))

    def on() -> None:
        ok(browser.put(path, json={}))

    def written(call: Callable[[], None], before: Callable[[], None]) -> int:
        """The rows `task.mode_driver` one call writes."""
        count = "SELECT count(*) FROM hub.audit WHERE action = 'task.mode_driver'"
        before()
        [(had,)] = ops.desk.rows(count)
        call()
        [(has,)] = ops.desk.rows(count)
        return int(has) - int(had)

    led, by_person, by_hub = ends("on", None), ends("off", modes.PERSON), ends("off", modes.HUB_LEADS_OFF)
    assert [written(off, led), written(on, by_person), written(on, by_hub)] == [KEPT + 1, 0, KEPT + 1]
    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "DELETE the mode (a person's end)": (off, led),
        "PUT the mode (afresh)": (on, by_person),
        "PUT the mode (after the hub's end)": (on, by_hub),
    }
    _measure(ops, monkeypatch, routes, _trace(monkeypatch))


def _trace(monkeypatch: pytest.MonkeyPatch) -> Callable[[], str]:
    """Says what the hub did since it was asked last, so that one slow call names where its time went: its statements
    with the three slowest, how often a transaction was rolled back - a mode's row another transaction held, and each
    time `modes.routes.HELD_RETRY_SECONDS` until the next try -, the garbage collections of the process and the pressure
    of the machine. A slow `COMMIT` is the disk; what is in none of them is the hub's own work or a wait for a
    connection."""
    seen: list[tuple[float, str]] = []
    asked = [time.perf_counter()]
    kept = timing.TIMINGS.statement

    def statement(owner: str, shape: Any, seconds: float, limit: float = maximum.DEFAULT_SECONDS) -> None:
        seen.append((seconds, " ".join(shape.text.split())[:100]))
        kept(owner, shape, seconds, limit)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)

    def said() -> str:
        since, asked[0] = asked[0], time.perf_counter()
        found = sorted(seen, reverse=True)
        seen.clear()
        paused = sum(end - max(begun, since) for begun, end in list(statement_budget.COLLECTIONS) if end > since)
        slowest = "; ".join(f"{seconds * 1000:.1f} ms {text}" for seconds, text in found[:3])
        return (
            f"{len(found)} statements in {sum(seconds for seconds, _text in found) * 1000:.1f} ms ({slowest}),"
            f" {sum(text == 'ROLLBACK' for _seconds, text in found)} rolled back,"
            f" garbage collection {paused * 1000:.1f} ms, {statement_budget.pressure()}"
        )

    return said


def test_the_trace_of_a_slow_mode_call_names_its_cause(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test run: another transaction holds the mode's row, so the switch-off tries again until it gives up. The
    trace of that call names the tries, and the one of the next call nothing of them."""
    task, _session_id = _on(ops)
    path = f"/v1/tasks/{task}/modes/coordinator"
    trace = _trace(monkeypatch)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
        trace()
        assert ops.scene.writer.browser.delete(path).status_code == 503
        held = re.search(r"(\d+) rolled back", trace())
    assert held is not None
    assert int(held[1]) >= 2
    trace()
    assert ops.scene.writer.browser.delete(path).status_code == 200
    freed = trace()
    assert " 0 rolled back" in freed
    assert not freed.startswith("0 statements")
