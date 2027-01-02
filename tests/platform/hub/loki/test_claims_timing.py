"""U-HUB-loki-claims (timing, rule E-87, ADR-1191 section 6): `POST /v1/device/loki/claim` answers within the maximum,
each single request, at a volume like production's, and so does each of its statements (#2513: the claim takes the
session row `FOR NO KEY UPDATE SKIP LOCKED` after the audit lock, `agent_hub.loki.claims`, "Locks").

The volume is the one of `test_query_timing` (`test_program_limits_timing.volume`: 300,000 sessions of 10,000 owners,
most of them ended, and 50,000 earlier log queries of other tasks). The timer holds each request (ADR-1191 section 2),
and the hub's line of each request (`agent_hub.http.timing`) is printed beside it. The session lookups of the claim are
also timed alone, the unlocked one and the held one, each executed `PROBES` times after `WARM` warm ones, with the plan
of the held one.

The figures before #2513 are taken by this file on the merge base's source with `AGENT_HUB_E87_BEFORE=1` (the claim
without the held lookup, the same answers); CI never sets it."""

from __future__ import annotations

import logging
import os
import re
import statistics
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.loki import claims, service
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.loki.support import Logs, LogStore
from tests.platform.hub.loki.test_claims import claim
from tests.platform.hub.loki.test_query_timing import estate  # noqa: F401 - the volume fixture, shared

pytestmark = pytest.mark.timing

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
BOUND = maximum.of_seconds("POST /v1/device/loki/claim")
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
WARM = 20
PROBES = 200
FIND = "SELECT task_id, org_id, wg_id FROM hub.session WHERE id = %s AND device_id = %s AND state <> ALL(%s)"
"""The claim's session lookup (`claims.FIND`), written out so the merge base's source is measured the same way."""
HELD = f"{FIND} FOR NO KEY UPDATE SKIP LOCKED"
"""The lookup #2513 adds under the audit lock."""
ROWS = "SELECT reltuples::bigint FROM pg_catalog.pg_class WHERE oid = 'hub.session'::regclass"
HUB_LINE = re.compile(
    r"hub\.request method=POST route=/v1/device/loki/claim kind=plain status=\d+ ms=([0-9.]+) max_ms=[0-9.]+"
    r" budget=(?P<budget>\w+) statements=(\d+) db_ms=([0-9.]+)"
)
"""The hub's line of one request (`agent_hub.http.timing.RequestClock`); `budget` is `ok` or `over`."""


def _probe(logs: Logs, session: str, statement: str) -> list[float]:
    """`PROBES` executions of `statement` for the measured session after `WARM` warm ones, each in a transaction of
    its own as in the claim, in seconds."""
    values = (session, logs.ops.device.id, list(service.ENDED))
    found = []
    with logs.ops.hub.pool.connection() as connection:
        for index in range(WARM + PROBES):
            with connection.transaction(force_rollback=True):
                started = time.perf_counter()
                assert connection.execute(statement, values).fetchone() is not None
                if index >= WARM:
                    found.append(time.perf_counter() - started)
    return found


def _plan(logs: Logs, session: str) -> str:
    with logs.ops.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        rows = connection.execute(
            f"EXPLAIN (ANALYZE, BUFFERS) {HELD}", (session, logs.ops.device.id, list(service.ENDED))
        ).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def _ms(found: list[float]) -> str:
    ordered = sorted(found)
    p99 = ordered[max(0, round(len(ordered) * 0.99) - 1)]
    return f"median {statistics.median(ordered) * 1000:.3f} / p99 {p99 * 1000:.3f} / slowest {ordered[-1] * 1000:.3f}"


def test_a_claim_answers_within_the_maximum_at_production_volume(
    logs: Logs,
    store: LogStore,
    estate: tuple[str, str],  # noqa: F811 - the shared fixture
    caplog: pytest.LogCaptureFixture,
    owner: psycopg.Connection[Any],
) -> None:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    _task, session = estate
    if not BEFORE:
        assert claims.FIND == FIND  # the statement timed alone below is the claim's own
    found = []
    for position in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            answer = claim(logs, session, logs.ops.device, position)
            found.append(time.perf_counter() - started)
        assert (answer.status_code, answer.json()) == (200, {"granted": True})
    lines = [line for record in caplog.records if (line := HUB_LINE.search(record.getMessage())) is not None]
    hub = [(float(line.group(1)), int(line.group(3)), float(line.group(4))) for line in lines]
    # the planner's count after the volume's `ANALYZE`: a `count(*)` of the table would itself be a slow statement
    [(sessions,)] = owner.execute(ROWS).fetchall()
    probes = {"unlocked lookup": _probe(logs, session, FIND), "held lookup": _probe(logs, session, HELD)}
    print(
        f"\nE-87 {'before' if BEFORE else 'after'} #2513, hub.session about {sessions} rows"
        f"\nE-87 POST /v1/device/loki/claim: {max(found) * 1000:.1f} ms; every call ms"
        f" {[round(value * 1000, 1) for value in found]}"
        f"\nE-87 hub POST /v1/device/loki/claim: {max(item[0] for item in hub):.1f} ms; every call (ms, statements,"
        f" db ms) {hub}"
        + "".join(f"\nE-87 statement {name} ms: {_ms(times)}" for name, times in probes.items())
        + f"\nE-87 plan of the held lookup:\n{_plan(logs, session)}"
    )
    assert len(hub) == TRIES
    assert [line["budget"] for line in lines] == ["ok"] * TRIES, [line.group(0) for line in lines]
    assert all(item[0] < BOUND * 1000 for item in hub), hub
    assert max(found) < BOUND, found
    assert all(max(times) < BOUND for times in probes.values()), probes
