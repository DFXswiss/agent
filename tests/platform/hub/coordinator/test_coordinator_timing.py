"""U-HUB-coordinator (timing, ADR-1191, ADR-1417 section 5): `GET /v1/device/notices` and every path of `POST
/v1/device/notices/{id}` of the kind `coordinator` answer each call within the maximum in the hub's process, on a real
PostgreSQL, with 100 coordinator jobs listed (the list's maximum) beside the volume of the monitor notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 100 listed monitor notices, 220,000 delivered ones, 202,000
ended main sessions and 2,000 hosted orchestrators of other users), measured by the same timer around the hub app's
whole ASGI stack. Each task also keeps an older open pull request with an undelivered job of its own under the driver
state's `others` (ADR-1417 addendum "Every open pull request"), so the listing reads 200 jobs, two in each prompt, and
the outcome finds a job there too. Both are measured for sessions whose turn ended and, as a hub that leads lists their
jobs too (ADR-3486), for sessions whose turn runs, also when the report comes only after the turn the prompt went into,
beside `HISTORY` transitions of each session (`store._TRANSITIONS`). `delivered` is measured from an undelivered job
each time: the reset sets it undelivered again outside the timer. The reason of `start` is measured per statement and
per decision of the sweep (its own test), and so are the statements and the decision of a task with several open pull
requests (the addendum's own test) and the closing record a pass writes, the enrolment of the workgroups that lead
their pull requests (`hub.wg_hub_leads`), what a hub that leads reads and the reads of a task's sessions with the
reviews a review started (their own tests)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count as numbered
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.autofix import store as autofix
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import (
    carry,
    enrol,
    failing,
    jobs,
    machine,
    nextstep,
    nextstore,
    standstill,
    store,
    texts,
    withdraw,
)
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import HubPool, transaction
from agent_hub.http import maximum
from agent_hub.modes import catalog
from agent_hub.notices import coordinator as coordinator_notices
from agent_hub.openpulls import store as guard
from agent_hub.prflow.facts import time_limited
from agent_hub.pulls import handoff, overview
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import read_task
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _ended,
    _hidden_rerun,
    _now,
    _on,
    _pull,
    _session,
    _sweep,
    _tied,
)
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.monitorops.test_notices_timing import ENDED_SESSIONS, SEEDED, SESSIONS_SQL, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

JOBS = 100
JOBS_SEEDED = ("task_mode", "core_repo", "core_pull", "core_pull_task")
"""The tables of schema `hub` `_jobs` fills beside those of `_seed` (`SEEDED`), quieted with them."""


HISTORY = 2_001
"""Transitions of each session with a job whose report comes late (`_late`): 200,100 of the 100 sessions."""


def _late(owner: psycopg.Connection[Any]) -> None:
    """Each session of a job has `HISTORY` transitions, a turn every two seconds: the last but one turn ran when the job
    was ordered and ended a second later, and the newest one, a platform prompt's, began with the job (`_into_turn`)."""
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reason)"
        " SELECT s.id, 1000 + n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, t.at, t.at, 'platform_prompt'"
        " FROM hub.task_mode tm JOIN hub.session s ON s.task_id = tm.task_id AND s.depth = 0,"
        " generate_series(1, %(history)s) n, LATERAL (SELECT (tm.driver_state -> 'order' ->> 'at')::timestamptz"
        " + (n + 2 - %(history)s) * interval '1 second' AS at) t WHERE tm.mode = 'coordinator'",
        {"history": HISTORY},
    )


def _jobs(ops: Ops) -> None:
    """`JOBS` tasks with the mode on, each with its pull request in one listed repository and an idle main session
    on the measured device, swept once: each has its job `review_1` listed."""
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
    )
    for number in range(1, JOBS + 1):
        task, session = _on(ops)
        ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, mergeable, mergeable_head_sha, mergeable_current, created_at, updated_at, class, counted,"
            " merge_ready, release, read_at, written_by, changed_files, changed_files_head) VALUES (%s, %s, %s, %s,"
            " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, 'clean', %s, true, now(), now(),"
            " 'draft', true, false, false, now(), 'reconcile', 1, %s)",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
            f"{number:040x}",
            f"{number:040x}",
            f"{number:040x}",
        )
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, %s, %s, 'title', now())",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
            task,
        )
        _session(ops, session, "idle")
    assert _sweep(ops, _now(ops)) == JOBS


def _others(ops: Ops) -> None:
    """Each of the `JOBS` tasks also keeps an older open pull request with an undelivered job of its own under the
    driver state's `others` (ADR-1417 addendum "Every open pull request"): the listing and the delivery read them."""
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || jsonb_build_object('others', jsonb_build_object("
        " 'invented-org/invented-volume#' || ((driver_state ->> 'number')::int + 1000),"
        " jsonb_set(jsonb_set(driver_state, '{number}', to_jsonb((driver_state ->> 'number')::int + 1000)),"
        # a UUIDv7 of its own: the newest job's time and version bits, a new random tail
        " '{order,id}', to_jsonb(substr(driver_state -> 'order' ->> 'id', 1, 24) || substr(md5(random()::text), 1,"
        " 12))))) WHERE mode = 'coordinator'"
    )


@pytest.mark.timing
@pytest.mark.parametrize("turn", ["idle", "working", "late report"])
def test_the_coordinator_jobs_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, turn: str
) -> None:
    _seed(ops, owner, monkeypatch)
    _jobs(ops)
    if turn != "idle":  # only the jobs of a hub that leads reach a running turn
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,leads}', 'true')"
            " WHERE mode = 'coordinator'"
        )
    _others(ops)
    if turn == "working":
        led = "SELECT s.id::text FROM hub.session s JOIN hub.task_mode tm ON tm.task_id = s.task_id"
        for (session,) in ops.desk.rows(f"{led} WHERE tm.mode = 'coordinator' AND s.depth = 0"):
            _ended(ops, session, turn, _now(ops))
    if turn == "late report":
        _late(owner)
        for (session,) in ops.desk.rows(
            "SELECT s.id::text FROM hub.session s JOIN hub.task_mode tm ON tm.task_id = s.task_id"
            " WHERE tm.mode = 'coordinator' AND s.depth = 0"
        ):
            _session(ops, session, "working")
    owner.execute("ANALYZE hub.task_mode")
    # the seed's checkpoints and autovacuum before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING):
    # without it the x86_64 release runners measured `delivered (repeated)` at about 109 ms (staging a97edc83, run
    # 50267049231) where it takes 7 to 8 ms; with autovacuum started at once after the seed (`autovacuum_naptime` 1 s,
    # 4 cores) its vacuum of `hub.session` began as the measurement began
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, *JOBS_SEEDED, "session_transition")))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "coordinator"]
    # one answer holds at most 100 notices: the monitor's one prompt and 99 of the 100 sessions' prompts, each with the
    # jobs of the task's newest pull request and its older one
    assert (len(notices), len(listed)) == (100, JOBS - 1)
    assert {len(item["covers"]) for item in listed} == {2}
    job = {**listed[0], "covers": listed[0]["covers"][:1]}
    # a job of an older pull request of its task
    other = {**listed[1], "id": listed[1]["covers"][1], "covers": listed[1]["covers"][1:]}
    both = listed[2]  # as a device reports it: every job of the prompt

    def post(outcome: str, state: str, item: dict[str, Any]) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "coordinator", "outcome": outcome}
            body |= {"session_id": item["session_id"], "covers": item["covers"]}
            assert ok(device.post(f"/v1/device/notices/{item['id']}", json=body)) == {"state": state}

        return call

    def undelivered(item: dict[str, Any]) -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,delivered_at}', 'null')"
            " WHERE mode = 'coordinator' AND driver_state -> 'order' ->> 'id' = %s",
            item["covers"][0],
        )

    def other_undelivered(item: dict[str, Any]) -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode tm SET driver_state = jsonb_set(tm.driver_state, ARRAY['others', o.key, 'order',"
            " 'delivered_at'], 'null') FROM hub.task_mode t, jsonb_each(t.driver_state -> 'others') o"
            " WHERE tm.task_id = t.task_id AND tm.mode = 'coordinator' AND o.value -> 'order' ->> 'id' = %s",
            item["covers"][-1],
        )

    def both_undelivered() -> None:
        undelivered(both)
        other_undelivered(both)

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (coordinator)": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} coordinator held": (post("held", "open", job), lambda: None),
        "POST /v1/device/notices/{id} coordinator delivered": (
            post("delivered", "delivered", job),
            lambda: undelivered(job),
        ),
        "POST /v1/device/notices/{id} coordinator delivered (repeated)": (
            post("delivered", "delivered", job),
            lambda: None,
        ),
        "POST /v1/device/notices/{id} coordinator delivered (older pull request)": (
            post("delivered", "delivered", other),
            lambda: other_undelivered(other),
        ),
        "POST /v1/device/notices/{id} coordinator delivered (every job of the prompt)": (
            post("delivered", "delivered", both),
            both_undelivered,
        ),
    }
    _measure(ops, monkeypatch, routes)
    if turn == "late report":
        _late_statements(ops, both)


