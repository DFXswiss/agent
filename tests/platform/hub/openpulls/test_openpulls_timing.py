"""U-HUB-openpulls (timing, ADR-1191, ADR-1517): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` of the kind `pull` answer each call within the maximum in the hub's process, on a real
PostgreSQL, with 100 orders of the guard listed beside the volume of the monitor notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 100 listed monitor notices, 220,000 delivered ones, 202,000
ended main sessions and 2,000 hosted orchestrators of other users) and `ENDED_ORDERS` undelivered orders of sessions
that ended (they stay stored, E-66, and the listing must not read them), measured by the same timer around the hub
app's whole ASGI stack. `delivered` is measured from an undelivered order each time: the reset sets it undelivered
again outside the timer. The notice record the guard's sweep writes with an order or a count is measured per call
(its own test), and so are the two statements that find and take back the orders of formerly responsible tasks, and
every statement that asks for the word that the hub stopped leading."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import store as attention_store
from agent_hub.attention.derive import BEFORE_4759
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.openpulls import jobs, store, wakes
from agent_hub.records import kinds
from agent_hub.sessions.taskstate import read_task
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _measure, _seed
from tests.platform.hub.openpulls.test_openpulls import LATER, _now, _session, _sweep
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

ORDERS = 100
ENDED_ORDERS = 20_000
EARLIER = 1_000
"""The handed orders of the measured head (one an hour: six weeks at one head), which the guard reads past."""
CHANGES, CHECKS = 1_000, 50
"""The changes and the check runs of the head of each measured pull request, read by `wakes` beside its next step."""
ORDERS_SEEDED = (
    "core_repo",
    "core_pull",
    "core_pull_facts",
    "core_pull_task",
    "core_pull_order",
    "core_pull_shown",
    "core_pull_wait",
    "core_pull_change",
    "core_check",
    "task_mode",
)
"""The tables of schema `hub` `_orders` fills beside those of `_seed` (`SEEDED`), quieted with them."""


def _steps(owner: psycopg.Connection[Any], repo: str) -> None:
    """The stored next step of every pull request of the repository: a finished head whose merge a condition of the
    session holds, so the listing looks the condition up and asks whether each order still holds (`wakes.look`); with
    `CHANGES` changes and `CHECKS` ended check runs each. The next step comes last, since a check run moves the newest
    change of its pull request, and a step from before it is outdated."""
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, cause) SELECT gen_random_uuid(),"
        " p.org_id, p.repo_id, p.number, now() - make_interval(mins => n), 'reopened', 'read'"
        " FROM hub.core_pull p, generate_series(1, %s) n WHERE p.repo_id = %s",
        (CHANGES, repo),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, started_at,"
        " read_at) SELECT gen_random_uuid(), p.org_id, p.repo_id, p.head_sha, 'check_run', 'check ' || n, 'completed',"
        " p.number * 1000 + n, now(), now() FROM hub.core_pull p, generate_series(1, %s) n WHERE p.repo_id = %s",
        (CHECKS, repo),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_shown (pull_id, org_id, repo_id, number, counted, state, rank, blockers, next,"
        " age_hours, release, created_at, changed_at, wgs, work, outside, merge_hold, stored_at) SELECT p.id, p.org_id,"
        " p.repo_id, p.number, true, 'ready', 1, '{}', 'session', 0, false, p.created_at,"
        " coalesce(p.changed_at, p.read_at), '{}', jsonb_build_object('kind', 'idle', 'by', NULL), '{}',"
        " jsonb_build_object('kind', 'github_approvals', 'found', jsonb_build_object('code', 'approvals_missing',"
        " 'values', jsonb_build_object())), now() FROM hub.core_pull p WHERE p.repo_id = %s",
        (repo,),
    )


def _orders(ops: Ops, owner: psycopg.Connection[Any]) -> str:
    """`ORDERS` tasks, each with its own open pull request (the platform's App opened it) in one listed repository and
    an idle main session on the measured device, swept once (each gets its notice, which names the step) and then in
    the working mode coordinator with that pull request handed back, and `ENDED_ORDERS` undelivered orders of sessions
    that ended. The repository."""
    now = _now(ops)
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
    )
    for number in range(1, ORDERS + 1):
        task, session = ops.session()
        ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s,"
            " %s, %s, %s, 'Invented change', 'dfx-agent[bot]', true, 'open', 'develop', 'feature', %s, now(), now(),"
            " 'draft', true, false, false, now(), 'reconcile')",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
            f"{number:040x}",
        )
        # the task pushed to it (a working role): the responsible task, and one the coordinator does not drive
        link = str(uuid7())
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
            link,
            ops.desk.org,
            repo,
            number,
            task,
            link,
        )
        _session(ops, session, "idle", now)
    # each with kept facts of a real size and refused rows, which the listing reads and names (ADR-3374)
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', jsonb_build_object("
        " 'check_details', jsonb_build_object('ignores', (SELECT jsonb_agg(jsonb_build_array('row ' || n,"
        " 'ignore_own_task')) FROM generate_series(1, 99) n)), 'more', (SELECT jsonb_agg(md5(n::text))"
        " FROM generate_series(1, 1000) n)), true, now(), now() FROM hub.core_pull p WHERE p.repo_id = %s",
        (repo,),
    )
    _steps(owner, repo)
    assert _sweep(ops, now + LATER) == {"notice": ORDERS}
    assert ops.desk.rows("SELECT DISTINCT next_step FROM hub.core_pull_order") == [(wakes.MERGE,)]
    # then every task in the working mode coordinator with its pull request handed back (ADR-1417 addendum "The
    # hand-back"): its order is still listed, and the listing reads the hand-back of each
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, driver_state)"
        " SELECT o.task_id, 'coordinator', 1, 'on', %s, 'web', now(), jsonb_build_object('others',"
        " jsonb_build_object('link:1:' || o.number, jsonb_build_object('step', 'handed_back', 'repo', r.full_name,"
        " 'number', o.number))) FROM hub.core_pull_order o JOIN hub.core_repo r ON r.id = o.repo_id"
        " WHERE o.repo_id = %s",
        ops.scene.writer.id,
        repo,
    )
    # the bulk seed on the owner's connection, outside the hub's measured pool (no call of the hub writes this volume)
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at)"
        " SELECT (substr(md5('o' || n), 1, 12) || '7' || substr(md5('o' || n), 14, 3) || '8'"
        " || substr(md5('o' || n), 18, 15))::uuid, %s, %s, n, lpad(to_hex(n), 40, '0'),"
        " (substr(md5('t' || n), 1, 12) || '7' || substr(md5('t' || n), 14, 3) || '8'"
        " || substr(md5('t' || n), 18, 15))::uuid, 'notice',"
        " (substr(md5('s' || n), 1, 12) || '7' || substr(md5('s' || n), 14, 3) || '8'"
        " || substr(md5('s' || n), 18, 15))::uuid, now() FROM generate_series(1000, 1000 + %s - 1) AS n",
        (ops.desk.org, repo, ENDED_ORDERS),
    )
    return repo


@pytest.mark.timing
def test_the_reads_of_the_next_step_stay_below_their_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """What ADR-1517 section 10 reads of `hub.core_pull_shown`, `hub.core_pull_change` and `hub.core_check`, measured
    with the wait for the pool's connection (ADR-1191): `wakes.seen`, which every pass asks once per own pull request,
    `wakes.look`, which the listing asks once for all of its orders, and `store.on_offer` with everything it asks; and
    the two reads of a silent device, `wakes.untaken_since` and `wakes.silent_since`."""
    repo = _orders(ops, owner)
    quiet(migrated_db, *(f"hub.{table}" for table in ORDERS_SEEDED))
    pool, now = ops.hub.pool, _now(ops) + LATER
    orders = ops.desk.rows(
        "SELECT o.id, o.session_id, o.number, o.next_step, o.ordered_at FROM hub.core_pull_order o"
        " WHERE o.repo_id = %s AND o.next_step IS NOT NULL ORDER BY o.number",
        repo,
    )
    offered = []
    for order, session, number, word, ordered_at in orders:
        with pool.connection() as connection:
            pull = store.read_pull(connection, UUID(repo), number)
        assert pull is not None
        assert pull.own
        offered.append(store.Offered(order, session, pull, word, None, ordered_at))
    assert len(offered) == ORDERS
    first = offered[0].pull.pull_id

    def seen() -> None:
        with transaction(pool) as connection:
            assert wakes.step(wakes.seen(connection, first, now)) == wakes.MERGE

    def look() -> None:
        with transaction(pool) as connection:
            assert len(wakes.look(connection, {one.pull.pull_id: now for one in offered})) == ORDERS

    def on_offer() -> None:
        with transaction(pool) as connection:
            assert len(store.on_offer(connection, offered, now)) == ORDERS

    one = offered[0]

    def untaken() -> None:
        with transaction(pool) as connection:
            assert wakes.untaken_since(connection, UUID(repo), one.pull.number, one.session) == one.ordered_at

    def silent() -> None:
        with transaction(pool) as connection:
            assert wakes.silent_since(connection, UUID(str(one.pull.task_id)), one.session) is None

    reads = (
        ("wakes.seen", seen),
        (f"wakes.look ({ORDERS})", look),
        (f"on_offer ({ORDERS})", on_offer),
        ("wakes.untaken_since", untaken),
        ("wakes.silent_since", silent),
    )
    for name, call in reads:
        spent: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            call()
            spent.append(time.perf_counter() - started)
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"


@pytest.mark.timing
def test_taking_back_the_orders_of_former_tasks_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """`store._FORMER`, which every pass asks once per own pull request, `store._RETIRE` of as many orders as one
    transaction retires, and `store._retire_former` with everything it does while it holds the global audit lock, each
    in a transaction of its own with the wait for the pool's connection and the commit (ADR-1191 section 6). The
    measured head has `EARLIER` handed orders of its task and one order on offer to the idle session of each of the
    other `ORDERS` - 1 tasks, beside everything `_orders` seeds. The orders are put on offer again outside the timer."""
    repo = _orders(ops, owner)
    [(task, head)] = ops.desk.rows(
        "SELECT task_id, head_sha FROM hub.core_pull_order WHERE repo_id = %s AND number = 1", repo
    )
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " next_step) SELECT gen_random_uuid(), org_id, repo_id, 1, %s, task_id, 'notice', session_id, ordered_at,"
        " next_step FROM hub.core_pull_order WHERE repo_id = %s AND number BETWEEN 2 AND %s",
        (head, repo, ORDERS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " next_step, delivered_at, delivered_by) SELECT gen_random_uuid(), o.org_id, o.repo_id, 1, o.head_sha,"
        " o.task_id, 'notice', o.session_id, o.ordered_at - make_interval(hours => n), o.next_step,"
        " o.ordered_at - make_interval(hours => n), %s FROM hub.core_pull_order o, generate_series(1, %s) n"
        " WHERE o.repo_id = %s AND o.number = 1 AND o.task_id = %s",
        (ops.device.id, EARLIER, repo, task),
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ORDERS_SEEDED))
    pool, now = ops.hub.pool, _now(ops) + LATER
    most = store.FORMER_LIMIT
    place = (list(store.ENDED), UUID(repo), 1, head, task, most + 1)
    found = ops.desk.rows(
        "SELECT id FROM hub.core_pull_order WHERE repo_id = %s AND number = 1 AND task_id <> %s", repo, task
    )
    orders = [row[0] for row in found]
    assert len(orders) == ORDERS - 1 > most
    with pool.connection() as connection:
        pull = store.read_pull(connection, UUID(repo), 1)
    assert pull is not None

    def former() -> None:
        with transaction(pool) as connection:
            assert len(connection.execute(store._FORMER, place).fetchall()) == most + 1

    def retire() -> None:
        with transaction(pool) as connection:
            assert len(connection.execute(store._RETIRE, (now, orders[:most])).fetchall()) == most

    def part() -> None:
        with transaction(pool) as connection:
            assert store._retire_former(connection, pull, now) is False  # more are left

    def offered() -> None:
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET retired_at = NULL, session_id = coalesce(session_id, retired_session),"
            " retired_session = NULL WHERE id = ANY(%s)",
            orders,
        )

    resets: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...] = (
        (f"_FORMER ({most + 1} of {ORDERS - 1})", former, lambda: None),
        (f"_RETIRE ({most})", retire, offered),
        (f"_retire_former ({most} of {ORDERS - 1})", part, offered),
    )
    for name, call, reset in resets:
        spent: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            call()
            spent.append(time.perf_counter() - started)
            reset()
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"


@pytest.mark.timing
def test_the_open_pull_notices_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The routes of the module docstring, with the head of every listed order `EARLIER` orders long (`_history`): the
    last one is the late report of an order the guard retired meanwhile, which gives the order its session back."""
    _seed(ops, owner, monkeypatch)
    _history(owner, _orders(ops, owner), ops.device.id)
    owner.execute("ANALYZE hub.core_pull_order")
    # the seed's checkpoints and autovacuum before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, *ORDERS_SEEDED)))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "pull"]
    # one answer holds at most 100 notices: the monitor's one prompt and 99 of the 100 orders
    assert (len(notices), len(listed)) == (100, ORDERS - 1)
    order, taken_back = listed[:2]

    def post(outcome: str, state: str, of: dict[str, Any] = order) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "pull", "outcome": outcome, **{key: of[key] for key in ("session_id", "covers")}}
            assert ok(device.post(f"/v1/device/notices/{of['id']}", json=body)) == {"state": state}

        return call

    def undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET delivered_at = NULL, delivered_by = NULL WHERE id = %s", order["id"]
        )

    def retired() -> None:
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET delivered_at = NULL, delivered_by = NULL, retired_at = now(),"
            " retired_session = %s, session_id = NULL WHERE id = %s",
            taken_back["session_id"],
            taken_back["id"],
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (pull)": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} pull held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} pull delivered": (post("delivered", "delivered"), undelivered),
        "POST /v1/device/notices/{id} pull delivered (repeated)": (post("delivered", "delivered"), lambda: None),
        "POST /v1/device/notices/{id} pull delivered (retired)": (post("delivered", "delivered", taken_back), retired),
    }
    _measure(ops, monkeypatch, routes)
    late = ops.desk.rows(
        "SELECT session_id::text, retired_session, delivered_at IS NOT NULL FROM hub.core_pull_order WHERE id = %s",
        taken_back["id"],
    )
    assert late == [(taken_back["session_id"], None, True)]


