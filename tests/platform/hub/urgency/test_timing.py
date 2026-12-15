"""ADR-1191 section 6 (owner rule of 2026-12-14, "ein api call bei agent hub darf nie länger brauchen als 100ms"): the
hub calls ADR-1148 adds to or changes answer every single request within 100 ms at a volume like production's, and so
does every statement behind them.

- `GET /v1/tasks/{task}` of a held task (`urgency_hold`: the open hold and the stored figure of its organization,
  `agent_hub.urgency.store.task_hold`).
- `GET /v1/me/subscriptions/summary`, once without a variant and once per variant as the page reads it
  (`urgency_holds`: the held tasks of the caller's organizations and their stored figures, `store.summary_holds`).
- `PUT /v1/tasks/{task}/fields` that changes the urgency of a held task (the decision made again inside the request,
  `agent_hub.urgency.task_fields`).
- The statements behind them and behind the attention derivation of a held task (`store.held_sessions`,
  `store.task_hold`, `store.summary_holds`, `attention.store.refresh`), each on its own.

The volume (`VOLUME`) is that of the largest workgroup: `TASKS` tasks with `SESSIONS_PER_TASK` main sessions each
(200,000 sessions), a hold that ended for every second session (100,000 rows of `hub.urgency_hold`), `OPEN` live main
sessions held now, and `SUBSCRIPTIONS` further subscriptions released for the organization with a reading each, so the
figure is computed over as many rows as an organization has. Each request is measured on its own, from the client's
call to its answer through the hub app (signature and rights, the worker thread, every statement, the JSON answer and
the client's contract check, so the figure is an upper bound of section 2), and every single one must hold the bound -
no percentile and no second round (ADR-1191 section 2). Each call is sent once as a warm-up first, which is not
measured; every request after it is measured exactly once. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import store as attention
from agent_hub.config import HubConfig, load_config
from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.features import Switches
from agent_hub.sessions.effects import Effects
from agent_hub.urgency import jobs
from agent_hub.urgency import store as urgency
from tests.platform.hub.conftest import HubDatabase, hub_environ
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.urgency.support import now, recorded, started, subject

pytestmark = pytest.mark.timing

BOUND_MS = 100.0
TASKS = 20_000
SESSIONS_PER_TASK = 10
"""200,000 main sessions of the workgroup."""
OPEN = 2_000
"""Live main sessions held now (one per task of the first `OPEN` tasks)."""
SUBSCRIPTIONS = 20
"""Further subscriptions released for the organization, each read once."""
ROUNDS = 30
"""Measured requests of each call."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
VOLUME = f"""
CREATE TEMP TABLE volume_task AS SELECT {V7} AS id, i FROM generate_series(1, {TASKS}) i;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, 'idle', now() - make_interval(days => 1 + i %% 300),
  now() - make_interval(hours => i %% 2000), now() - make_interval(hours => i %% 2000) FROM volume_task;
CREATE TEMP TABLE volume_session AS SELECT {V7} AS id, t.id AS task_id, t.i, s
  FROM volume_task t CROSS JOIN generate_series(1, {SESSIONS_PER_TASK}) s;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT id, task_id, %(org)s::uuid, %(wg)s::uuid, %(owner)s::uuid, %(device)s::uuid, 0,
  CASE WHEN s = 1 AND i <= {OPEN} THEN 'idle' ELSE 'stopped' END,
  now() - make_interval(hours => 100 - s), CASE WHEN s = 1 AND i <= {OPEN} THEN NULL
  ELSE now() - make_interval(hours => 99 - s) END FROM volume_session;
INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent, measured_at,
  held_at, released_at, release_cause, release_percent)
SELECT {V7}, id, task_id, %(org)s::uuid, 'normal', 6, 'general', 4.5, now() - make_interval(hours => 100 - s),
  now() - make_interval(hours => 100 - s), now() - make_interval(hours => 99 - s), 'figure', 7.5
FROM volume_session WHERE s %% 2 = 0;
INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent, measured_at,
  held_at)
SELECT {V7}, id, task_id, %(org)s::uuid, 'normal', 6, 'general', 4.5, now() - make_interval(mins => 5),
  now() - make_interval(mins => 5)
FROM volume_session WHERE s = 1 AND i <= {OPEN};
ANALYZE hub.task, hub.session, hub.urgency_hold
"""
"""The history of `TASKS` further tasks of the workgroup (module docstring)."""


