"""U-HUB-sessions (timing, ADR-1191; ADR-4686): every read of the continuations after a refusal of the model provider -
the job's page of stopped tasks, their stops, the due devices and the listing of a device's notices - stays below
100 ms with `OTHER_ROWS` continuations of other sessions and `STOPPED` stopped tasks on the measured device, and each
finds its rows by its index. Against a real PostgreSQL."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.db.pool import transaction
from agent_hub.models import refusals
from agent_hub.notices import model_wake as notices
from agent_hub.sessions import model_wake
from tests.platform.hub.attention.support import Situation, suspended_tries

BOUND_SECONDS = 0.1
CALLS, WARM = 50, 5
STOPPED = 30
OTHER_ROWS = 60_000
VOLUME = """
INSERT INTO hub.model_wake (id, wake_id, org_id, wg_id, task_id, session_id, stop_seq, event, reason, attempt, first_at,
  due_at, device_id, at)
SELECT CASE WHEN c.event = 'planned' THEN c.wake ELSE gen_random_uuid() END, c.wake, %(org)s, %(wg)s,
  md5('t' || (c.n %% 500)::text)::uuid, md5('s' || (c.n %% 500)::text)::uuid, c.n + 1, c.event, 'model_rate_limit',
  CASE WHEN c.event = 'planned' THEN 1 END, CASE WHEN c.event = 'planned' THEN c.at END,
  CASE WHEN c.event = 'planned' THEN c.at END, CASE WHEN c.event = 'delivered' THEN %(device)s::uuid END, c.at
FROM (SELECT g / 2 AS n, md5((g / 2)::text)::uuid AS wake, (ARRAY['planned', 'delivered'])[1 + g %% 2] AS event,
  %(now)s - make_interval(mins => g / 2) AS at FROM generate_series(0, %(rows)s - 1) g) c
"""
"""Continuations of 500 other sessions, planned and delivered, one a minute back from now."""


@pytest.mark.timing
def test_every_read_of_the_continuations_stays_below_100_ms(
    situation: Situation, owner: psycopg.Connection[Any]
) -> None:
    now = situation.hub.clock()
    device = str(situation.ops.device.id)
    values = {"org": situation.desk.org, "wg": situation.desk.wg, "device": device, "now": now, "rows": OTHER_ROWS}
    owner.execute(VOLUME, values)
    owner.execute("ANALYZE hub.model_wake")
    _passes(situation, "empty")
    tasks = []
    for _n in range(STOPPED):
        task, session = situation.working()
        situation.step(session, "idle", "model_rate_limit")
        tasks.append(UUID(task))
    owner.execute("ANALYZE hub.model_wake")
    situation.hub.clock.advance(30)
    now = situation.hub.clock()
    before = {"tasks": tasks, "reasons": list(model_wake.REASONS), "before": now - model_wake.GRACE}
    page = (list(model_wake.REASONS), model_wake._FIRST, model_wake.PAGE_LIMIT)
    reads: dict[str, tuple[str, Any, int]] = {
        "stopped": (model_wake.STOPPED_SQL, page, STOPPED),
        "stops": (model_wake._STOPS, before, STOPPED),
    }
    _measured(situation, reads)
    assert model_wake.run(situation.hub.app.state.hub) == {"planned": STOPPED}
    _passes(situation, "waiting")
    situation.hub.clock.advance(1200)
    now = situation.hub.clock()
    _measured(
        situation,
        {
            "due": (model_wake._DUE, {"now": now, "since": now - model_wake.HINTED}, 1),
            "listed": (notices._LISTED, {"device": device, "now": now, "limit": 200}, STOPPED),
        },
    )
    with transaction(situation.hub.pool) as connection:
        plan = "\n".join(
            row[0]
            for row in connection.execute(
                "EXPLAIN " + model_wake._DUE, {"now": now, "since": now - timedelta(hours=1)}
            ).fetchall()
        )
    assert "model_wake_due" in plan, plan


@pytest.mark.timing
def test_the_longest_chain_is_read_below_100_ms(situation: Situation, owner: psycopg.Connection[Any]) -> None:
    """A session refused for as long as the platform goes on, suspended in every wait: its whole chain, page by page."""
    task, session = situation.working()
    situation.step(session, "idle", "model_rate_limit")
    transitions = suspended_tries(situation, session, refusals.LONGEST)
    owner.execute("ANALYZE hub.session_transition")
    situation.hub.clock.advance(refusals.LONGEST.total_seconds())
    situation.step(session, "working", "platform_prompt")
    situation.step(session, "idle", "model_rate_limit")
    situation.hub.clock.advance(30)
    durations = []
    with transaction(situation.hub.pool) as connection:
        [stop] = model_wake.stops(connection, [UUID(task)], ["model_rate_limit"], situation.hub.clock())
        for _call in range(WARM + CALLS):
            began = time.perf_counter()
            chain = model_wake.chain(connection, stop)
            durations.append(time.perf_counter() - began)
            assert chain.ends(stop)
    slowest = max(durations[WARM:])
    print("ms max", "chain", round(slowest * 1000, 1), "transitions", transitions)
    assert slowest < BOUND_SECONDS
    page = model_wake.HISTORY_LIMIT
    _measured(situation, {"history": (model_wake._HISTORY, (session, stop.seq, page), page)})


def _passes(situation: Situation, name: str) -> None:
    """The whole pass of the job with nothing to decide, `CALLS` times after `WARM` ones."""
    durations = []
    for _call in range(WARM + CALLS):
        began = time.perf_counter()
        assert model_wake.run(situation.hub.app.state.hub) == {}
        durations.append(time.perf_counter() - began)
    slowest = max(durations[WARM:])
    print("ms max", "pass", name, round(slowest * 1000, 1))
    assert slowest < BOUND_SECONDS, name


def _rows_read(plan: dict[str, Any]) -> int:
    """The rows every scan of an executed plan read, those a filter dropped included."""
    own = 0
    if "Scan" in plan["Node Type"]:
        dropped = plan.get("Rows Removed by Filter", 0) + plan.get("Rows Removed by Index Recheck", 0)
        own = round((plan["Actual Rows"] + dropped) * plan["Actual Loops"])
    return own + sum(_rows_read(child) for child in plan.get("Plans", []))


def _measured(situation: Situation, reads: dict[str, tuple[str, Any, int]]) -> None:
    """Each statement `CALLS` times after `WARM` ones: its rows, and no execution over the bound."""
    with transaction(situation.hub.pool) as connection:
        for name, (statement, params, rows) in reads.items():
            durations = []
            for _call in range(WARM + CALLS):
                began = time.perf_counter()
                found = connection.execute(statement, params).fetchall()
                durations.append(time.perf_counter() - began)
                assert len(found) == rows, name
            slowest = max(durations[WARM:])
            [(executed,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
            print("ms max", name, round(slowest * 1000, 1), "rows read", _rows_read(executed[0]["Plan"]))
            assert slowest < BOUND_SECONDS, name