USED_UP = (
    "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, ordered_at)"
    " SELECT gen_random_uuid(), o.org_id, o.repo_id, o.number, o.head_sha, o.task_id, 'limit',"
    " GREATEST(o.ordered_at, now()) + interval '1 second' FROM hub.core_pull_order o"
    " WHERE o.repo_id = %s AND o.kind = 'notice'"
)
"""After every order its `limit`: of the `ORDERS` measured tasks and of the `ENDED_ORDERS` others. Also after the push
of each task, which has the database's own time: work the task brought after its `limit` ends it (`wakes.limited`)."""
REFRESHED = 50
"""The tasks one call of the reports closes and derives at most."""


@pytest.mark.timing
def test_the_lookups_of_used_up_wakes_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The record asks of every task whether the wakes of a pull request are used up (`wakes.limited`), in the one
    statement behind every refresh (`attention.store._INPUTS`), and the minute job looks for the failed tasks whose
    record does not say so (`attention.jobs._PULLED`): both beside `ENDED_ORDERS` such orders of other tasks, for tasks
    that have one each, half of them failed."""
    repo = _orders(ops, owner)
    tasks = [
        UUID(str(task))
        for (task,) in ops.desk.rows(
            "SELECT p.task_id FROM hub.core_pull_task p WHERE p.repo_id = %s ORDER BY p.number", repo
        )
    ]
    failed = tasks[: ORDERS // 2]
    owner.execute("UPDATE hub.task SET state = 'failed' WHERE id = ANY(%s)", (failed,))
    # the scene writes its tasks without a record: the hub's own job derives each before the wakes are used up, so the
    # record of a failed task does not say so, which is what `_PULLED` looks for
    attention_jobs.backfill(ops.hub.app.state.hub)
    owner.execute(USED_UP, (repo,))
    quiet(migrated_db, *(f"hub.{table}" for table in (*ORDERS_SEEDED, "task", "task_attention", "session")))
    pool, now = ops.hub.pool, _now(ops) + LATER

    def inputs() -> None:
        with transaction(pool) as connection:
            found = attention_store.read_inputs_all(connection, tasks[:REFRESHED], now)
            assert all(each.inputs.pulls_unfinished for each in found.values())

    def looked_for() -> None:
        with transaction(pool) as connection:
            rows = connection.execute(attention_jobs._PULLED, (list(attention_jobs.PULL_REASONS),)).fetchall()
            assert set(failed) == {task_id for task_id, reason in rows if reason == attention_jobs._UNSAID}

    for name, call in ((f"attention inputs ({REFRESHED})", inputs), ("attention.recheck _PULLED", looked_for)):
        spent: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            call()
            spent.append(time.perf_counter() - started)
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"


RECORDS = 200_000
"""Notice records of other pull requests of the measured pull request's repository in `hub.pull_record` (the notice
record's timing test)."""
CALLS = 200
BOUND_S = maximum.DEFAULT_SECONDS


