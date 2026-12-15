"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements and routes the outage notice adds or changes
answer within 100 ms each at a volume like production's - the check whether a notice of the same outage exists
(`rules._TOLD`, with `rules._ADMINS`) and the whole rule (`rules.no_access_rule`), the state of the organization's
subscriptions (`access.org_outage`), a decision that writes the notice, and the routes `GET /v1/orgs/{org}/quotas`
and `GET /v1/me/subscriptions` - over a log of half a million decisions of the organization whose newest order
without a wait lies far behind its waiting ones, and an admin with many other notifications. The plans of `_TOLD` use
the partial indexes of migration `20261214221240_model_access_none`."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.models import access
from agent_hub.notifications import rules
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _session
from tests.platform.hub.models.test_access_none import _admins, _platform, _used_up

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
DECISIONS = 500_000
"""The decisions of the organization in the log (`hub.access_decision`, never pruned, E-66)."""
WAITING_SHARE = 0.9
"""The newest nine tenths of them wait: the newest order without a wait lies 450 000 decisions back."""
OTHERS = 200_000
"""Decisions of other organizations."""
NOTIFICATIONS = 100_000
"""Other notifications of each admin."""

_LOG = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait, reason,
  candidates, applied, decided_at)
SELECT gen_random_uuid(), gen_random_uuid(), 1, %(org)s, %(device)s, 'timer',
  CASE WHEN free THEN 'subscription' END, CASE WHEN free THEN 'file' END, CASE WHEN free THEN 'operator:herni' END,
  CASE WHEN free THEN NULL ELSE '{"until": "2026-12-14T21:40:00.000Z", "dfx_choice": false}'::jsonb END,
  CASE WHEN free THEN NULL ELSE 'model_quota_exhausted' END, '[]'::jsonb, true, %(t0)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i, LATERAL (SELECT i > %(waiting)s AND i %% 10 = 0 AS free) f
"""
_OTHERS = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait, reason,
  candidates, applied, decided_at)
SELECT gen_random_uuid(), gen_random_uuid(), 1, gen_random_uuid(), %(device)s, 'timer', 'subscription', 'file',
  'operator:other', NULL, NULL, '[]'::jsonb, true, %(t0)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""
_NOTIFICATIONS = """
INSERT INTO hub.notification (id, recipient_id, kind, org_id, ref, created_at)
SELECT gen_random_uuid(), admin, 'task.idle', %(org)s, NULL, %(t0)s - i * interval '1 second'
FROM unnest(%(admins)s::uuid[]) admin, generate_series(1, %(count)s) i
"""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _estate(keys: Keys) -> list[str]:
    """The organization's only subscription used up, its log and its admins' notifications at production's size."""
    _platform(keys)
    _used_up(keys, T0 + timedelta(hours=1))
    admins = _admins(keys)
    values: dict[str, Any] = {
        "org": keys.org,
        "device": keys.device.id,
        "t0": T0 - timedelta(seconds=1),
        "count": DECISIONS,
        "waiting": int(DECISIONS * WAITING_SHARE),
        "admins": admins,
    }
    with keys.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_LOG, values)
        connection.execute(_OTHERS, {**values, "count": OTHERS})
        connection.execute(_NOTIFICATIONS, {**values, "count": NOTIFICATIONS})
        connection.execute("ANALYZE hub.access_decision, hub.notification, hub.org_member")
    return admins


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _plan(keys: Keys, statement: str, params: dict[str, Any]) -> str:
    with keys.hub.pool.connection() as connection:
        found = connection.execute(f"EXPLAIN {statement}", params).fetchall()
    return "\n".join(str(row[0]) for row in found)


@pytest.mark.timing
def test_the_outage_notice_answers_within_100_ms_at_production_volume(keys: Keys) -> None:
    admins = _estate(keys)
    org = UUID(keys.org)
    told = {"admin": admins[0], "kind": rules.MODEL_ACCESS_NONE, "org": org}
    plan = _plan(keys, rules._TOLD, told)
    assert "access_decision_served" in plan, plan
    assert "notification_access_none" in plan, plan
    with keys.hub.pool.connection() as connection:
        platform = platform_state(connection, keys.hub.config.platform_root_key)
        figures = {
            "_ADMINS": _slowest(lambda: connection.execute(rules._ADMINS, (org,)).fetchall()),
            "_TOLD": _slowest(lambda: connection.execute(rules._TOLD, told).fetchone()),
            "org_outage": _slowest(lambda: access.org_outage(connection, org, T0, platform)),
        }
        with connection.transaction(force_rollback=True):
            # the whole rule as it writes the notice of a new outage, then finds it: rolled back afterwards
            figures["no_access_rule"] = _slowest(lambda: rules.no_access_rule(connection, org, None, T0))
    started = time.perf_counter()
    order = _decide(keys, _session(keys, keys.device), T0, trigger=access.START)
    figures["decide (writes the notice)"] = time.perf_counter() - started
    assert order is not None
    assert order.wait_until is not None
    writer = keys.bill.scene.writer
    figures["GET /v1/orgs/{org}/quotas"] = _slowest(lambda: _ok(writer.browser.get(f"/v1/orgs/{org}/quotas")))
    figures["GET /v1/me/subscriptions"] = _slowest(lambda: _ok(writer.browser.get("/v1/me/subscriptions")))
    print("\n".join(f"E-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _ok(response: Any) -> None:
    assert response.status_code == 200, response.text
