"""U-HUB-models (timing, rule E-87, ADR-1191 sections 1 and 6; P1 of 2026-12-22): the read of the subscriptions that
refused a session itself with a `429` (`limits.rate_limited`, one statement per decision) and the device's outbox
(`POST /v1/device/outbox`) with such a `429`, which now leaves a decision made again for the refused session, answer
within 100 ms each, every single call, at a volume like production's: many observations of many sessions under many
keys (`OBSERVATIONS`, never deleted, E-66), a thousand candidate keys and a session with a long history of its own.
The read starts from the index `access_observation_session` (`session_id`, `at`) and never scans the table.

The volume is an estimate: no production row was read. Every statement of these tests is judged by the statement
budget as in every hub test (`tests/platform/hub/statement_budget.py`)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import limits
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _further, _settings
from tests.platform.hub.models.test_deferral import _now, _placed

pytestmark = [pytest.mark.timing, pytest.mark.timeout(1200)]

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
OBSERVATIONS = 500_000
"""Observations of other sessions (`hub.access_observation`): `429` and successes over the last weeks."""
OWN = 2_000
"""Observations of the measured session itself, most of them older than `limits.DEFER`."""
CANDIDATES = 1_000

_VOLUME = """
INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect, at,
  received_at)
SELECT gen_random_uuid(), md5('session' || i %% 20000)::uuid, 1, %(org)s, %(device)s,
  md5('key' || i %% 3000)::uuid::text, CASE WHEN i %% 3 = 0 THEN 'success' ELSE '429' END, NULL,
  CASE WHEN i %% 3 = 0 THEN 'success' ELSE 'deferred' END, %(now)s - i * interval '2 seconds',
  %(now)s - i * interval '2 seconds'
FROM generate_series(1, %(count)s) i
"""
_OWN = """
INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect, at,
  received_at)
SELECT gen_random_uuid(), %(session)s, 1, %(org)s, %(device)s, (%(keys)s::text[])[1 + i %% %(n)s], '429', NULL,
  'counted', %(now)s - i * interval '10 seconds', %(now)s - i * interval '10 seconds'
FROM generate_series(1, %(count)s) i
"""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def estate(keys: Keys) -> tuple[str, list[str]]:
    """A placed session on the first of two subscriptions and the volume (module docstring), loaded as the fixture's
    setup (`statement_budget.fixture_setup`); the session and the candidate keys of the read."""
    with statement_budget.fixture_setup("estate"):
        _settings(keys, "subscription")
        reader = keys.bill.scene.reader.id
        first, _second = _further(keys, reader, 10), _further(keys, reader, 20)
        session, _order = _placed(keys)
        candidates = [first, *(f"operator:file-{number}" for number in range(CANDIDATES - 1))]
        values = {"org": keys.org, "device": keys.device.id, "now": _now(keys), "session": session}
        with keys.hub.pool.connection() as connection:
            with connection.transaction():
                connection.execute(_VOLUME, {**values, "count": OBSERVATIONS})
                connection.execute(_OWN, {**values, "keys": candidates, "n": len(candidates), "count": OWN})
            connection.execute("ANALYZE hub.access_observation")
    return session, candidates


def test_the_read_of_a_sessions_own_429_and_the_outbox_answer_within_100_ms(
    keys: Keys, estate: tuple[str, list[str]]
) -> None:
    session, candidates = estate
    arguments = {
        "session": session,
        "since": _now(keys) - limits.DEFER,
        "keys": candidates,
        "effects": list(limits.COUNTS_FOR_SESSION),
    }
    with keys.hub.pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + limits._RATE_LIMITED, arguments))
    # the plan starts from the session's index and never scans the table
    assert "access_observation_session" in plan, plan
    assert "Seq Scan" not in plan, plan
    reads = []
    for _ in range(TRIES):
        with keys.hub.pool.connection() as connection:
            started = time.perf_counter()
            found = limits.rate_limited(connection, UUID(session), candidates, _now(keys))
            reads.append(time.perf_counter() - started)
        assert set(found) <= set(candidates)
    # the device's outbox with a `429` of the session on its current order, past the grace of the order
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)
    pushes = []
    for _ in range(TRIES):
        body = {
            "session_id": session,
            "seq": _current(keys, session)[0],
            "status": "429",
            "at": format_time(_now(keys)),
        }
        started = time.perf_counter()
        assert keys.status("access_observation", body, keys.device) == ("ok", None)
        pushes.append(time.perf_counter() - started)
        keys.hub.clock.advance(1)
    print(
        f"\nE-87 limits.rate_limited: slowest {max(reads) * 1000:.1f} ms of {TRIES}"
        f"\nE-87 POST /v1/device/outbox (429): slowest {max(pushes) * 1000:.1f} ms of {TRIES} (client)"
    )
    assert max(reads) < BOUND, reads
    assert max(pushes) < BOUND, pushes