def _rows(ops: Ops) -> None:
    """Every job of `_jobs` and `_others` is one for the rows of the heavy runs that stands (`store.rows_waited`): the
    older pull requests are kept and linked too, and the facts of each say that its head waits for these rows alone."""
    order = '{"kind": "fix_checks", "reason": "rows_open", "run": null}'
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order}', driver_state -> 'order'"
        " || %s::jsonb) || '{\"step\": \"fixing\"}' WHERE mode = 'coordinator'",
        order,
    )
    _others(ops)
    for table in ("core_pull", "core_pull_task"):
        ops.desk.execute(
            f"INSERT INTO hub.{table} SELECT (jsonb_populate_record(p, jsonb_build_object('id', gen_random_uuid(),"
            f" 'number', p.number + 1000))).* FROM hub.{table} p"
        )
    kept = {
        "checks": "pending",
        "red_checks": False,
        "light_missing": False,
        "light_alone": {"red": False, "checks": "success"},
        checks.ROWS: checks.OPEN,
        "text": "x" * 4_000,  # facts as large as those of a long pull request
    }
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, %s, true, %s,"
        " GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p",
        Jsonb(kept),
        _now(ops),
    )


def _hidden(ops: Ops) -> None:
    """`JOBS` further tasks on the measured device whose newest pull request and an older one each keep a job `rerun`
    the facts hide, an hour older than every other job: the listing leaves them out before its limit."""
    at = store.in_ms(_now(ops)) - timedelta(hours=1)
    for number in range(5_000, 5_000 + JOBS):
        task, session = _on(ops)
        _session(ops, session, "idle")
        older = {store.key_of(REPO, number + JOBS): _hidden_rerun(number + JOBS, at)}
        value = {**_hidden_rerun(number, at), store.OTHERS: older}
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(value), task)


@pytest.mark.timing
def test_the_listing_of_jobs_for_the_rows_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The listing reads the kept facts of every job for the rows of the heavy runs once more (`store._ROWS_NOW`,
    ADR-3478): the whole route and that statement by itself, with 200 such jobs that stand (Review 1 of #4539), beside
    200 older hidden jobs `rerun` of `JOBS` further tasks (`_hidden`). Red while those counted for the limit: no job was
    listed."""
    _seed(ops, owner, monkeypatch)
    _jobs(ops)
    _rows(ops)
    _hidden(ops)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, *JOBS_SEEDED, "core_pull_facts")))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "coordinator"]
    assert len(notices) == 100
    assert sum(len(item["covers"]) for item in listed) >= JOBS - 1
    assert all(texts.ROWS_READ in item["text"] for item in listed)
    states = [
        (UUID(task), state)
        for task, value in ops.desk.rows(
            "SELECT task_id::text, driver_state FROM hub.task_mode WHERE mode = %s", store.MODE
        )
        for state in coordinator_notices._states(value)
        if state.hidden_since is None
    ]

    def standing() -> None:
        with transaction(ops.hub.pool) as connection:
            assert len(store.rows_waited(connection, states, _now(ops), triage=False)) == 2 * JOBS

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (jobs for the rows)": (lambda: ok(device.get("/v1/device/notices")), lambda: None)
    }
    _measure(ops, monkeypatch, routes)
    _timed((("_ROWS_NOW (200 jobs)", standing, lambda: None),))


def _late_statements(ops: Ops, item: dict[str, Any]) -> None:
    """The two statements that tell which turn a late report's jobs `item` went into, each below the maximum by
    itself."""
    mids = "SELECT (driver_state -> 'order' ->> 'mid')::boolean FROM hub.task_mode"
    [(mid,)] = ops.desk.rows(f"{mids} WHERE driver_state -> 'order' ->> 'id' = %s", item["covers"][0])
    assert mid is True  # the delivery read them: it went into the turn before its own

    def read(statement: Any, rows: int) -> None:
        with transaction(ops.hub.pool) as connection:
            assert len(connection.execute(statement, (item["session_id"],)).fetchall()) == rows

    _timed(
        (
            ("_TURN (late report)", partial(read, store._TURN, 1), lambda: None),
            ("_TRANSITIONS (late report)", partial(read, store._TRANSITIONS, 20), lambda: None),
        )
    )


LINKS = 50_000
"""Task links of other tasks in the repository of the measured task's link (the start reason's timing test)."""
CALLS = 200
BOUND_S = maximum.DEFAULT_SECONDS


@pytest.mark.timing
def test_the_start_reason_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The reason of `start` (ADR-1417 section 2, E-88): its one statement (`store.start_reason_of`, `_WHY`) and the
    whole decision of a task in `start` that writes its state and its audit row (`store.step`) each stay below the
    maximum in every one of `CALLS` calls (ADR-1191: every statement, measured with the wait for the pool's connection),
    with the measured task's link beside `LINKS` links of other tasks and a throttled reader with a failed read. The
    state is cleared outside the timer before each measured decision, so each one writes."""
    task, session = _on(ops)
    _session(ops, session, "working")
    repo = _tied(ops, task)
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    [(links,)] = ops.desk.rows("SELECT count(*) FROM hub.core_pull_task WHERE repo_id = %s", repo)
    assert links == LINKS + 1  # the volume is there before the measurement
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = now(),"
        " read_failure = 'rate_limited', read_failure_status = 403, read_failure_at = now(),"
        " read_failure_remaining = 0 WHERE id = %s",
        repo,
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_pull_task", "core_repo", "core_pull", "task_mode")))
    pool, task_id, now = ops.hub.pool, UUID(task), _now(ops)

    def reason() -> None:
        with transaction(pool) as connection:
            assert store.start_reason_of(connection, task_id)[:2] == ("read_throttled", "rate_limited")

    def decision() -> None:
        with transaction(pool) as connection:
            stepped = store.step(connection, task_id, now, None)
        assert stepped is not None
        assert stepped.step == "start"

    def cleared() -> None:
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = NULL WHERE task_id = %s", task)

    def kept() -> None:
        return None

    measured: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...] = (
        ("start_reason_of", reason, kept),
        ("step (start, written)", decision, cleared),
    )
    _timed(measured)


