"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements and routes the outage notice adds or changes
answer within the maximum each at a volume like production's - the newest order of the organization without a wait
(`rules._SERVED`), the check whether a notice of the same outage exists (`rules._TOLD`, with `rules._ADMINS`) and the
whole rule (`rules.no_access_rule`), the state of the organization's subscriptions of both agent programs
(`access.org_outage`), a decision
that writes or finds the notice, and the routes `GET /v1/orgs/{org}/quotas` and `GET /v1/me/subscriptions` - over a
log of two million decisions of the organization, most of them orders without a wait as in production and the newest
ones waiting, and an admin with many other notifications. The plans read one row backwards from the end of the partial
indexes of migration `20261214221240_model_access_none` (`_read_by_index`).

The bound is judged only by a measuring run (ADR-3753). The plans are judged in every test run, over the same scene at
`SMALL` (`test_the_outage_notice_reads_one_row_by_the_partial_indexes`)."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import maximum
from agent_hub.models import access, candidate_rows
from agent_hub.notifications import rules
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.candidate_support import key_of
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _session, _settings
from tests.platform.hub.models.test_access_none import PROGRAMS, _admins, _held, _used_up
from tests.platform.hub.models.test_org_program_records import _announce
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
DECISIONS = 2_000_000
"""The decisions of the organization in the log (`hub.access_decision`, never pruned, E-66)."""
WAITING = 50_000
"""The newest of them wait (the outage); every older one is an order without a wait, as most decisions are."""
OTHERS = 200_000
"""Decisions of other organizations."""
SUBSCRIPTIONS = 20
"""Used-up subscriptions of each agent program beside the one with the earliest release."""
NOTIFICATIONS = 100_000
"""Other notifications of each admin."""
SMALL = {"decisions": 10_000, "waiting": 250, "others": 1_000, "notifications": 1_000}
"""The rows of the scene for the plans alone: enough that the planner prefers an index to the whole table."""
SEEDED = ("hub.access_decision", "hub.notification", "hub.org_member")
"""The tables `_estate` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""

_LOG = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait, reason,
  candidates, applied, decided_at)
SELECT gen_random_uuid(), gen_random_uuid(), 1, %(org)s, %(device)s, 'timer',
  CASE WHEN free THEN 'subscription' END, CASE WHEN free THEN 'shared' END, CASE WHEN free THEN %(record)s END,
  CASE WHEN free THEN NULL ELSE '{"until": "2026-12-14T21:40:00.000Z", "dfx_choice": false}'::jsonb END,
  CASE WHEN free THEN NULL ELSE 'model_quota_exhausted' END, '[]'::jsonb, true, %(t0)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i, LATERAL (SELECT i > %(waiting)s AS free) f
"""
_OTHERS = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait, reason,
  candidates, applied, decided_at)
SELECT gen_random_uuid(), gen_random_uuid(), 1, gen_random_uuid(), %(device)s, 'timer', 'subscription', 'shared',
  gen_random_uuid()::text, NULL, NULL, '[]'::jsonb, true, %(t0)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""
_NOTIFICATIONS = """
INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)
SELECT gen_random_uuid(), admin, 'task.idle', %(org)s, NULL, %(t0)s - i * interval '1 second'
FROM unnest(%(admins)s::uuid[]) admin, generate_series(1, %(count)s) i
"""
_FORGET = "DELETE FROM hub.notification WHERE kind = 'model.access_none'"
"""Test setup only: the next decision writes the notice again."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _estate(
    keys: Keys,
    *,
    decisions: int = DECISIONS,
    waiting: int = WAITING,
    others: int = OTHERS,
    notifications: int = NOTIFICATIONS,
) -> list[str]:
    """Every subscription of the organization of both agent programs used up, with the candidate list the job
    prepares, its log and its admins' notifications, at production's size unless the caller names another."""
    _settings(keys, "subscription")
    record = _used_up(keys, T0 + timedelta(hours=1))
    for program in PROGRAMS:
        for _ in range(SUBSCRIPTIONS):
            _held(keys, program, 100)
    _announce(keys, keys.device)
    config = keys.hub.config
    candidate_rows.rebuild(lambda: transaction(keys.hub.pool), config.platform_root_key, key_of(keys), T0)
    admins = _admins(keys)
    values: dict[str, Any] = {
        "org": keys.org,
        "device": keys.device.id,
        "record": record,
        "t0": T0 - timedelta(seconds=1),
        "count": decisions,
        "waiting": waiting,
        "admins": admins,
    }
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_LOG, values)
        connection.execute(_OTHERS, {**values, "count": others})
        connection.execute(_NOTIFICATIONS, {**values, "count": notifications})
        connection.execute("ANALYZE hub.access_decision, hub.notification, hub.org_member")
    return admins


def _slowest(call: Callable[[], object], before: Callable[[], object] | None = None) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile);
    `before` runs ahead of each call, outside the measure."""
    slowest = 0.0
    for _ in range(TRIES):
        if before is not None:
            before()
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _plan(keys: Keys, statement: str, params: Any) -> str:
    with keys.hub.pool.connection() as connection:
        found = connection.execute(f"EXPLAIN {statement}", params).fetchall()
    return "\n".join(str(row[0]) for row in found)


