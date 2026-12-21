"""U-HUB-coordinator (timing, ADR-1191, ADR-1417 section 5): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` of the kind `coordinator` answer each call within 100 ms in the hub's process, on a real
PostgreSQL, with 100 coordinator jobs listed (the list's maximum) beside the volume of the monitor notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 100 listed monitor notices, 220,000 delivered ones, 202,000
ended main sessions and 2,000 hosted orchestrators of other users), measured by the same timer around the hub app's
whole ASGI stack. Each task also keeps an older open pull request with an undelivered job of its own under the driver
state's `others` (ADR-1417 addendum "Every open pull request"), so the listing reads 200 jobs and the outcome finds a
job there too. `delivered` is measured from an undelivered job each time: the reset sets it undelivered again outside
the timer. The reason of `start` is measured per statement and per decision of the sweep (its own test)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import _now, _on, _session, _sweep, _tied
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

JOBS = 100
JOBS_SEEDED = ("task_mode", "core_repo", "core_pull", "core_pull_task")
"""The tables of schema `hub` `_jobs` fills beside those of `_seed` (`SEEDED`), quieted with them."""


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
            " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s,"
            " %s, %s, %s, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft',"
            " true, false, false, now(), 'reconcile')",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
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
def test_the_coordinator_jobs_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(ops, owner, monkeypatch)
    _jobs(ops)
    _others(ops)
    owner.execute("ANALYZE hub.task_mode")
    # the seed's checkpoints and autovacuum before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING):
    # without it the x86_64 release runners measured `delivered (repeated)` at about 109 ms (staging a97edc83, run
    # 50267049231) where it takes 7 to 8 ms; with autovacuum started at once after the seed (`autovacuum_naptime` 1 s,
    # 4 cores) its vacuum of `hub.session` began as the measurement began
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, *JOBS_SEEDED)))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "coordinator"]
    # one answer holds at most 100 notices: the monitor's one prompt and 99 of the 200 jobs (each task's newest pull
    # request's and its older one's)
    assert (len(notices), len(listed)) == (100, JOBS - 1)
    newest = {str(row[0]) for row in ops.desk.rows("SELECT driver_state -> 'order' ->> 'id' FROM hub.task_mode")}
    job = next(item for item in listed if item["id"] in newest)
    other = next(item for item in listed if item["id"] not in newest)  # a job of an older pull request of its task

    def post(outcome: str, state: str, item: dict[str, Any]) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "coordinator", "outcome": outcome, "session_id": item["session_id"], "covers": [item["id"]]}
            assert ok(device.post(f"/v1/device/notices/{item['id']}", json=body)) == {"state": state}

        return call

    def undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,delivered_at}', 'null')"
            " WHERE mode = 'coordinator' AND driver_state -> 'order' ->> 'id' = %s",
            job["id"],
        )

    def other_undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode tm SET driver_state = jsonb_set(tm.driver_state, ARRAY['others', o.key, 'order',"
            " 'delivered_at'], 'null') FROM hub.task_mode t, jsonb_each(t.driver_state -> 'others') o"
            " WHERE tm.task_id = t.task_id AND tm.mode = 'coordinator' AND o.value -> 'order' ->> 'id' = %s",
            other["id"],
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (coordinator)": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} coordinator held": (post("held", "open", job), lambda: None),
        "POST /v1/device/notices/{id} coordinator delivered": (post("delivered", "delivered", job), undelivered),
        "POST /v1/device/notices/{id} coordinator delivered (repeated)": (
            post("delivered", "delivered", job),
            lambda: None,
        ),
        "POST /v1/device/notices/{id} coordinator delivered (older pull request)": (
            post("delivered", "delivered", other),
            other_undelivered,
        ),
    }
    _measure(ops, monkeypatch, routes)


LINKS = 50_000
"""Task links of other tasks in the repository of the measured task's link (the start reason's timing test)."""
CALLS = 200
BOUND_S = 0.1


@pytest.mark.timing
def test_the_start_reason_stays_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The reason of `start` (ADR-1417 section 2, E-88): its one statement (`store.start_reason_of`, `_WHY`) and the
    whole decision of a task in `start` that writes its state and its audit row (`store.step`) each stay below 100 ms
    in every one of `CALLS` calls (ADR-1191: every statement, measured with the wait for the pool's connection), with
    the measured task's link beside `LINKS` links of other tasks and a throttled reader with a failed read. The state is
    cleared outside the timer before each measured decision, so each one writes."""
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