def _timed(measured: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...]) -> None:
    """Each call of `measured` `CALLS` times after its reset, outside the timer; every one below `BOUND_S`."""
    for name, call, reset in measured:
        spent: list[float] = []
        for _ in range(CALLS):
            reset()
            started = time.perf_counter()
            call()
            spent.append(time.perf_counter() - started)
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"


CLOSED = 10_000
"""Closed tasks whose mode is still on, each with the kept state of two pull requests: about six times the 1,625 tasks
production had in all on 2026-12-27 (`docs/platform/hub-call-inventory/V16.PR4177.md`)."""
CLOSED_SQL = (
    "WITH copied AS (INSERT INTO hub.task SELECT r.* FROM hub.task t, generate_series(1, %(closed)s) g,"
    " LATERAL jsonb_populate_record(NULL::hub.task, to_jsonb(t) || jsonb_build_object('id', gen_random_uuid(),"
    " 'number', t.number + 100000 + g, 'rank', t.rank || g::text || 'z', 'state', 'closed', 'status', 'completed',"
    " 'closed_at', now())) r"
    " WHERE t.id = (SELECT min(task_id::text)::uuid FROM hub.task_mode WHERE mode = %(mode)s) RETURNING id)"
    " INSERT INTO hub.task_mode SELECT r.* FROM copied c, hub.task_mode tm,"
    " LATERAL jsonb_populate_record(NULL::hub.task_mode, to_jsonb(tm) || jsonb_build_object('task_id', c.id)) r"
    " WHERE tm.mode = %(mode)s AND tm.task_id ="
    " (SELECT min(task_id::text)::uuid FROM hub.task_mode WHERE mode = %(mode)s)"
)
"""Copies of one of the tasks of `_jobs` and of its mode, closed (rows as `HOSTED_SQL` of the notices' test). They name
their status themselves (`task_status_closed`): the trigger `task_status`, which completes a closed task, does not run
for them."""


@pytest.mark.timing
def test_the_count_of_what_stands_still_is_measured_at_volume(ops: Ops, migrated_db: HubDatabase) -> None:
    """The one statement of the gauge `agent_hub_coordinator_standstill`, which the job `storage.textfile` runs every
    minute (ADR-1191 section 6): `JOBS` open tasks in the mode of a workgroup the hub leads, each late with its newest
    pull request and with the older one kept beside it and each with two failures that are shown, beside `CLOSED` closed
    ones of the same form, which count nothing. The slowest of `CALLS` calls, each with the wait for the pool's
    connection, is the row `WORK coordinator.standstill` of the response times, which alone judges it (ADR-3753)."""
    _jobs(ops)
    lead(ops.desk)  # only then do the kept states count
    failure = {"count": failing.LIMIT, "error": "KeyError", "since": "2026-12-31T08:00:00.000Z"}
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = driver_state || %s",
        Jsonb({"late": "silent", failing.FAILED: {failing.NEWEST: failure, failing.SHARED: failure}}),
    )
    _others(ops)
    with migrated_db.admin(autocommit=False) as admin, admin.transaction():
        # history, no writes of the hub: no trigger runs for it (`hub/sessions/test_task_works_timing.py`)
        admin.execute("SET LOCAL session_replication_role = replica")
        assert admin.execute(CLOSED_SQL, {"closed": CLOSED, "mode": store.MODE}).rowcount == CLOSED
    quiet(migrated_db, "hub.task_mode", "hub.task")
    slowest = 0.0
    for _ in range(CALLS):
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            found = standstill.measured(connection)
        slowest = max(slowest, time.perf_counter() - started)
        late = {machine.SILENT: 0, store.REVIEW_LATE: 2 * JOBS, store.LIGHT_LATE: 0}
        assert found == {**late, failing.STEP_FAILED: 2 * JOBS}
    figure("coordinator.standstill", slowest, f"{JOBS} open and {CLOSED} closed tasks")


OPEN = 5
"""Open pull requests of the measured task (the sweep's timing test of the addendum "Every open pull request")."""


