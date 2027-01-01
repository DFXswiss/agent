"""U-HUB-models (timing, rule E-87, ADR-1191 sections 1 and 6; P1 of 2026-12-22): the read of the subscriptions that
refused a session itself with a `429` (`limits.rate_limited`, one statement per decision) and the device's outbox
(`POST /v1/device/outbox`, V2 of `docs/platform/hub-call-inventory.md`) with such a `429`, which leaves the decision
for the refused session to the worker right after the answer, answer within the maximum each, every single call, at a
volume like production's: many observations of many sessions under many keys (`OBSERVATIONS`, never deleted, E-66), a
thousand candidate keys and a session with a long history of its own.
The read starts from the index `access_observation_session` (`session_id`, `at`) and never scans the table.

The volume is an estimate: no production row was read. Every statement of these tests is judged by the statement
budget as in every hub test (`tests/platform/hub/statement_budget.py`).

The bound is judged only by a measuring run (ADR-3753). The plan of the read is judged in every test run as well, over
fewer rows (`test_the_read_of_a_sessions_own_429_starts_from_the_sessions_index`)."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum, timing
from agent_hub.models import limits
from agent_hub.notifications import signals
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _current, _further, _settings
from tests.platform.hub.models.test_deferral import _now, _placed

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
"""The run on the base branch's source for the figure before the change (ADR-1191 section 6: this file copied into a
worktree of the base); never set in CI."""
AFTER_ONLY = pytest.mark.skipif(BEFORE, reason="a call of this change has no figure on the base branch")
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
OBSERVATIONS = 500_000
"""Observations of other sessions (`hub.access_observation`): `429` and successes over the last weeks."""
OWN = 2_000
"""Observations of the measured session itself, all within `limits.LONGEST_WAIT`, so the read meets every one."""
CANDIDATES = 1_000
HUB_LINE = re.compile(r"hub\.request method=POST route=/v1/device/outbox kind=\w+ status=\d+ ms=([0-9.]+)")
"""The hub's own line of one push (`agent_hub.http.timing.RequestClock`: from the hand-over of the request to the last
byte of its answer, ADR-1191 section 2)."""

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
    """The hub's settings bound, and the decision a push leaves for after its answer on the real notification worker
    (`real_decisions`), as in production, not inline in the call as the test hub's default runs it."""
    settings.bind(keys.hub.config)
    with real_decisions(keys.hub):
        yield
    settings.unbind()


def _load(
    keys: Keys, *, observations: int = OBSERVATIONS, own: int = OWN, among: int = CANDIDATES
) -> tuple[str, list[str]]:
    """A placed session on the first of two subscriptions and the volume (module docstring), `among` candidates; the
    session and the candidate keys of the read."""
    _settings(keys, "subscription")
    reader = keys.bill.scene.reader.id
    first, _second = _further(keys, reader, 10), _further(keys, reader, 20)
    session, _order = _placed(keys)
    candidates = [first, *(uuid7() for _ in range(among - 1))]
    values = {"org": keys.org, "device": keys.device.id, "now": _now(keys), "session": session}
    with keys.hub.pool.connection() as connection:
        with connection.transaction():
            connection.execute(_VOLUME, {**values, "count": observations})
            connection.execute(_OWN, {**values, "keys": candidates, "n": len(candidates), "count": own})
        connection.execute("ANALYZE hub.access_observation")
    return session, candidates


@pytest.fixture
def estate(keys: Keys) -> tuple[str, list[str]]:
    """`_load` at the volume like production's, as the fixture's setup (`statement_budget.fixture_setup`)."""
    with statement_budget.fixture_setup("estate"):
        return _load(keys)


