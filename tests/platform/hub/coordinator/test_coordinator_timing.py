"""U-HUB-coordinator (timing, ADR-1191, ADR-1417 section 5): `GET /v1/device/notices` and every path of
`POST /v1/device/notices/{id}` of the kind `coordinator` answer each call within 100 ms in the hub's process, on a real
PostgreSQL, with 100 coordinator jobs listed (the list's maximum) beside the volume of the monitor notices' timing test
(`tests/platform/hub/monitorops/test_notices_timing.py`: 100 listed monitor notices, 220,000 delivered ones, 202,000
ended main sessions and 2,000 hosted orchestrators of other users), measured by the same timer around the hub app's
whole ASGI stack. `delivered` is measured from an undelivered job each time: the reset sets it undelivered again
outside the timer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.autofix.test_autofix_timing import ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.coordinator.test_coordinator import _now, _on, _session, _sweep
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


@pytest.mark.timing
def test_the_coordinator_jobs_stay_below_100_ms(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(ops, owner, monkeypatch)
    _jobs(ops)
    owner.execute("ANALYZE hub.task_mode")
    # the seed's checkpoints and autovacuum before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING):
    # without it the x86_64 release runners measured `delivered (repeated)` at about 109 ms (staging a97edc83, run
    # 50267049231) where it takes 7 to 8 ms; with autovacuum started at once after the seed (`autovacuum_naptime` 1 s,
    # 4 cores) its vacuum of `hub.session` began as the measurement began
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, *JOBS_SEEDED)))
    device = ops.fleet.client(ops.device)
    notices = ok(device.get("/v1/device/notices"))["notices"]
    listed = [item for item in notices if item["kind"] == "coordinator"]
    # one answer holds at most 100 notices: the monitor's one prompt and 99 of the 100 jobs
    assert (len(notices), len(listed)) == (100, JOBS - 1)
    job = listed[0]
    path = f"/v1/device/notices/{job['id']}"

    def post(outcome: str, state: str) -> Callable[[], Any]:
        def call() -> None:
            body = {"kind": "coordinator", "outcome": outcome, "session_id": job["session_id"], "covers": [job["id"]]}
            assert ok(device.post(path, json=body)) == {"state": state}

        return call

    def undelivered() -> None:
        ops.desk.execute(
            "UPDATE hub.task_mode SET driver_state = jsonb_set(driver_state, '{order,delivered_at}', 'null')"
            " WHERE mode = 'coordinator' AND driver_state -> 'order' ->> 'id' = %s",
            job["id"],
        )

    routes: dict[str, tuple[Callable[[], Any], Callable[[], Any]]] = {
        "GET /v1/device/notices (coordinator)": (lambda: ok(device.get("/v1/device/notices")), lambda: None),
        "POST /v1/device/notices/{id} coordinator held": (post("held", "open"), lambda: None),
        "POST /v1/device/notices/{id} coordinator delivered": (post("delivered", "delivered"), undelivered),
        "POST /v1/device/notices/{id} coordinator delivered (repeated)": (post("delivered", "delivered"), lambda: None),
    }
    _measure(ops, monkeypatch, routes)