@pytest.mark.timing
def test_a_task_with_several_open_pull_requests_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The sweep's statements of the addendum "Every open pull request" (Review 1 of #1958): the open pull requests of
    the task (`store.others`, `_OPEN`), the reason of a wait of exactly one of them (`store.start_reason_of` with
    `pull`, `_WHY` narrowed) and the whole decision of a task with `OPEN` open pull requests whose session's turn has
    ended, each read and decided with its own facts and given its first job (`store.step`), each below the maximum in
    every one of `CALLS` calls,
    beside `LINKS` links of other tasks in the repository and a reader that cannot read it (no facts: each wait reads
    its own reason). The state is cleared outside the timer before each measured decision, so each one decides every
    pull request afresh and writes."""
    task, session = _on(ops)
    _session(ops, session, "idle")
    repo = _tied(ops, task)  # the link of the task's pull request 41
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " mergeable, mergeable_head_sha, mergeable_current, created_at, updated_at, class, counted, merge_ready,"
        " release, read_at, written_by, changed_files, changed_files_head)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), 'clean', lpad(to_hex(n), 40, '0'), true, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile', 1, lpad(to_hex(n), 40, '0')"
        " FROM generate_series(41, %s) n ON CONFLICT DO NOTHING",
        (ops.desk.org, repo, 40 + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, n, %s, 'title', now() FROM generate_series(42, %s) n",
        (ops.desk.org, repo, task, 40 + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    ops.desk.execute("UPDATE hub.core_repo SET reader = 'not_configured', reconcile_seconds = NULL WHERE id = %s", repo)
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_pull_task", "core_repo", "core_pull", "task_mode")))
    pool, task_id, now = ops.hub.pool, UUID(task), _now(ops)
    with transaction(pool) as connection:
        newest = cast(tuple[Any, Any], store.facts(connection, task_id, None, now))[0]
    repo_id = UUID(repo)

    def opened() -> None:
        with transaction(pool) as connection:
            reads = store.others(connection, task_id, None, now, store.key_of(REPO, newest.number))
            assert len([read() for read in reads.values()]) == OPEN - 1

    def reason() -> None:
        with transaction(pool) as connection:
            assert store.start_reason_of(connection, task_id, (repo_id, 42))[:2] == ("read_failed", "not_configured")

    def decision() -> None:
        with transaction(pool) as connection:
            stepped = store.step(connection, task_id, now, None)
        assert stepped is not None
        assert stepped.step == "review_1"

    def cleared() -> None:
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = NULL WHERE task_id = %s", task)

    def kept() -> None:
        return None

    def broken() -> None:
        # the state of one of them cannot be read: every one is decided again in a savepoint of its own (`failing`)
        value = {store.OTHERS: {store.key_of(REPO, 42): {"step": "checks", "repo": REPO, "number": 42}}}
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(value), task)

    numbers = [41 + index for index in range(OPEN)]
    keys = [store.key_of(REPO, number) for number in numbers]
    named: dict[str, Any] = {"mode": store.MODE, "tasks": [], "repos": [repo_id] * OPEN, "numbers": numbers}

    def noted() -> None:
        with transaction(pool) as connection:
            assert connection.execute(jobs._NOTED_TASKS, named).fetchall() == [(task_id,)]

    def readied() -> None:
        with transaction(pool) as connection:
            assert store.readied(connection, task_id, now) == frozenset()

    def states() -> None:
        with transaction(pool) as connection:
            assert store._states_of(connection, task_id, keys) == dict.fromkeys(keys, "open")

    _timed(
        (
            ("the noted tasks (_NOTED_TASKS)", noted, kept),
            ("readied (_READIED)", readied, kept),
            ("the states of the kept pull requests (_STATES)", states, kept),
            ("others (_OPEN)", opened, kept),
            ("start_reason_of (one pull request)", reason, kept),
            (f"step ({OPEN} open pull requests, one that fails, written)", decision, broken),
            (f"step ({OPEN} open pull requests, written)", decision, cleared),
        )
    )
    [(value,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    # every older one was read, decided and given its first job in the same pass (ADR-3486)
    assert [item["order"]["kind"] for item in value[store.OTHERS].values()] == ["review_1"] * (OPEN - 1)
    # the state of a later pass: the newest one's job delivered and every older one kept with a delivered job of its own
    own = {**value, "order": {**value["order"], "delivered_at": value["order"]["at"], "session_id": session}}
    older = {
        store.key_of(REPO, number): {**own, "number": number, "head": f"{number:040x}"}
        for number in range(41, 40 + OPEN)
    }
    _transitions(owner, migrated_db, session, now)
    _kept_and_started(ops, owner, (task, repo, session), {**own, store.OTHERS: older}, now)


TRANSITIONS = 1_000_000
"""Transitions of other sessions in `hub.session_transition` (`TRANSITION_SESSIONS` sessions, every fifth `working`)
beside `OWN_TRANSITIONS` of the measured task's session, all before its jobs' delivery: the volume `store._ENTERED`
reads through the partial index `session_transition_working` (Review 1 of #2055 at 5bf1801)."""
TRANSITION_SESSIONS = 20_000
OWN_TRANSITIONS = 2_000


def _transitions(owner: psycopg.Connection[Any], migrated_db: HubDatabase, session: str, now: Any) -> None:
    """The transitions of other sessions and the measured session's earlier turns (`TRANSITIONS`), received before
    `now`, quieted before the timed calls."""
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) SELECT s.id, n,"
        " (ARRAY['working', 'idle', 'suspended', 'resuming', 'idle'])[1 + n %% 5], %s - make_interval(secs => n),"
        " %s - make_interval(secs => n) FROM (SELECT gen_random_uuid() AS id FROM generate_series(1, %s)) s,"
        " generate_series(1, %s) n",
        (now, now, TRANSITION_SESSIONS, TRANSITIONS // TRANSITION_SESSIONS),
    )
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) SELECT %s,"
        " 1000 + n, (ARRAY['idle', 'working'])[1 + n %% 2], %s - make_interval(secs => 3600 + n),"
        " %s - make_interval(secs => 3600 + n) FROM generate_series(1, %s) n",
        (session, now, now, OWN_TRANSITIONS),
    )
    [(count,)] = owner.execute("SELECT count(*) FROM hub.session_transition").fetchall()
    assert count >= TRANSITIONS + OWN_TRANSITIONS  # the volume is there before the measurement
    quiet(migrated_db, "hub.session_transition")