@pytest.fixture
def hub_config(migrated_db: HubDatabase, start_credit: str, switches: Switches | None) -> HubConfig:
    """The billing suites' hub configuration with the feature switches of the test."""
    config = load_config(
        hub_environ(
            migrated_db,
            AGENT_HUB_BILLING_START_CREDIT_USD=start_credit,
            AGENT_HUB_PLATFORM_BUDGET_USD_PER_ORG_DAY="",
        )
    )
    return config if switches is None else dataclasses.replace(config, features=switches)


def timed(call: Callable[[], Any]) -> float:
    """The time of one call in ms."""
    start = time.perf_counter()
    call()
    return (time.perf_counter() - start) * 1000


def measured(call: Callable[[], Any]) -> list[float]:
    """One warm-up, then `ROUNDS` calls measured each on its own."""
    call()
    return [timed(call) for _ in range(ROUNDS)]


def _ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def test_every_call_and_statement_holds_the_bound(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    for _ in range(SUBSCRIPTIONS):
        _further(keys, keys.bill.scene.writer.id, 95.0)
    task, session = started(keys)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER],
        session,
    )
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    [(wg, user, device)] = keys.rows("SELECT wg_id, owner_id, device_id FROM hub.session WHERE id = %s", session)
    params = {"org": keys.org, "wg": wg, "owner": user, "device": device}
    for statement in VOLUME.split(";\n"):
        if statement.strip():
            owner.execute(statement, params)
    # the stored figure (ADR-1148 section 7): the job computes it, the reads only read it
    figures_of = {"urgency.sweep (figures, one organization)": measured(lambda: jobs.figures(keys.hub))}
    browser = keys.bill.scene.writer.browser
    assert _ok(browser.get(f"/v1/tasks/{task}"))["urgency_hold"]["session_id"] == session
    [held] = _ok(browser.get("/v1/me/subscriptions/summary"))["urgency_holds"]["orgs"]
    assert held["held"] == OPEN + 1
    urgencies = iter(["low", "high"] * ROUNDS)
    figures: dict[str, list[float]] = {
        "GET /v1/tasks/{task}": measured(lambda: _ok(browser.get(f"/v1/tasks/{task}"))),
        "GET /v1/me/subscriptions/summary": measured(lambda: _ok(browser.get("/v1/me/subscriptions/summary"))),
        "GET /v1/me/subscriptions/summary?variant=general": measured(
            lambda: _ok(browser.get("/v1/me/subscriptions/summary", params={"variant": "general"}))
        ),
        "GET /v1/me/subscriptions/summary?variant=fable": measured(
            lambda: _ok(browser.get("/v1/me/subscriptions/summary", params={"variant": "fable"}))
        ),
        "PUT /v1/tasks/{task}/fields (urgency)": measured(
            lambda: _ok(browser.put(f"/v1/tasks/{task}/fields", json={"urgency": next(urgencies)}))
        ),
    }
    with keys.hub.pool.connection() as connection:
        statements: dict[str, Callable[[], Any]] = {
            "urgency.store.task_hold": lambda: urgency.task_hold(connection, task),
            "urgency.store.summary_holds": lambda: urgency.summary_holds(connection, user),
            "attention.store.refresh (held task)": lambda: attention.refresh(connection, task, now(keys), Effects()),
            "urgency.store.held_sessions": lambda: urgency.held_sessions(connection, [UUID(session)]),
            "urgency.store.keep_figure": lambda: urgency.keep_figure(
                connection, UUID(keys.org), "general", (5.0, now(keys)), now(keys)
            ),
        }
        for name, call in statements.items():
            with connection.transaction():
                figures[name] = measured(call)
    report = "\n".join(
        f"| `{name}` | {ROUNDS} | {sorted(times)[len(times) // 2]:.1f} | {max(times):.1f} |"
        for name, times in {**figures, **figures_of}.items()
    )
    print("\nTIMING\n" + report)
    # the job is no call (ADR-1191 section 3): it is reported, not bound
    assert all(max(times) < BOUND_MS for times in figures.values()), report
