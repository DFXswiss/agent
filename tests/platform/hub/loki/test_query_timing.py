"""U-HUB-loki (timing, rule E-87, ADR-1191 section 6): `POST /v1/device/loki/query` answers within the maximum, each
single request, at a volume like production's (#2271: the check of the task's sessions compares the families of the
task's pin and of a session's own combination with the closed list `agent_hub.agents.combinations.LOG_PROVIDERS`,
`agent_hub.loki.service.OUTSIDE`, at the admission and again before the answer is relayed).

The volume is the one of `test_program_limits_timing.volume` (300,000 sessions of 10,000 owners, most of them ended,
20,000 tasks pinned to the second program's family, the long logs of decisions, limits and observations) and 50,000
earlier log queries of other tasks. The log store is the test double (`LogStore`), so the figure is the hub's own: the
registration of the operation is outside the timer, the request with the admission, the store's answer and the finish
inside it, and the hub's line of each request (`agent_hub.http.timing`) is printed beside it.

The figures before #2271 are taken by this file on the merge base's source with `AGENT_HUB_E87_BEFORE=1`: there a
session of a task pinned to the second program is refused (`rights_denied`, the rule before 2026-12-23), so only the
time is compared. CI never sets it.

A device that announced `loki.pending` waits for the store in no request (contracts/changes/LOKI-PENDING.md): with a
store that works longer than the default maximum on each query, every request of it - the one that accepts the query and
each one that asks for its answer - is within the default maximum: the higher
one of the endpoint is for a runner without `loki.pending`, whose request waits for the store."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any

import psycopg
import pytest

from agent_hub.device.features import LOKI_PENDING
from agent_hub.http import maximum, timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.loki.support import Logs, LogStore
from tests.platform.hub.models.test_program_limits_timing import SEEDED, volume
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
BOUND = maximum.of_seconds("POST /v1/device/loki/query")
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
LOG_QUERIES = 50_000
APART = 61.0
"""Seconds between two timed requests: each one finds the bounds of a minute free (`service.MAX_PER_MINUTE_TASK`)."""
HUB_LINE = re.compile(
    r"hub\.request method=POST route=/v1/device/loki/query kind=plain status=\d+ ms=([0-9.]+) max_ms=[0-9.]+"
    r" budget=(?P<budget>\w+) statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`); `budget` is `ok` or `over`."""

_LOG_QUERIES = """
INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id, logql,
  range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)
SELECT gen_random_uuid(), 1, s.org_id, s.wg_id, s.task_id, s.id, s.owner_id, s.device_id, '{app="api"}',
  %(now)s - interval '2 hours', %(now)s - interval '1 hour', 100, 'backward', 'ok', 3,
  %(now)s - s.i * interval '1 minute', %(now)s - s.i * interval '1 minute'
FROM (SELECT x.*, row_number() OVER (ORDER BY x.id) AS i FROM hub.session x WHERE x.state = 'stopped'
  ORDER BY x.id DESC LIMIT %(count)s) s
"""


@pytest.fixture
def estate(logs: Logs, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> tuple[str, str]:
    """A released workgroup, a task with a working session on the first program's subscription, the volume around it
    (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`); the task and session."""
    logs.released()
    task, session = logs.session("subscription")
    # the measured task keeps the first program's pin: the volume pins every task without one to the second program
    logs.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'claude-code', 'claude', 'subscription', now())",
        task,
    )
    with statement_budget.fixture_setup("estate"):
        volume(logs.ops.hub, owner, session, [])
        with logs.ops.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_LOG_QUERIES, {"count": LOG_QUERIES, "now": logs.ops.hub.clock()})
        owner.execute("ANALYZE hub.log_query")
        quiet(migrated_db, *SEEDED, "hub.log_query")
    return task, session


def _timed(logs: Logs, session: str) -> tuple[list[float], list[str]]:
    """`TRIES` requests of a new accepted `loki.query` of `session`, each timed on its own (ADR-1191 section 2): the
    durations in seconds and the outcomes."""
    found, outcomes = [], []
    for _ in range(TRIES):
        logs.ops.hub.clock.advance(APART)
        operation = logs.accepted(session)
        with contracts_after():
            started = time.perf_counter()
            answer = logs.answer(operation, session)
            found.append(time.perf_counter() - started)
        outcomes.append(str(answer["outcome"]))
    return found, outcomes


def test_a_log_query_answers_within_the_maximum_at_production_volume(
    logs: Logs, store: LogStore, estate: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    task, session = estate
    figures: dict[str, list[float]] = {}
    figures["POST /v1/device/loki/query (first program)"], first = _timed(logs, session)
    assert first == ["ok"] * TRIES
    # a task pinned to the second program's family: admitted since ADR-775 section 3 as amended on 2026-12-23
    pinned_task, pinned = logs.session("subscription")
    logs.desk.execute(
        "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
        " VALUES (%s, 'codex-app-server', 'openai', 'subscription', now())",
        pinned_task,
    )
    figures["POST /v1/device/loki/query (second program)"], second = _timed(logs, pinned)
    assert second == ["failed" if BEFORE else "ok"] * TRIES
    assert len(store.requests) == TRIES * (1 if BEFORE else 2)
    assert task != pinned_task
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    hub = [(float(line.group(1)), int(line.group(3)), float(line.group(4))) for line in lines]
    print(
        f"\nE-87 hub POST /v1/device/loki/query: {max(item[0] for item in hub):.1f} ms;"
        f" every call (ms, statements, db ms) {hub}"
    )
    assert len(hub) == 2 * TRIES
    assert [line["budget"] for line in lines] == ["ok"] * len(lines), [line.group(0) for line in lines]
    assert all(item[0] < BOUND * 1000 for item in hub), hub
    assert all(max(found) < BOUND for found in figures.values()), figures


def test_no_request_of_an_accepted_query_waits_for_the_store(
    logs: Logs, store: LogStore, estate: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    _task, session = estate
    logs.announce(LOKI_PENDING)
    store.seconds = 1.5 * maximum.DEFAULT_SECONDS
    asked = 0
    for _ in range(TRIES):
        logs.ops.hub.clock.advance(APART)
        operation = logs.accepted(session)
        answer = {"outcome": "pending"}
        while answer == {"outcome": "pending"}:
            with contracts_after():
                answer = logs.answer(operation, session)
            asked += 1
            time.sleep(0.05)
        assert answer["outcome"] == "ok"
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    found = [float(line.group(1)) for line in lines]
    print(f"\nE-87 hub POST /v1/device/loki/query, accepted: {max(found):.1f} ms the slowest of {len(found)} requests")
    assert len(store.requests) == TRIES
    assert len(found) == asked > 2 * TRIES
    assert [line["budget"] for line in lines] == ["ok"] * len(lines), [line.group(0) for line in lines]
    assert max(found) < maximum.DEFAULT_MS, found