def _kept_and_started(
    ops: Ops, owner: psycopg.Connection[Any], ids: tuple[str, str, str], value: dict[str, Any], now: Any
) -> None:
    """The decisions of `test_a_task_with_several_open_pull_requests_stays_below_the_maximum` beyond its open pull
    requests: a kept one closed and a kept one whose link is gone (each from the decided state `value`) while their
    delivered jobs hold (no `working` after the delivery: each runs `store._ENTERED`) and after the session's `working`,
    and a pass whose wake starts a main session."""
    task, repo, session = ids
    pool, task_id = ops.hub.pool, UUID(task)
    online = ops.hub.app.state.hub.config.device_online_seconds
    elsewhere, _elsewhere_session = ops.session()

    def started() -> None:
        with transaction(pool) as connection:
            stepped = store.step(connection, task_id, now, None, online_seconds=online, effects=Effects())
        assert stepped is not None
        assert stepped.step == "review_1"

    def without_session() -> None:
        # the task's main sessions, the started one too, move to another task: the next decision starts one again
        ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE task_id = %s AND depth = 0", elsewhere, task)
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = NULL WHERE task_id = %s", task)

    # beside the decided state, a kept one whose link is gone: a pull request the hub does not keep for the task (the
    # links are append-only, so a kept state of a pull request without a link stands for it)
    gone = "invented-org/invented-gone#7"
    before = {**value, store.OTHERS: {**value[store.OTHERS], gone: value[store.OTHERS][store.key_of(REPO, 42)]}}

    def restored() -> None:
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(before), task)

    def kept_one() -> None:
        with transaction(pool) as connection:
            assert store.step(connection, task_id, now, None) is not None

    # a kept one merged or closed (`_ONE`, then its facts and its decision `closed`) and one whose link is gone (it
    # drops, as `_STATES` does not find it), decided afresh from the state before each time (Review 1, round 6)
    owner.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s AND number = 42", (repo,))

    def held() -> None:
        with transaction(pool) as connection:
            store.step(connection, task_id, now, None)  # every kept job holds: nothing is decided `closed` or dropped

    _timed(((f"step ({OPEN} pull requests, a kept one closed, one whose link is gone, held)", held, restored),))
    [(waiting,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    for key in (store.key_of(REPO, 42), gone):
        assert waiting[store.OTHERS][key] == before[store.OTHERS][key]
    # the session's `working` after the delivery: the holds end, the closed one is decided and the gone one drops
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " VALUES (%s, 100000, 'working', %s + interval '1 second', %s + interval '1 second')",
        (session, now, now),
    )
    _timed(((f"step ({OPEN} pull requests, a kept one closed, one whose link is gone)", kept_one, restored),))
    [(after,)] = ops.desk.rows("SELECT driver_state FROM hub.task_mode WHERE task_id = %s", task)
    assert machine.State.of(after[store.OTHERS][store.key_of(REPO, 42)]).step == "closed"
    assert gone not in after[store.OTHERS]
    # a pass whose wake starts a session: every read before it, only the write and the rows after it (Review 1, round 5)
    _timed(((f"step ({OPEN} open pull requests, a start)", started, without_session),))
    [(woken,)] = ops.desk.rows("SELECT driver_state -> 'order' ->> 'woken' FROM hub.task_mode WHERE task_id = %s", task)
    assert woken is not None


KEPT = 20
"""Pull requests kept under the driver state's `others` of the measured task (the carried runs' timing test)."""
_CARRIED_BEFORE = (
    "SELECT tm.driver_state->'carry' FROM hub.core_pull p JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id"
    " AND ct.number = p.number JOIN hub.task_mode tm ON tm.task_id = ct.task_id AND tm.mode = %s"
    " WHERE p.repo_id = %s AND p.number = %s AND tm.driver_state->>'head' = p.head_sha"
    " AND tm.driver_state->>'number' = p.number::text"
)
"""`carry._CARRIED` before #1958 (the driver state's own pull request only), measured beside it for the figures before
and after of the call behind it (`POST /v1/device/pr-outcomes`, V9 of `docs/platform/hub-call-inventory.md`)."""


@pytest.mark.timing
def test_the_carried_runs_of_a_kept_pull_request_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`carry.carried_runs` (`carry._CARRIED`, behind `POST /v1/device/pr-outcomes` through `carry.covered` and
    `agent_hub.tasks.obligations`, V9) of a merged pull request kept under `others` of a task in the mode with `KEPT`
    kept pull requests, each with two carried runs, beside `LINKS` links of other tasks in the repository: below the
    maximum in every one of `CALLS` calls, and the statement before #1958 (`_CARRIED_BEFORE`, which reads the driver
    state's own pull request only) measured the same way for comparison (ADR-1191 section 6)."""
    task, _session_id = _on(ops)
    repo = _tied(ops, task)  # the link of the task's pull request 41, the measured one
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 41,"
        " 'Invented change', 'dev-one', false, 'merged', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        (str(uuid7()), ops.desk.org, repo, "c" * 40),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    now = _now(ops)
    carried = [
        machine.Carry(run, "carried", "a" * 40, 300 + run, store.in_ms(now), "tree", "1" * 40).json() for run in (1, 2)
    ]

    def kept(number: int, head: str) -> dict[str, Any]:
        state = machine.State(step="closed", repo=REPO, number=number, head=head, since=store.in_ms(now))
        return {**state.json(now), "carry": carried}

    others = {store.key_of(REPO, 41 + n): kept(41 + n, f"{41 + n:040x}") for n in range(1, KEPT)}
    others[store.key_of(REPO, 41)] = kept(41, "c" * 40)
    newest = machine.State(step="review_1", repo=REPO, number=99, head="9" * 40, since=store.in_ms(now))
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s",
        Jsonb({**newest.json(now), store.OTHERS: others}),
        task,
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_pull_task", "core_repo", "core_pull", "task_mode")))
    pool, repo_id = ops.hub.pool, UUID(repo)

    def runs() -> None:
        with transaction(pool) as connection:
            assert carry.carried_runs(connection, repo_id, 41) == frozenset({1, 2})

    def before() -> None:
        with transaction(pool) as connection:
            assert connection.execute(_CARRIED_BEFORE, (store.MODE, repo_id, 41)).fetchall() == []  # kept: not found

    def unchanged() -> None:
        return None

    _timed(
        (("carried_runs (before #1958)", before, unchanged), ("carried_runs (a kept pull request)", runs, unchanged))
    )


RECORDS = 200_000
"""Closing records of other pull requests of the measured task's repository in `hub.pull_record` (the closing
record's timing test)."""


@pytest.mark.timing
def test_the_closing_record_of_a_pass_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The closing record of a pass (`store._closing_records`, docs/platform/pull-request-records.md, "Closing and
    notice records"), with the switches of the test hub (every one on): a new closing job at a new head each call
    writes its record (`hub_records.INSERT_BY_NAME`, by the repository's listed name, the pull request's key and the
    task's primary key), and the same job at a head that has its record writes none (`ON CONFLICT DO NOTHING` on
    `pull_record_closing_once`), each below the maximum in every one of `CALLS` calls (ADR-1191: every statement,
    measured with the wait for the pool's connection), beside `RECORDS` closing records of other pull requests and
    `LINKS` links of other tasks in the repository."""
    task, _session_id = _on(ops)
    repo = _pull(ops, task)
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, task_id, at, codes)"
        " SELECT gen_random_uuid(), t.org_id, t.wg_id, %s, 1000 + n, 'closing', lpad(to_hex(n), 40, '0'), t.id,"
        " now(), ARRAY['finished'] FROM hub.task t, generate_series(1, %s) n WHERE t.id = %s",
        (repo, RECORDS, task),
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_pull_task", "core_repo", "core_pull", "pull_record")))
    pool, task_id, now = ops.hub.pool, UUID(task), _now(ops)
    switches = ops.hub.app.state.hub.config.features
    heads = iter(f"{n:040x}" for n in range(1, CALLS + 1))
    head = ""  # each written call takes the next head in its reset; the calls after them repeat the last one

    def decided(at: str) -> list[store.Decision]:
        job = machine.Order(id=UUID(uuid7()), kind=machine.CLOSING, head=at, at=now, recorded=True)
        state = machine.State(step=machine.CLOSING, repo=REPO, number=NUMBER, head=at, order=job)
        return [store.Decision(None, {}, machine.State(), state)]

    def recorded() -> None:
        with transaction(pool) as connection:
            failures = failing.Failures.of(connection, task_id, None, now)
            name = store.key_of(REPO, NUMBER)
            made = decided(head)
            found = store._closing_records(connection, task_id, made, switches, now, name=name, failures=failures)
            assert found == made

    def new_head() -> None:
        nonlocal head
        head = next(heads)

    def kept() -> None:
        return None

    _timed((("_closing_records (written)", recorded, new_head), ("_closing_records (head recorded)", recorded, kept)))
    [(count,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.pull_record WHERE repo_id = %s AND number = %s AND kind = 'closing'", repo, NUMBER
    )
    assert count == CALLS  # one record per new head, none for the head that has its record


@pytest.mark.timing
def test_the_enrolment_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub leads every pull request of a workgroup whose setting is on (`hub.wg_hub_leads`,
    `agent_hub.coordinator.enrol`): the statement that finds the tasks to lead beside `LINKS` links and `LINKS` closed
    pull requests of other tasks and `JOBS` open ones whose task has the mode - while no workgroup leads (every pass of
    the sweep runs it), while `WORKGROUPS` other workgroups have a row, every second one on, and while the task's
    workgroup leads - and the whole transaction that switches the mode on for one task, each in every one of `CALLS`
    calls. The mode is removed outside the timer before each measured switch-on."""
    _jobs(ops)
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, LINKS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, 'Invented change', 'dev-one', false, 'merged', 'develop',"
        " 'feature', %s, now(), now(), 'draft', false, false, false, now(), 'reconcile'"
        " FROM generate_series(1, %s) n",
        (ops.desk.org, repo, "e" * 40, LINKS),
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_pull_task", "core_repo", "core_pull", "task_mode", "task")))
    pool, task_id = ops.hub.pool, UUID(task)
    context = SimpleNamespace(pool=pool, clock=ops.hub.app.state.hub.clock)
    mode = cast(Any, catalog.find(store.MODE, False))

    def found() -> None:
        with transaction(pool) as connection:
            assert enrol.wanted(connection) == [task_id]

    def nobody() -> None:
        with transaction(pool) as connection:
            assert enrol.wanted(connection) == []

    def switched() -> None:
        assert enrol._switch_on(context, task_id, mode, Effects())

    def removed() -> None:
        ops.desk.execute("DELETE FROM hub.task_mode WHERE task_id = %s", task)

    _timed((("wanted (no workgroup leads)", nobody, lambda: None),))
    owner.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at)"
        " SELECT gen_random_uuid(), %s, n %% 2 = 0, %s, now() FROM generate_series(1, %s) n",
        (ops.desk.org, ops.desk.scene.admin.id, WORKGROUPS),
    )
    quiet(migrated_db, "hub.wg_hub_leads")
    _timed((("wanted (other workgroups lead)", nobody, lambda: None),))
    lead(ops.desk)
    _timed((("wanted", found, lambda: None), ("switch on", switched, removed)))


ENROLLED = 20_000
"""Tasks of other workgroups in the mode, switched on by the hub (the way back's timing test)."""
_ENROLLED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number, status_at,
  rank)
