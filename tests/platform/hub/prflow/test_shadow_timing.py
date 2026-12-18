"""U-HUB-prflow shadow (timing, ADR-1191): every statement of the job `prflow.shadow` stays within 100 ms on each single
call, on a real PostgreSQL, at a volume above the core repositories' real one.

The job runs outside every request, but each of its statements runs in a transaction of its own and holds rows a
request may need, so each one is bounded like a request's (ADR-1191 section 3). Seeded: `OPEN` open pull requests,
`ENDED_OLD` closed ones outside the window (E-66 keeps them; the candidates' read must not walk them), `ENDED_NEW`
closed within it, and `PER_PULL` recorded intents of `HEADS` heads for each open pull request. Measured: both
candidate statements, the view, what was recorded and the insert of a pass's intents - every call, never an average.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import store
from agent_hub.prflow.plan import Intent, intent_key
from tests.platform.hub.conftest import FixedClock

BOUND = 0.100
CALLS = 20
OPEN = 3_000
ENDED_OLD = 20_000
ENDED_NEW = 50
PER_PULL = 40
HEADS = 4
ORG = UUID("01930000-0000-7000-8000-000000000002")


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    repo = UUID(str(uuid7()))
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', true,"
        " CASE WHEN n <= %s THEN 'open' ELSE 'closed' END, 'develop', 'feature', lpad(to_hex(n), 40, '0'), %s, %s,"
        " CASE WHEN n <= %s THEN NULL WHEN n <= %s THEN %s::timestamptz ELSE %s::timestamptz END,"
        " 'draft', true, false, false, %s, 'reconcile' FROM generate_series(1, %s) AS n",
        (
            ORG,
            repo,
            OPEN,
            now,
            now,
            OPEN,
            OPEN + ENDED_NEW,
            now - timedelta(minutes=5),
            now - timedelta(days=30),
            now,
            OPEN + ENDED_NEW + ENDED_OLD,
        ),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop', '{\"fork\": false}', true, %s, %s"
        " FROM generate_series(1, %s) AS n",
        (repo, ORG, now, now, OPEN),
    )
    owner.execute(
        "INSERT INTO hub.pr_flow_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " SELECT gen_random_uuid(), %s, %s, n, lpad(to_hex(n * 10 + h), 40, '0'), 'status',"
        " encode(sha256((n || ':' || h || ':' || k)::bytea), 'hex'), 'shadow', '{\"description\": \"x\"}',"
        " %s::timestamptz - (h * interval '1 hour') + (k * interval '1 second')"
        " FROM generate_series(1, %s) AS n, generate_series(1, %s) AS h, generate_series(1, %s) AS k",
        (ORG, repo, now, OPEN, HEADS, PER_PULL // HEADS),
    )
    owner.execute("ANALYZE hub.core_pull, hub.core_pull_facts, hub.pr_flow_intent, hub.core_repo")
    return repo


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"


@pytest.mark.timing
def test_every_statement_of_the_shadow_job_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock
) -> None:
    repo = _seed(owner, clock)
    now = clock()
    opened, ended = store.candidates(writer, 200, now)
    assert (len(opened), len(ended)) == (200, ENDED_NEW)
    _each_call("candidates", lambda: store.candidates(writer, 200, now))
    _each_call("candidates after", lambda: store.candidates(writer, 200, now, opened[-1]))
    middle = OPEN // 2
    pull = store.read_pull(writer, repo, middle)
    assert pull is not None
    assert pull.view.previous_head is not None
    _each_call("read_pull", lambda: store.read_pull(writer, repo, middle))
    _each_call("read_done", lambda: store.read_done(writer, pull))
    counter = iter(range(10_000))

    def record() -> None:
        attempt = str(next(counter))
        key = intent_key(pull.view.repo, middle, pull.view.head_sha, "status", attempt)
        with writer.transaction():
            store.record(writer, pull, [Intent("status", key, pull.view.head_sha, {"description": attempt})], now)

    _each_call("record", record)
