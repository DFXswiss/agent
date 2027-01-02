"""U-HUB-openpulls (timing, ADR-1191, ADR-1517): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` of the kind `pull` answer each call within the maximum in the hub's process, on a real
PostgreSQL, with 100 orders of the guard listed beside the volume of the monitor notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 100 listed monitor notices, 220,000 delivered ones, 202,000
ended main sessions and 2,000 hosted orchestrators of other users) and `ENDED_ORDERS` undelivered orders of sessions
that ended (they stay stored, E-66, and the listing must not read them), measured by the same timer around the hub
app's whole ASGI stack. `delivered` is measured from an undelivered order each time: the reset sets it undelivered
again outside the timer. The notice record the guard's sweep writes with an order or a count is measured per call
(its own test), and so are the two statements that find and take back the orders of formerly responsible tasks."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import store as attention_store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.openpulls import store, wakes
from agent_hub.records import kinds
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
    """`store._FORMER`, which every pass asks once per own pull request, and `store._RETIRE` of everything it finds,
    each in a transaction of its own with the wait for the pool's connection and the commit (ADR-1191 section 6). The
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
    place = (list(store.ENDED), UUID(repo), 1, head, task)
    found = ops.desk.rows(
        "SELECT id FROM hub.core_pull_order WHERE repo_id = %s AND number = 1 AND task_id <> %s", repo, task
    )
    orders = [row[0] for row in found]
    assert len(orders) == ORDERS - 1

    def former() -> None:
        with transaction(pool) as connection:
            assert len(connection.execute(store._FORMER, place).fetchall()) == ORDERS - 1

    def retire() -> None:
        with transaction(pool) as connection:
            assert len(connection.execute(store._RETIRE, (now, orders)).fetchall()) == ORDERS - 1

    def offered() -> None:
        ops.desk.execute(
            "UPDATE hub.core_pull_order SET retired_at = NULL, session_id = coalesce(session_id, retired_session),"
            " retired_session = NULL WHERE id = ANY(%s)",
            orders,
        )

    resets: tuple[tuple[str, Callable[[], None], Callable[[], None]], ...] = (
        (f"_FORMER ({ORDERS - 1})", former, lambda: None),
        (f"_RETIRE ({ORDERS - 1})", retire, offered),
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
    _seed(ops, owner, monkeypatch)
    _orders(ops, owner)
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
    record does not say so (`attention.jobs._RECHECK`): both beside `ENDED_ORDERS` such orders of other tasks, for tasks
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
    # record of a failed task does not say so, which is what `_RECHECK` looks for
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
            rows = connection.execute(attention_jobs._RECHECK, attention_jobs._recheck_params()).fetchall()
            assert set(failed) <= {task_id for task_id, by_event in rows if by_event}

    for name, call in ((f"attention inputs ({REFRESHED})", inputs), ("attention.recheck", looked_for)):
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