SELECT md5('led-' || n)::uuid, %(org)s, md5('led-wg-' || (n %% 100))::uuid, %(owner)s, 'idle', now(), now(), now(),
  1000000 + n, now(), 'a' || lpad(n::text, 8, '0') || '1' FROM generate_series(1, %(count)s) n;
INSERT INTO hub.task_mode (task_id, wg_id, mode, version, state, chosen_by, way, changed_at, driver_state)
SELECT md5('led-' || n)::uuid, md5('led-wg-' || (n %% 100))::uuid, 'coordinator', 1, 'on', %(owner)s, 'hub', now(),
  %(state)s FROM generate_series(1, %(count)s) n;
INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at)
SELECT md5('led-wg-' || n)::uuid, %(org)s, true, %(owner)s, now() FROM generate_series(0, 99) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, %(repo)s, 1000 + n, md5('led-' || n)::uuid, 'title', now()
  FROM generate_series(1, %(count)s) n;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, %(repo)s, {NUMBER}, md5('led-' || n)::uuid, 'title', now() - interval '1 hour'
  FROM generate_series(1, {JOBS}) n
"""
"""The links of the measured pull request are older than its own task's, so that task stays the responsible one."""


def _led_beside(ops: Ops, migrated_db: HubDatabase, task: str, repo: str) -> tuple[datetime, machine.State]:
    """The rows of the way back's timing test, the task in the mode by the hub and its workgroup's setting off again:
    the time and the state of the measured pull request in the driver state of every other task."""
    kept = {store.key_of(REPO, 100 + n): {"repo": REPO, "number": 100 + n, "head": f"{n:040x}"} for n in range(KEPT)}
    now = _now(ops)
    state = machine.State(step="review_1", repo=REPO, number=NUMBER, head=HEAD, since=store.in_ms(now))
    named = {"org": ops.desk.org, "owner": ops.scene.writer.id, "repo": repo, "count": ENROLLED}
    with statement_budget.fixture_setup("volume"), migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")  # rows of the past: no trigger runs for them
        for statement in _ENROLLED.split(";"):
            admin.execute(statement, {**named, "state": Jsonb({**state.json(now), store.OTHERS: kept})})
    lead(ops.desk)
    assert enrol._switch_on(
        SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.app.state.hub.clock),
        UUID(task),
        cast(Any, catalog.find(store.MODE, False)),
        Effects(),
    )
    lead(ops.desk, enabled=False)
    tables = ("task", "task_mode", "wg_hub_leads", "core_pull_task", "core_pull", "core_repo", "core_pull_order")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    return now, state


@pytest.mark.timing
def test_the_way_back_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1417, addendum "The way back": the page of the withdrawal and the switch-off of one task
    (`coordinator.withdraw`), the states other tasks keep and whether one is still awaited (`store._elsewhere`,
    `store._awaited`), whether the hub stopped leading a pull request (`openpulls.store._left_by_hub`), whether it leads
    it for another task (`openpulls.store._held`), whether a session still works on the conflict job of a task that left
    the mode (`store.still_fixing`), and what a noted task that left the mode makes due: the pull requests
    to tell of (`openpulls.store.owed`) and the tasks that share one (`jobs._NOTED_TASKS`). Each in every one of `CALLS`
    calls: beside `ENROLLED` tasks of workgroups that lead, each with a driver state of `KEPT` other pull requests,
    `JOBS` of them with the measured pull request too."""
    task, session = ops.session()
    repo = _pull(ops, task)
    now, state = _led_beside(ops, migrated_db, task, repo)
    pool, task_id = ops.hub.pool, UUID(task)
    context = SimpleNamespace(pool=pool, clock=ops.hub.app.state.hub.clock)
    found = SimpleNamespace(repo=REPO, number=NUMBER, head=HEAD)
    monkeypatch.setattr(withdraw, "wake", lambda *_args, **_options: None)

    def page() -> None:
        assert list(withdraw._pages(context)) == [(task_id, UUID(ops.desk.wg))]

    def switched() -> None:
        assert withdraw._switch_off(context, task_id, Effects())

    def on_again() -> None:
        ops.desk.execute("UPDATE hub.task_mode SET state = 'on', reason = NULL WHERE task_id = %s", task)

    def taken() -> None:
        with transaction(pool) as connection:
            elsewhere = store._elsewhere(connection, task_id)
        assert store._taken_from(elsewhere, cast(Any, found), None, now) == state

    def awaited() -> None:
        with transaction(pool) as connection:
            assert not store._awaited(connection, task_id, state.json(now))  # the others hold it already

    def left() -> None:
        with transaction(pool) as connection:
            assert guard._left_by_hub(connection, pulled)

    def held() -> None:
        with transaction(pool) as connection:
            row = cast(Any, read_task(connection, task_id))
            step, _newest = guard._held(connection, row, now, pulled)
        assert step is not None  # the hub drives it for one of the others
        assert step.why == "working"

    def owed() -> None:
        with transaction(pool) as connection:
            assert guard.owed(connection, [task_id]) == ({(UUID(repo), NUMBER): {task_id}}, [])

    def sharing() -> None:
        noted = {"mode": store.MODE, "tasks": [task_id], "repos": [], "numbers": []}
        with transaction(pool) as connection:
            assert len(connection.execute(jobs._NOTED_TASKS, noted).fetchall()) == JOBS

    def fixing() -> None:
        with transaction(pool) as connection:
            assert store.still_fixing(connection, pulled.pull_id, now)

    def unchanged() -> None:
        return None

    _timed(
        (
            ("withdraw._PAGE", page, unchanged),
            ("withdraw._switch_off", switched, on_again),
            ("store._elsewhere", taken, unchanged),
            ("store._awaited", awaited, unchanged),
        )
    )
    given = machine.Order(
        id=UUID(uuid7()),
        kind=machine.CONFLICT,
        head=HEAD,
        at=store.in_ms(now),
        delivered_at=store.in_ms(now),
        session_id=UUID(session),
        leads=True,
    )
    job = machine.State(step=machine.CONFLICT, repo=REPO, number=NUMBER, head=HEAD, since=given.at, order=given)
    ops.desk.execute(
        "UPDATE hub.task_mode SET state = 'off', driver_state = %s WHERE task_id = %s", Jsonb(job.json(now)), task
    )
    ops.desk.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s", task, repo)
    with transaction(pool) as connection:
        pulled = cast(guard.Pull, guard.read_pull(connection, UUID(repo), NUMBER))
    _timed(
        (
            ("openpulls._left_by_hub", left, unchanged),
            ("openpulls._held", held, unchanged),
            ("store.still_fixing", fixing, unchanged),
            ("openpulls.owed", owed, unchanged),
            ("jobs._NOTED_TASKS (a task that left the mode)", sharing, unchanged),
        )
    )


REVIEWS, MANY_REVIEWS = 20, 1_000
"""Resting review subagents of each task of `_jobs` and of the measured one, each with one running review subagent of
its own (the lanes' timing test)."""
SUBAGENT_TRANSITIONS = 20
SUBAGENTS_SQL = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
    " agent_profile, agent_path) SELECT gen_random_uuid(), p.task_id, p.org_id, p.wg_id, p.owner_id, p.id, p.depth + 1,"
    " %(state)s, %(now)s, jsonb_build_object('name', 'review', 'operations', '[]'::jsonb, 'reads', 'all'),"
    " concat_ws('.', p.agent_path, n) FROM hub.session p CROSS JOIN generate_series(1, %(count)s) n"
    " WHERE p.task_id = ANY(%(tasks)s) AND p.depth = %(depth)s"
)