def _starts_from_the_session(keys: Keys, session: str, candidates: list[str]) -> None:
    """The plan of the read starts from the session's index and never scans the table."""
    arguments = {
        "session": session,
        "since": _now(keys) - limits.LONGEST_WAIT,
        "keys": candidates,
        "effects": list(limits.COUNTS_FOR_SESSION),
        "defer": limits.DEFER,
        "shortest": limits.SHORTEST_WAIT,
        "longest": limits.LONGEST_WAIT,
    }
    with keys.hub.pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + limits._RATE_LIMITED, arguments))
    assert "access_observation_session" in plan, plan
    assert "Seq Scan" not in plan, plan


def test_the_read_of_a_sessions_own_429_starts_from_the_sessions_index(keys: Keys, migrated_db: HubDatabase) -> None:
    """`_starts_from_the_session` in every test run, over 10,000 observations of other sessions; the read finds the
    session's own refusals among them."""
    session, candidates = _load(keys, observations=10_000, own=200, among=100)
    with migrated_db.admin() as admin:  # only the owner of a table or a superuser may analyze it
        admin.execute("ANALYZE hub.access_observation")
    _starts_from_the_session(keys, session, candidates)
    with keys.hub.pool.connection() as connection:
        found = limits.rate_limited(connection, UUID(session), candidates, _now(keys))
    # one own refusal every ten seconds back, each of the next candidate: those within `limits.DEFER` count
    refused = range(1, int(limits.DEFER.total_seconds() / 10))
    turned = {i: _now(keys) - timedelta(seconds=10 * i) for i in refused}
    assert found == {candidates[i]: limits.Turned(at, at + limits.DEFER) for i, at in turned.items()}


@pytest.mark.timing
@pytest.mark.timeout(1200)
@AFTER_ONLY
def test_the_read_of_a_sessions_own_429_answers_within_the_maximum(keys: Keys, estate: tuple[str, list[str]]) -> None:
    session, candidates = estate
    _starts_from_the_session(keys, session, candidates)
    reads = []
    for _ in range(TRIES):
        with keys.hub.pool.connection() as connection:
            started = time.perf_counter()
            found = limits.rate_limited(connection, UUID(session), candidates, _now(keys))
            reads.append(time.perf_counter() - started)
        assert set(found) <= set(candidates)
    print(f"\nE-87 limits.rate_limited: slowest {max(reads) * 1000:.1f} ms of {TRIES}")
    assert max(reads) < BOUND, reads


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_outbox_with_a_429_answers_within_the_maximum(
    keys: Keys, estate: tuple[str, list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    """`POST /v1/device/outbox` (V2 of `docs/platform/hub-call-inventory.md`) with a `429` of the session on its
    current order, past the grace of the order; measured the same way on the base branch (`BEFORE`)."""
    session, _candidates = estate
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    keys.hub.clock.advance(limits.GRACE.total_seconds() + 1)
    pushes: list[float] = []
    hub: list[float] = []
    for _ in range(TRIES):
        body = {
            "session_id": session,
            "seq": _current(keys, session)[0],
            "status": "429",
            "at": format_time(_now(keys)),
        }
        caplog.clear()
        with contracts_after():
            started = time.perf_counter()
            answered = keys.status("access_observation", body, keys.device)
            pushes.append(time.perf_counter() - started)
        assert answered == ("ok", None)
        lines = [found for record in caplog.records if (found := HUB_LINE.search(record.getMessage())) is not None]
        hub.extend(float(found.group(1)) / 1000 for found in lines)
        keys.hub.clock.advance(1)
        # the decision a push leaves runs on the notification worker after the commit; it ends before the next push,
        # which it is no part of (before and after alike)
        signals.wait()
    side = ", base branch" if BEFORE else ""
    print(
        f"\nE-87 POST /v1/device/outbox (429{side}): hub slowest {max(hub, default=0) * 1000:.1f} ms, every request ms"
        f" {[round(item * 1000, 1) for item in hub]}; client slowest {max(pushes) * 1000:.1f} ms of {TRIES}, every call"
        f" ms {[round(item * 1000, 1) for item in pushes]}"
    )
    assert len(hub) == TRIES, hub
    assert max(hub) < BOUND, hub
    assert max(pushes) < BOUND, pushes
