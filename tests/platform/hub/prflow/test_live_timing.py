"""U-HUB-prflow live (timing, ADR-1191): the read of the pending writes of the job `prflow.live` stays within 100 ms on
each single call, on a real PostgreSQL, with `OLD` intents recorded before the window (E-66 keeps them; the read must
not walk them), `RUN` intents of the window that already ran and `PENDING` that did not; its plan uses the index
`core_pull_intent_recorded`."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import live
from agent_hub.prflow.plan import WRITES
from tests.platform.hub.conftest import FixedClock

BOUND = 0.100
CALLS = 20
OLD = 100_000
RUN = 2_000
PENDING = 300
ORG = UUID("01930000-0000-7000-8000-000000000005")


@pytest.mark.timing
def test_the_pending_read_of_the_live_job_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    now = clock()
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, 1 + n %% 3000, lpad(to_hex(n), 40, '0'), 'status',"
        " encode(sha256(('i' || n)::bytea), 'hex'), 'shadow', '{}',"
        " CASE WHEN n <= %s THEN %s::timestamptz ELSE %s::timestamptz END"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, OLD, now - timedelta(days=3), now - timedelta(minutes=10), OLD + RUN + PENDING),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
        " SELECT gen_random_uuid(), %s, encode(sha256(('i' || n)::bytea), 'hex'), 'done', %s"
        " FROM generate_series(%s::integer, %s::integer) AS n",
        (ORG, now, OLD + 1, OLD + RUN),
    )
    owner.execute("ANALYZE hub.core_pull_intent, hub.core_pull_intent_run")
    params = (now - live.LIVE_WINDOW, sorted(WRITES), live.LIVE_LIMIT)
    assert len(writer.execute(live._PENDING, params).fetchall()) == live.LIVE_LIMIT
    plan = " ".join(str(row[0]) for row in writer.execute("EXPLAIN " + live._PENDING, params).fetchall())
    assert "core_pull_intent_recorded" in plan
    for index in range(CALLS):
        started = time.perf_counter()
        writer.execute(live._PENDING, params).fetchall()
        took = time.perf_counter() - started
        assert took <= BOUND, f"pending read call {index} took {took * 1000:.1f} ms (ADR-1191)"