def _lanes(owner: psycopg.Connection[Any], tasks: list[UUID], reviews: int, now: Any) -> None:
    """Each of the tasks has `reviews` resting review subagents, each with a running one of its own (`REVIEWS`), and
    each of them `SUBAGENT_TRANSITIONS` transitions."""
    for depth, state, count in ((0, "idle", reviews), (1, "working", 1)):
        owner.execute(SUBAGENTS_SQL, {"tasks": tasks, "depth": depth, "state": state, "count": count, "now": now})
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) SELECT s.id, n,"
        " CASE WHEN n %% 2 = 1 THEN 'working' ELSE 'idle' END, %s, %s FROM hub.session s"
        " CROSS JOIN generate_series(1, %s) n WHERE s.task_id = ANY(%s) AND s.depth > 0",
        (now, now, SUBAGENT_TRANSITIONS, tasks),
    )


@pytest.mark.timing
def test_the_sessions_with_their_lanes_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The two statements that tell a review a review started (`store.Subagent.lane`), each within the maximum in every
    one of `CALLS` calls (ADR-1191 section 6), with their plans printed: the subagents of one task as the machine
    reads them (`store._SUBAGENTS`), 2,000 with 1,000 lanes; and the sessions of a page of `nextstore.PAGE` tasks as
    the job of the pull request pages reads them (`nextstep._SESSIONS`), every task with a job that rests, 40
    subagents and 20 running lanes, the most this statement reads for each. Beside them `ENDED_SESSIONS` ended
    sessions of other tasks and `TRANSITIONS` transitions of other sessions."""
    _jobs(ops)
    task, session = _on(ops)
    now = _now(ops)
    tasks = [UUID(str(row[0])) for row in ops.desk.rows("SELECT task_id FROM hub.task_mode WHERE task_id <> %s", task)]
    _lanes(owner, tasks, REVIEWS, now)
    _lanes(owner, [UUID(task)], MANY_REVIEWS, now)
    owner.execute(SESSIONS_SQL, (ENDED_SESSIONS, False, session))
    [(count,)] = ops.desk.rows("SELECT count(*) FROM hub.session")
    assert count >= ENDED_SESSIONS + 2 * (JOBS * REVIEWS + MANY_REVIEWS)  # the volume is there before the measurement
    _transitions(owner, migrated_db, session, now)
    quiet(migrated_db, "hub.session", "hub.task_mode")
    page = tasks[: nextstore.PAGE]
    mains = ops.desk.rows("SELECT id FROM hub.session WHERE depth = 0 AND task_id = ANY(%s)", page)
    paged = {
        "tasks": page,
        "resting": page,
        "quiet": list(store.QUIET),
        "named": [UUID(str(row[0])) for row in mains],
        "moved": now - machine.FIX_WAIT,
    }
    pool = ops.hub.pool

    def subagents() -> None:
        with transaction(pool) as connection:
            found = store._subagents(connection, UUID(task))
        assert (len(found), sum(one.lane for one in found.values())) == (2 * MANY_REVIEWS, MANY_REVIEWS)

    def sessions() -> None:
        with transaction(pool) as connection:
            connection.execute(overview.NO_JIT)  # as the job of the pages (`nextstore._written`)
            rows = connection.execute(nextstep._SESSIONS, paged).fetchall()
        assert (len(rows), sum(row[-1] for row in rows)) == (len(page) * (1 + 2 * REVIEWS), len(page) * REVIEWS)

    asked: tuple[tuple[str, str, Any], ...] = (
        ("_SUBAGENTS", store._SUBAGENTS, (list(store.QUIET), UUID(task))),
        ("_SESSIONS", nextstep._SESSIONS, paged),
    )
    for name, statement, params in asked:
        with transaction(pool) as connection:
            connection.execute(overview.NO_JIT)
            lines = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {statement}", params).fetchall()
        plan = "\n".join(str(line) for (line,) in lines)
        print(f"\n{name}:\n{plan}")
        assert "Seq Scan on session" not in plan  # neither the sessions nor their transitions are read as a whole
    _timed((("_SUBAGENTS (2,000)", subagents, lambda: None), ("_SESSIONS (a page)", sessions, lambda: None)))


WORKGROUPS = 10_000
"""Other workgroups with the setting `hub.wg_hub_leads`, every second one on (the enrolment's timing test)."""
RED = 30_000
"""Red check runs of other heads, orders of auto-fix for other pull requests and ended operations of other tasks beside
the measured ones (the timing test of what a hub that leads reads)."""
RED_OF_HEAD = 300
"""Red check runs of the measured head."""
OPERATIONS = 1_000
"""Ended operations of the measured task."""


def _leading(pool: HubPool, pull_id: UUID, led: bool) -> None:
    """Whether auto-fix leaves the pull request's conflict to the machine (`store.leading`), as `led` says: one
    statement (`store._LEADING`), which reads the setting of the task's workgroup as a column of its row, so it runs
    the same once the workgroup leads no longer."""
    with transaction(pool) as connection:
        assert store.leading(connection, pull_id) is led


def _step_row(pool: HubPool, task_id: UUID, leads: bool) -> None:
    """The mode's row of a decision with the setting of the task's workgroup (`store.STEP_ROW`), as `leads` says."""
    with transaction(pool) as connection:
        row = connection.execute(store.STEP_ROW, (task_id, store.MODE)).fetchone()
    assert row is not None
    assert row[7] is leads


def _read_links(pool: HubPool, task_id: UUID) -> None:
    """The read of what a review works on (ADR-3364): no link of the task has such a role, so it passes them all."""
    with transaction(pool) as connection:
        assert connection.execute(store._WRITTEN, (task_id, list(store.READING_ROLES))).fetchall() == []


def _writes(pool: HubPool, repo: handoff.Repo) -> tuple[tuple[str, Callable[[], None], Callable[[], None]], ...]:
    """The write of a delivered check run of the measured head (`handoff.write_check`): of a new check, of a newer run
    of a check the hub holds, and of a run it holds."""
    numbers = numbered(1_000_000)

    def write(name: str, run: int) -> None:
        now = datetime.now(UTC)
        check = handoff.Check("check_run", HEAD, name, "completed", "success", run, now, None, now, 1)
        with transaction(pool) as connection:
            assert handoff.write_check(connection, repo, check, now)

    def new() -> None:
        number = next(numbers)
        write(f"new-{number}", number)

    def unchanged() -> None:
        return None

    return (
        ("write_check of a new check", new, unchanged),
        ("write_check of a newer run of a check", lambda: write("again", next(numbers)), unchanged),
        ("write_check of a run the hub holds", lambda: write("held", 999_999), unchanged),
    )


@pytest.mark.timing
def test_what_a_hub_that_leads_reads_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The statements of a hub that leads the pull requests of the workgroup (`hub.wg_hub_leads`) the machine runs for
    each pull request (`store._led`) and auto-fix asks before each order (`store.leading`), and the mode's row of a
    decision that reads the setting (`store.STEP_ROW`), each in every one of `CALLS` calls, `leading` and `STEP_ROW`
    also once the workgroup leads no longer, and the write of a delivered check run (`_writes`): beside `LINKS` links
    and `LINKS` pull requests of other tasks, `RED` red check runs of other heads and `RED_OF_HEAD` of the measured one,
    `RED` orders of auto-fix for other pull requests and 200 earlier ones of the measured one, `RED` ended operations of
    other tasks and `OPERATIONS` of the measured one with as many pushes, and `JOBS` other tasks in the mode; the
    measured task keeps `KEPT` other pull requests in its driver state, and `JOBS` tasks in the mode name the measured
    one too."""
    _jobs(ops)
    task, session_id = _on(ops)
    repo = _pull(ops, task, mergeable="conflict")
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    org, link = ops.desk.org, "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
    owner.execute(
        f"{link} SELECT gen_random_uuid(), %s, %s, 1000 + n, gen_random_uuid(), 'title', now()"
        " FROM generate_series(1, %s) n",
        (org, repo, LINKS),
    )
    owner.execute(
        f"{link} SELECT gen_random_uuid(), %s, %s, %s, task_id, 'title', now() FROM hub.task_mode WHERE task_id <> %s",
        (org, repo, NUMBER, task),
    )
    owner.execute(  # the heads the task's session wrote (`store._WRITTEN`)
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT v.id, %s, %s, 1000 + v.n, %s, %s, v.id, 'pushed', 'operation', now() - interval '1 day' / v.n"
        " FROM (SELECT gen_random_uuid() AS id, n FROM generate_series(1, %s) n) v",
        (org, repo, task, session_id, OPERATIONS),
    )
    # the trigger `core_pull_task_claims` made the task of the newest title link the responsible one
    owner.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE id = %s", (task, pull_id))
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, 1000 + n, 'Invented change', 'dev-one', false, 'open', 'develop',"
        " 'feature', lpad(to_hex(n), 40, '0'), now(), now(), 'draft', false, false, false, now(), 'reconcile'"
        " FROM generate_series(1, %s) n",
        (org, repo, LINKS),
    )
    check = (
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s,"
    )
    red = " 'check_run', 'CI', 'check-' || n, 'completed', 'cancelled', n, now() FROM generate_series(1, %s) n"
    owner.execute(f"{check} lpad(to_hex(n), 40, '0'),{red}", (org, repo, RED))
    owner.execute(f"{check} %s,{red}", (org, repo, HEAD, RED_OF_HEAD))
    fix = (
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at)"
        " SELECT gen_random_uuid(),"
    )
    owner.execute(
        f"{fix} id, org_id, %s, head_sha, %s, 'develop', 'ordered', now() FROM hub.core_pull"
        " WHERE repo_id = %s AND number > 1000 LIMIT %s",
        (task, "b" * 40, repo, RED),
    )
    owner.execute(
        f"{fix} %s, %s, %s, lpad(to_hex(n), 40, '0'), %s, 'develop', 'superseded', now()"
        " FROM generate_series(1, 200) n",
        (pull_id, org, task, "b" * 40),
    )
    for whose, count in (("gen_random_uuid()", RED), ("s.task_id", OPERATIONS)):
        owner.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            f" created_at, finished_at) SELECT gen_random_uuid(), s.org_id, s.wg_id, {whose}, s.id, s.device_id,"
            " s.owner_id, 'github.push', 'succeeded', now(), now() FROM hub.session s, generate_series(1, %s) n"
            " WHERE s.id = %s",
            (count, session_id),
        )
    kept = {store.key_of(REPO, 100 + n): {"repo": REPO, "number": 100 + n, "head": f"{n:040x}"} for n in range(KEPT)}
    own = {"repo": REPO, "number": NUMBER, "head": HEAD, "step": "review_1", store.OTHERS: kept}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(own), task)
    lead(ops.desk)
    tables = ("core_pull_task", "core_repo", "core_pull", "task_mode", "core_check", "pr_fix", "operation", "task")
    quiet(migrated_db, *(f"hub.{table}" for table in (*tables, "wg_hub_leads")))
    pool, task_id, repo_id = ops.hub.pool, UUID(task), UUID(repo)
    built = {"check_details": {"time_limit": list(range(1, RED_OF_HEAD + 1)), "helpers": []}}

    def limited() -> None:
        with transaction(pool) as connection:
            assert len(time_limited(connection, repo_id, HEAD, "develop", built)) == RED_OF_HEAD

    def repairing() -> None:
        with transaction(pool) as connection:
            assert not autofix.repairing(connection, pull_id, HEAD, conflict=True)

    def checking() -> None:
        with transaction(pool) as connection:
            assert store.checking(connection, repo_id, HEAD) == {"checking": False, "checked_at": None}

    def worked() -> None:
        """Every operation of the task ended just now, and each one is tied to the pull request pushed last."""
        with transaction(pool) as connection:
            working = store.working_of(connection, task_id, datetime.now(UTC))
        work = store.work_on(working, store.key_of(REPO, 1000 + OPERATIONS))
        assert work.operated_at is not None

    def pulls(statement: str) -> None:
        with transaction(pool) as connection:
            assert connection.execute(statement, (task_id,)).fetchall()

    def unchanged() -> None:
        return None

    _timed(
        (
            ("checking", checking, unchanged),
            *_writes(pool, handoff.Repo(repo_id, UUID(str(org)), None, frozenset())),
            ("leading", partial(_leading, pool, pull_id, True), unchanged),
            ("time_limited", limited, unchanged),
            ("repairing", repairing, unchanged),
            ("working_of and work_on", worked, unchanged),
            ("the links of what the task's reviews read", partial(_read_links, pool, task_id), unchanged),
            ("the task's pull request (_PULL, one task alone)", partial(pulls, store._PULL), unchanged),
            ("the task's open pull requests (_OPEN, one task alone)", partial(pulls, store._OPEN), unchanged),
            ("the mode's row with the setting (STEP_ROW)", partial(_step_row, pool, task_id, True), unchanged),
        )
    )
    lead(ops.desk, enabled=False)
    _timed(
        (
            ("leading (the workgroup leads no longer)", partial(_leading, pool, pull_id, False), unchanged),
            ("STEP_ROW (the workgroup leads no longer)", partial(_step_row, pool, task_id, False), unchanged),
        )
    )