@pytest.mark.timing
def test_the_notice_record_of_the_sweep_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The notice record the guard's sweep writes with an order or a count (`store._notice_record`,
    docs/platform/pull-request-records.md, "Closing and notice records"): `hub_records.INSERT`, by the pull request's
    key and the task's primary key, for a notice that names Review 2 of another model and for a count of a person-wait
    with its login, each below the maximum in every one of `CALLS` calls (ADR-1191: every statement, measured with the
    wait for the pool's connection), beside `RECORDS` notice records of other pull requests in the repository. Every
    call writes a record: a notice record is one per order, so nothing is reset between the calls."""
    task, _session_id = ops.session()
    repo, pull_id = str(uuid7()), str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-records', now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        pull_id,
        ops.desk.org,
        repo,
        "c" * 40,
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, task_id, at, codes)"
        " SELECT gen_random_uuid(), t.org_id, t.wg_id, %s, 1000 + n, 'notice', lpad(to_hex(n), 40, '0'), t.id,"
        " now(), ARRAY['told'] FROM hub.task t, generate_series(1, %s) n WHERE t.id = %s",
        (repo, RECORDS, task),
    )
    quiet(migrated_db, *(f"hub.{table}" for table in ("core_repo", "core_pull", "pull_record")))
    pool, now = ops.hub.pool, _now(ops)
    pull = store.Pull(
        UUID(repo),
        7,
        UUID(str(ops.desk.org)),
        "invented-org/invented-records",
        "c" * 40,
        True,
        UUID(task),
        UUID(pull_id),
        waits_login="dev-one",
        records=kinds.level(ops.hub.app.state.hub.config.features, "notice"),
    )
    assert pull.records != kinds.OFF  # the test hub's switches: every one on

    def told() -> None:
        with transaction(pool) as connection:
            store._notice_record(connection, pull, "notice", now, review2_model="invented-model")

    def waits() -> None:
        with transaction(pool) as connection:
            store._notice_record(connection, pull, store.WAITS, now)

    for name, call in (("_notice_record (notice, review2_model)", told), ("_notice_record (waits, login)", waits)):
        spent: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            call()
            spent.append(time.perf_counter() - started)
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"
    stored = ops.desk.rows(
        "SELECT codes, login, count(*) FROM hub.pull_record WHERE repo_id = %s AND number = 7 GROUP BY codes, login"
        " ORDER BY login NULLS FIRST",
        repo,
    )
    assert stored == [(["told", "review2_model"], None, CALLS), (["waits_for_person"], "dev-one", CALLS)]


_OWN = (
    " FROM hub.core_pull_order o WHERE o.repo_id = %s AND o.kind = 'notice' AND o.next_step IS NOT NULL"
    " AND o.delivered_at IS NULL AND o.retired_at IS NULL"
)
"""The one notice `_orders` put on offer for each of its pull requests, before a scene below adds to it."""


def _history(owner: psycopg.Connection[Any], repo: str, device: object) -> None:
    """`EARLIER` orders, one an hour, before the one on offer at the head of each of the `ORDERS` pull requests, to the
    same session: every other one handed, the rest retired before the device took them (ADR-1517 section 10)."""
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, ordered_at, next_step,"
        " session_id, delivered_at, delivered_by, retired_at, retired_session) SELECT gen_random_uuid(), e.org_id,"
        " e.repo_id, e.number, e.head_sha, e.task_id, 'notice', e.at, e.next_step,"
        " CASE WHEN e.handed THEN e.session_id END, CASE WHEN e.handed THEN e.at END,"
        " CASE WHEN e.handed THEN %s::uuid END, CASE WHEN NOT e.handed THEN e.at + interval '20 minutes' END,"
        " CASE WHEN NOT e.handed THEN e.session_id END FROM (SELECT o.*, mod(n, 2) = 0 AS handed,"
        f" o.ordered_at - make_interval(hours => n) AS at FROM generate_series(1, %s) n, LATERAL (SELECT *{_OWN}) o) e",
        (device, EARLIER, repo),
    )


EARLIER_HEADS = 50
"""The heads before the present one of each pull request with a recorded silence, each with a handed notice and the
order `unheard` of a silence that ended."""


def _silences(ops: Ops, owner: psycopg.Connection[Any], repo: str) -> None:
    """A recorded silence of every session of `_orders` (ADR-1517 section 10, "A silent device"): the order `unheard` at
    the present head, which began with the notice on offer there, after `_history` and `EARLIER_HEADS` earlier heads.
    Then the guard retires that notice, the newest one of the session, for the first half of the pull requests, so the
    silence goes on; the device takes it for the other half, which ends the silence."""
    _history(owner, repo, ops.device.id)
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " silent_since) SELECT gen_random_uuid(), o.org_id, o.repo_id, o.number, o.head_sha, o.task_id, 'unheard',"
        f" o.session_id, o.ordered_at + interval '1 minute', o.ordered_at{_OWN}",
        (repo,),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " silent_since, delivered_at, delivered_by) SELECT gen_random_uuid(), e.org_id, e.repo_id, e.number,"
        " lpad(to_hex(e.number * 1000000 + k), 40, '0'), e.task_id, v.kind, e.session_id, e.at,"
        " CASE WHEN v.kind = 'unheard' THEN e.at END, CASE WHEN v.kind = 'notice' THEN e.at END,"
        " CASE WHEN v.kind = 'notice' THEN %s::uuid END FROM (VALUES ('notice'), ('unheard')) v(kind),"
        " (SELECT o.*, k, o.ordered_at - make_interval(hours => %s + k) AS at FROM generate_series(1, %s) k,"
        f" LATERAL (SELECT *{_OWN}) o) e",
        (ops.device.id, EARLIER, EARLIER_HEADS, repo),
    )
    ops.desk.execute(
        "UPDATE hub.core_pull_order o SET retired_at = o.ordered_at + interval '20 minutes',"
        " retired_session = o.session_id, session_id = NULL WHERE o.id IN (SELECT o.id"
        f"{_OWN} AND o.number <= %s)",
        repo,
        ORDERS // 2,
    )
    ops.desk.execute(
        "UPDATE hub.core_pull_order o SET delivered_at = o.ordered_at + interval '20 minutes', delivered_by = %s"
        f" WHERE o.id IN (SELECT o.id{_OWN})",
        ops.device.id,
        repo,
    )


Read = tuple[str, Callable[[Any], object], object]
"""A read of the guard: its name, what it asks a connection, and what it must answer."""


def _within_the_maximum(pool: Any, reads: Sequence[Read], reset: Callable[[], None] = lambda: None) -> None:
    """Every one of `CALLS` calls of each read below the maximum, each in a transaction of its own with the wait for the
    pool's connection (ADR-1191 section 6), and with the answer the scene gives. `reset` follows each call, outside the
    timer."""
    for name, read, expected in reads:
        spent: list[float] = []
        for _ in range(CALLS):
            started = time.perf_counter()
            with transaction(pool) as connection:
                found = read(connection)
            spent.append(time.perf_counter() - started)
            assert found == expected, name
            reset()
        spent.sort()
        print(f"\n{name}: median {spent[CALLS // 2] * 1000:.1f} ms, max {spent[-1] * 1000:.1f} ms over {CALLS} calls")
        assert spent[-1] < BOUND_S, f"{name} took {spent[-1] * 1000:.1f} ms"


@pytest.mark.timing
def test_the_reads_of_a_recorded_silence_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Both variants of the time since which a device is silent (`wakes.silent`) on the scene of `_silences`, where the
    lookup of the newest notice runs: the guard's own at any head (`wakes.silent_since`), and the one of the present
    head alone, then within the inputs of the attention record (`attention.store.read_inputs_all`, as many tasks as one
    report derives) and within the look of the minute job at every such record (`attention.jobs._RECHECK`). Each for a
    silence that goes on and for one that ended, which reads on past every order `unheard` of the task."""
    repo = _orders(ops, owner)
    attention_jobs.backfill(ops.hub.app.state.hub)
    found = ops.desk.rows(f"SELECT o.task_id, o.session_id, o.ordered_at{_OWN} ORDER BY o.number", repo)
    told = [(UUID(str(task)), UUID(str(session)), since) for task, session, since in found]
    assert len(told) == ORDERS
    _silences(ops, owner, repo)
    ops.desk.execute(
        "UPDATE hub.task_attention a SET category = 'blocked', reason = 'pulls_unheard', need = NULL,"
        " ref_kind = 'session', ref_id = s.id FROM hub.session s WHERE s.task_id = a.task_id AND s.id = ANY(%s)",
        [session for _task, session, _since in told],
    )
    quiet(migrated_db, *(f"hub.{name}" for name in (*ORDERS_SEEDED, "task", "task_attention", "session")))
    now = _now(ops) + LATER
    silent, ended = told[: ORDERS // 2], told[ORDERS // 2 :]
    (task, session, since), (heard_task, heard, _) = silent[0], ended[0]
    present = "SELECT " + wakes.silent("%(task)s", "%(session)s")
    old = sorted(BEFORE_4759)
    asked = {
        "categories": [entry[0] for entry in old],
        "reasons": [entry[1] for entry in old],
        "told": list(attention_jobs.TOLD),
    }

    def at_the_head(of: UUID, by: UUID) -> Callable[[Any], object]:
        return lambda connection: connection.execute(present, {"task": of, "session": by}).fetchone()

    def inputs(tasks: list[UUID]) -> Callable[[Any], object]:
        def read(connection: Any) -> object:
            answers = attention_store.read_inputs_all(connection, tasks, now)
            return [answers[one].inputs.pulls_unheard for one in tasks]

        return read

    def recheck(connection: Any) -> object:
        rows = connection.execute(attention_jobs._RECHECK, asked).fetchall()
        return {one for one, by_event in rows if by_event}

    _within_the_maximum(
        ops.hub.pool,
        (
            ("wakes.silent_since", lambda connection: wakes.silent_since(connection, task, session), since),
            ("wakes.silent_since (ended)", lambda connection: wakes.silent_since(connection, heard_task, heard), None),
            ("wakes.silent at the present head", at_the_head(task, session), (since,)),
            ("wakes.silent at the present head (ended)", at_the_head(heard_task, heard), (None,)),
            ("attention inputs (silent)", inputs([one[0] for one in silent]), [one[2] for one in silent]),
            ("attention inputs (ended)", inputs([one[0] for one in ended]), [None] * len(ended)),
            (f"attention.recheck ({ORDERS} records)", recheck, {one[0] for one in ended}),
        ),
    )


WAITS = 20_000
"""The kept waits of other pull requests, beside the one of each measured pull request (`_free`)."""


def _free(ops: Ops, owner: psycopg.Connection[Any], repo: str) -> None:
    """The kept wait of every pull request of the repository, ended after its notice was on offer for five minutes, and
    `WAITS` such rows of other pull requests."""
    row = "INSERT INTO hub.core_pull_wait (pull_id, org_id, head_sha, awaited, since, offered_seconds)"
    owner.execute(
        f"{row} SELECT gen_random_uuid(), %s, lpad(to_hex(n), 40, '0'), %s, now(), 300 FROM generate_series(1, %s) n",
        (ops.desk.org, wakes.FREE, WAITS),
    )
    owner.execute(
        f"{row} SELECT p.id, p.org_id, p.head_sha, %s, now(), 300 FROM hub.core_pull p WHERE p.repo_id = %s"
        " ON CONFLICT (pull_id) DO UPDATE SET awaited = EXCLUDED.awaited, since = EXCLUDED.since,"
        " outdated_since = NULL, offered_seconds = EXCLUDED.offered_seconds",
        (wakes.FREE, repo),
    )


@pytest.mark.timing
def test_an_ended_wait_and_the_failed_tasks_of_a_pass_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """What a pass writes to the kept wait of a pull request that has ended (`_free`): the time on offer that begins
    anew with an order (`wakes._ORDERED`) and another state (`wakes._KEEP`). And the read of a full pass of
    `openpulls.step` (`jobs._NOTED`), by keys and by tasks, that finds the failed tasks whose wakes are used up by their
    orders `limit`, beside `ENDED_ORDERS` such orders of other tasks."""
    repo = _orders(ops, owner)
    _free(ops, owner, repo)
    found = ops.desk.rows("SELECT task_id FROM hub.core_pull_task WHERE repo_id = %s ORDER BY number", repo)
    failed = [UUID(str(task)) for (task,) in found][: jobs.PASS_LIMIT]
    keys = [(UUID(repo), number) for number in range(1, jobs.PASS_LIMIT + 1)]
    owner.execute("UPDATE hub.task SET state = 'failed' WHERE id = ANY(%s)", (failed,))
    attention_jobs.backfill(ops.hub.app.state.hub)  # each record without what the orders `limit` below would say

    def resting(connection: Any) -> object:
        return {task for pull in jobs._read(connection, keys, failed) for task in pull.resting}

    with ops.hub.pool.connection() as connection:
        assert resting(connection) == set()
    owner.execute(USED_UP, (repo,))
    quiet(migrated_db, *(f"hub.{name}" for name in (*ORDERS_SEEDED, "task", "task_attention", "session")))
    now = _now(ops) + LATER
    [(first, org, head)] = ops.desk.rows(
        "SELECT id, org_id, head_sha FROM hub.core_pull WHERE repo_id = %s AND number = 1", repo
    )
    kept = (first, org, head, wakes.FREE, now, None, 300)
    _within_the_maximum(
        ops.hub.pool,
        (
            ("_ORDERED", lambda connection: connection.execute(wakes._ORDERED, (now, first)).rowcount, 1),
            ("_KEEP", lambda connection: connection.execute(wakes._KEEP, kept).rowcount, 1),
            (f"_NOTED ({len(failed)} failed tasks)", resting, set(failed)),
        ),
    )


CROWD = "f" * 40
"""The head of `_crowd`, which only orders of other tasks name."""
EACH, ROWS = 200, 20
"""The orders of each of the other `ORDERS` - 1 tasks at that head, and the marks of refused rows each keeps."""


def _crowd(owner: psycopg.Connection[Any], repo: str, device: object) -> None:
    """At the head `CROWD` of pull request 1 `EACH` notices of every task but its own, to their resting sessions: every
    other one handed, the rest on offer. Each names a new Review 2, a next step and `ROWS` refused rows, so every lookup
    of the head finds orders it has to tell from those of the asked task."""
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " next_step, review2_model, refused, delivered_at, delivered_by) SELECT gen_random_uuid(), o.org_id, o.repo_id,"
        " 1, %s, o.task_id, 'notice', o.session_id, o.ordered_at - make_interval(mins => n), o.next_step,"
        " 'invented-model', m.marks, CASE WHEN mod(n, 2) = 0 THEN o.ordered_at END,"
        " CASE WHEN mod(n, 2) = 0 THEN %s::uuid END FROM generate_series(1, %s) n,"
        " (SELECT array_agg(md5('row ' || i)) AS marks FROM generate_series(1, %s) i) m,"
        f" LATERAL (SELECT *{_OWN} AND o.number > 1) o",
        (CROWD, device, EACH, ROWS, repo),
    )


@pytest.mark.timing
def test_the_lookups_at_a_head_of_other_tasks_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """What the guard asks of the orders of one head (`store._TOLD_REVIEW2`, `store._NEWEST_ORDER`, `store._HAD`,
    `store._OFFERED`), where the head has `EACH` orders of each of the other tasks and none of the asked one (`_crowd`):
    nothing is found, so each lookup reads past all of them. The same for a task with orders there."""
    repo = _orders(ops, owner)
    found = ops.desk.rows(f"SELECT o.task_id, o.session_id{_OWN} AND o.number <= 2 ORDER BY o.number", repo)
    (task, session), (other, other_session) = ((UUID(str(one)), UUID(str(two))) for one, two in found)
    _crowd(owner, repo, ops.device.id)
    quiet(migrated_db, *(f"hub.{name}" for name in (*ORDERS_SEEDED, "task", "session")))
    with ops.hub.pool.connection() as connection:
        own = store.read_pull(connection, UUID(repo), 1)
    assert own is not None
    assert own.task_id == task
    pull = replace(own, head_sha=CROWD, refused=(("row 1", "ignore_own_task"),))
    both = (store.NOTICE, store.START)

    def newest(kinds_: tuple[str, ...], **of: UUID) -> Callable[[Any], object]:
        return lambda connection: store._newest_order(connection, pull, kinds_, **of) is not None

    def had(of: UUID) -> Callable[[Any], object]:
        place = (pull.repo_id, pull.number, pull.head_sha, list(both), None, None, of, of)
        return lambda connection: len(connection.execute(store._HAD, place).fetchall())

    def offered(of: UUID) -> Callable[[Any], object]:
        place = (list(store.TURN_ENDED), pull.repo_id, pull.number, pull.head_sha, of)
        return lambda connection: len(connection.execute(store._OFFERED, place).fetchall())

    _within_the_maximum(
        ops.hub.pool,
        (
            ("_TOLD_REVIEW2 (none)", lambda connection: store._told_review2(connection, pull, task), False),
            ("_TOLD_REVIEW2", lambda connection: store._told_review2(connection, pull, other), True),
            ("_NEWEST_ORDER of the task (none)", newest(both, task=task), False),
            ("_NEWEST_ORDER of the task", newest(both, task=other), True),
            ("_NEWEST_ORDER of the session (none)", newest(both, session=session), False),
            ("_NEWEST_ORDER of the session", newest(both, session=other_session), True),
            ("_NEWEST_ORDER of a start (none)", newest((store.START,), task=task), False),
            ("_NEWEST_ORDER of the head", newest(both), True),
            ("_HAD of the task (none)", had(task), 0),
            ("_HAD of the task", had(other), ROWS),
            ("_HAD of the session (none)", lambda connection: store._untold(connection, pull, session), True),
            ("_OFFERED (none)", offered(task), 0),
            ("_OFFERED", offered(other), EACH // 2),
        ),
    )


STALE = "invented-model"
"""The model for Review 2 the word of pull request 1 names (`_words`); none is due there."""


def _words(owner: psycopg.Connection[Any], repo: str, device: object) -> None:
    """The hub stopped leading every pull request of `_orders` a minute before its notice was ordered (ADR-1517 section
    13), so that notice is the word of it; the one of pull request 1 names `STALE`. At the head of each `EARLIER` orders
    from before (`_history`), and after the word `EARLIER_HEADS` notices of other heads no device took: each of them has
    to be told from the word."""
    _history(owner, repo, device)
    name = "'invented-org/invented-volume'"
    owner.execute(
        "UPDATE hub.task_mode m SET state = 'off', reason = 'person', changed_at = w.ordered_at - interval '1 minute',"
        f" driver_state = jsonb_build_object('others', jsonb_build_object({name} || '#' || w.number,"
        f" jsonb_build_object('repo', {name}, 'number', w.number)))"
        f" FROM (SELECT o.task_id, o.number, o.ordered_at{_OWN}) w WHERE m.task_id = w.task_id",
        (repo,),
    )
    owner.execute(
        "UPDATE hub.core_pull_order SET review2_model = %s WHERE id ="
        f" (SELECT o.id{_OWN} AND o.number = 1)",
        (STALE, repo),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " next_step) SELECT gen_random_uuid(), e.org_id, e.repo_id, e.number,"
        " lpad(to_hex(e.number * 1000000 + k), 40, '0'), e.task_id, 'notice', e.session_id,"
        " e.ordered_at + make_interval(secs => k), e.next_step FROM generate_series(1, %s) k,"
        f" LATERAL (SELECT *{_OWN}) e",
        (EARLIER_HEADS, repo),
    )


@pytest.mark.timing
def test_the_lookups_of_the_word_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Every statement that asks which order is the word that the hub stopped leading (`store._word`, `store._left`), on
    the scene of `_words`: whether it is still owed (`_LEFT_BY_HUB`), whether it waits for the session (`_WORD_WAITS`),
    which of the orders of a listing carry it (`_WORDS`, also within `on_offer`), and the two that find one to take back
    - it names another model than is due (`_OFFERED_WORDS`), or the head moved (`_LOST_WORDS`, for none and for one).
    Then the whole of `_retire_words` for both, with the wait for the global audit lock and the commit, as a pass asks
    it; the word is put on offer again outside the timer."""
    repo = _orders(ops, owner)
    found = ops.desk.rows(
        f"SELECT o.id, o.session_id, o.number, o.next_step, o.ordered_at{_OWN} ORDER BY o.number", repo
    )
    assert len(found) == ORDERS
    _words(owner, repo, ops.device.id)
    quiet(migrated_db, *(f"hub.{name}" for name in (*ORDERS_SEEDED, "task", "session")))
    pool, now = ops.hub.pool, _now(ops) + LATER
    offered = []
    for order, session, number, word, ordered_at in found:
        with pool.connection() as connection:
            pull = store.read_pull(connection, UUID(repo), number)
        assert pull is not None
        offered.append(store.Offered(order, session, pull, word, None, ordered_at))
    first, plain = offered[0], offered[1:]  # the first one's word names a model
    own, orders = first.pull, [one.order for one in offered]
    moved = replace(own, head_sha=CROWD)
    place = (list(store.TURN_ENDED), own.repo_id, own.number, own.head_sha, own.task_id)

    def lost(of: store.Pull) -> Callable[[Any], object]:
        asked = (of.repo_id, of.number, of.task_id, of.head_sha, list(store.ENDED))
        return lambda connection: [row[0] for row in connection.execute(store._LOST_WORDS, asked).fetchall()]

    def stale(connection: Any) -> object:
        return [row[0] for row in connection.execute(store._OFFERED_WORDS, place).fetchall()]

    def carried(connection: Any) -> object:
        return len(connection.execute(store._WORDS, (orders,)).fetchall())

    def taken_back(of: store.Pull) -> Callable[[Any], object]:
        def read(connection: Any) -> object:
            wait_audit_lock(connection)
            task = cast(Any, read_task(connection, cast(UUID, of.task_id)))
            return store._retire_words(connection, of, task, now)

        return read

    def on_offer_again() -> None:
        retired = "SELECT id FROM hub.core_pull_order WHERE repo_id = %s AND number = 1 AND retired_at = %s"
        assert ops.desk.rows(retired, repo, now) == [(first.order,)]
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET retired_at = NULL, session_id = retired_session, retired_session = NULL"
            " WHERE id = %s",
            first.order,
        )

    _within_the_maximum(
        pool,
        (
            ("_LEFT_BY_HUB", lambda connection: store._left_by_hub(connection, own), False),
            ("_WORD_WAITS", lambda connection: store._word_waits(connection, own, first.session), True),
            (f"_WORDS ({ORDERS})", carried, ORDERS),
            (
                f"on_offer ({len(plain)} words)",
                lambda connection: store.on_offer(connection, plain, now),
                {one.order for one in plain},
            ),
            ("_OFFERED_WORDS", stale, [first.order]),
            ("_LOST_WORDS (none)", lost(own), []),
            ("_LOST_WORDS", lost(moved), [first.order]),
        ),
    )
    _within_the_maximum(
        pool,
        (("_retire_words (model)", taken_back(own), own), ("_retire_words (head)", taken_back(moved), moved)),
        on_offer_again,
    )