def _read_by_index(keys: Keys, admin: str) -> dict[str, Any]:
    """The newest order without a wait is one row read backwards from the end of its partial index, and the notice of
    an outage is found by its own partial index, each index probed by its keys; the values of the read `rules._TOLD`
    for `admin`."""
    org = UUID(keys.org)
    served = _plan(keys, rules._SERVED, (org,))
    assert "Limit" in served, served
    assert "Backward using access_decision_served" in served, served
    assert "Index Cond: (org_id = " in served, served
    told = {"admin": admin, "kind": rules.MODEL_ACCESS_NONE, "org": org, "since": datetime.min.replace(tzinfo=UTC)}
    plan = _plan(keys, rules._TOLD, told)
    assert "notification_access_none" in plan, plan
    assert re.search(r"Index Cond: \(\(recipient_id = .* AND \(org_id = ", plan), plan
    return told


def _started(keys: Keys) -> None:
    order = _decide(keys, _session(keys, keys.device), T0, trigger=access.START)
    assert order is not None
    assert order.wait_until is not None


@pytest.fixture
def estate(keys: Keys, migrated_db: HubDatabase) -> list[str]:
    """`_estate` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL, reported with the test, not hub work; the admins."""
    with statement_budget.fixture_setup("estate"):
        admins = _estate(keys)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return admins


def test_the_outage_notice_reads_one_row_by_the_partial_indexes(keys: Keys, migrated_db: HubDatabase) -> None:
    """`_read_by_index` in every test run, over a log and notifications of `SMALL` rows, vacuumed as well as analyzed:
    without the visibility map the planner rates another index of the notifications nearly the same."""
    admins = _estate(keys, **SMALL)
    quiet(migrated_db, *SEEDED)
    _read_by_index(keys, admins[0])


@pytest.mark.timing
def test_the_outage_notice_answers_within_the_maximum_at_production_volume(keys: Keys, estate: list[str]) -> None:
    admins = estate
    org = UUID(keys.org)
    told = _read_by_index(keys, admins[0])
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        outage = access.org_outage(connection, org, T0, platform)
        assert outage is not None
        assert outage.until == T0 + timedelta(hours=1)
        figures = {
            "_SERVED": _slowest(lambda: connection.execute(rules._SERVED, (org,)).fetchone()),
            "_ADMINS": _slowest(lambda: connection.execute(rules._ADMINS, (org,)).fetchall()),
            "_TOLD": _slowest(lambda: connection.execute(rules._TOLD, told).fetchone()),
            "org_outage": _slowest(lambda: access.org_outage(connection, org, T0, platform)),
        }
        with connection.transaction(force_rollback=True):
            # the whole rule as it writes the notice of a new outage, then finds it: rolled back afterwards
            figures["no_access_rule"] = _slowest(lambda: rules.no_access_rule(connection, org, None, T0))
    figures["decide (writes the notice)"] = _slowest(lambda: _started(keys), lambda: keys.execute(_FORGET))
    figures["decide (finds the notice)"] = _slowest(lambda: _started(keys))
    writer = keys.bill.scene.writer
    figures["GET /v1/orgs/{org}/quotas"] = _slowest(lambda: _ok(writer.browser.get(f"/v1/orgs/{org}/quotas")))
    figures["GET /v1/me/subscriptions"] = _slowest(lambda: _ok(writer.browser.get("/v1/me/subscriptions")))
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _ok(response: Any) -> None:
    assert response.status_code == 200, response.text
