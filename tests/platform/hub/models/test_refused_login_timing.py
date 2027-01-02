"""U-HUB-models (timing, ADR-1191, ADR-4686): the passes over the tasks that wait for a login, with a full page of
them on one login a reading shows to work, and `TRANSITIONS` transitions in each of their sessions: a refused try
every 22 minutes with a suspension in each wait, so every chain is read to its longest bound. The owner removed, moved
and unmarked `CHANGED` records each since the stops, none of them the refused one, and other owners removed or moved
`OTHERS`: what `refused_login._MARKED_AT` reads to find the record that was marked. A second test measures that
statement alone. The login was written before the stops, so the newest reading decides: `limits.doubted` goes through
`BLOCKS` blocks since then that a write ended and as many that a reading did, none of them confirmed. A third test
measures what goes along with a record that changes its key (`limits._FOLLOW`), in both directions, beside `FOLLOWED`
blocks.

The slowest statement of the passes is the row `WORK models.refused_logins` of the list of the response times; the test
judges no time (ADR-3753)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.http import maximum, timing
from agent_hub.models import limits, refused_login
from agent_hub.scheduler import settings
from agent_hub.sessions import model_wake
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _limit
from tests.platform.hub.models.test_limits import _placed
from tests.platform.hub.models.test_refused_login import _confirming, _on_own, _readable, _record_id, _restarted
from tests.platform.hub.quiet import quiet

TRANSITIONS = 10_000
PASSES = 5
TRIES = """
INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)
SELECT s.id, o.seq + 5 * n + k.place, k.state, k.reason, x.at, x.at
FROM unnest(%(sessions)s::uuid[]) s(id)
CROSS JOIN LATERAL (SELECT COALESCE(max(seq), 0) AS seq FROM hub.session_transition t WHERE t.session_id = s.id) o
CROSS JOIN generate_series(0, %(tries)s - 1) n
CROSS JOIN (VALUES (1, 0, 'working', 'platform_prompt'), (2, 1, 'idle', %(reason)s), (3, 2, 'suspended', NULL),
  (4, 1200, 'resuming', NULL), (5, 1201, 'idle', NULL)) k(place, seconds, state, reason)
CROSS JOIN LATERAL (SELECT %(since)s + make_interval(mins => 22 * n, secs => k.seconds) AS at) x
"""
CHANGED, OTHERS = 200, 100_000
CALLS = 50
BLOCKS = 1_000
ENDED = """
INSERT INTO hub.access_limit (id, access_key, kind, identity, at, ended_at, ended_by, org_id, session_id, device_id,
  created_at)
SELECT gen_random_uuid(), %(key)s, 'blocked', %(record)s, t.at, t.at + interval '5 seconds', c.cause, s.org_id, s.id,
  s.device_id, t.at
FROM generate_series(1, %(blocks)s) i CROSS JOIN (VALUES (NULL, 0), ('reading', 300)) c(cause, later)
JOIN hub.session s ON s.id = (%(sessions)s::uuid[])[1 + i %% cardinality(%(sessions)s::uuid[])]
CROSS JOIN LATERAL (SELECT %(now)s - make_interval(hours => 1, mins => 10 * i, secs => c.later) AS at) t
"""
"""Blocks of the record the sessions ran on that ended before the stops, after the login was written and the sessions
placed."""
FOLLOWED = 5_000
"""Blocks a write ended, and as many a reading did, in each part of the history a moved record has (`moving`)."""
AGE = timedelta(days=60)
"""How long before the move the login was written: longer than `FOLLOWED` blocks, one every ten minutes, reach back."""
_ROWS = "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id, changed_at)"
CHANGES = (
    # removed further records
    _ROWS + " SELECT 'credential', 'delete', jsonb_build_object('id', md5('r' || n)::uuid), jsonb_build_object('kind',"
    " %(kind)s::text, 'is_primary', false), 'user', %(owner)s::uuid, %(at)s FROM generate_series(1, %(changed)s) n",
    # moved further records, which their new owners removed
    _ROWS + " SELECT 'credential', k.op, jsonb_build_object('id', md5('m' || n)::uuid), CASE k.op WHEN 'update' THEN"
    " jsonb_build_object('owner_id', %(owner)s::text) ELSE jsonb_build_object('kind', %(kind)s::text, 'is_primary',"
    " false) END, 'user', CASE k.op WHEN 'update' THEN %(owner)s::uuid ELSE md5('o' || n)::uuid END,"
    " %(at)s + k.later FROM generate_series(1, %(changed)s) n"
    " CROSS JOIN (VALUES ('update', interval '0'), ('delete', interval '1 second')) k(op, later)",
    # records of another kind that lost their mark and were removed
    _ROWS + " SELECT 'credential', k.op, jsonb_build_object('id', md5('u' || n)::uuid), CASE k.op WHEN 'update' THEN"
    " jsonb_build_object('is_primary', true) ELSE jsonb_build_object('kind', 'github', 'is_primary', false) END,"
    " 'user', %(owner)s::uuid, %(at)s + k.later FROM generate_series(1, %(changed)s) n"
    " CROSS JOIN (VALUES ('update', interval '0'), ('delete', interval '1 second')) k(op, later)",
    # records other owners removed or moved
    _ROWS + " SELECT 'credential', CASE n %% 2 WHEN 0 THEN 'delete' ELSE 'update' END, jsonb_build_object('id',"
    " md5('x' || n)::uuid), CASE n %% 2 WHEN 0 THEN jsonb_build_object('kind', %(kind)s::text, 'is_primary', true)"
    " ELSE jsonb_build_object('owner_id', md5('y' || n)::uuid) END, 'user', md5('y' || n)::uuid, %(at)s"
    " FROM generate_series(1, %(others)s) n",
)


def _changed(keys: Keys, owner: psycopg.Connection[Any]) -> None:
    """The changes of records since the stops (module docstring)."""
    values = {"kind": keys.kind, "owner": keys.bill.scene.writer.id, "at": keys.hub.clock()}
    for statement in CHANGES:
        owner.execute(statement, {**values, "changed": CHANGED, "others": OTHERS})


@pytest.fixture
def waiting(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> Iterator[list[str]]:
    """A page of tasks that stand still for the same login, which a reading after the stops shows to work."""
    writer = keys.bill.scene.writer.id
    settings.bind(keys.hub.config)
    _restarted()
    with statement_budget.fixture_setup("refused_logins"):
        sessions = _on_own(keys, keys.kind, model_wake.LOGIN_PAGE_LIMIT)
        tries = TRANSITIONS // 5
        values = {"sessions": sessions, "tries": tries, "reason": refused_login.REASON, "since": keys.hub.clock()}
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(TRIES, values)
        keys.hub.clock.advance(tries * 22 * 60)
        for session in sessions:
            keys.bill.meter.desk.transition(session, "working", "platform_prompt")
            keys.bill.meter.desk.transition(session, "idle", refused_login.REASON)
        keys.hub.clock.advance(400)
        _changed(keys, owner)
        record = _record_id(keys, writer)
        seeded = {
            "key": keys.own_key(writer),
            "record": record,
            "blocks": BLOCKS,
            "sessions": sessions,
            "now": keys.hub.clock(),
        }
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(ENDED, seeded)
        assert _readable(keys, record) == 0
        tables = ("session_transition", "session", "task", "access_limit", "access_decision", "row_history")
        quiet(migrated_db, *(f"hub.{table}" for table in tables))
    yield sessions
    settings.unbind()
    _restarted()
    model_wake.LOGINS.clear()


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_passes_over_the_tasks_that_wait_for_a_login_are_measured(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, waiting: list[str]
) -> None:
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    context, steps, passes = keys.hub.app.state.hub, [], []
    for _ in range(PASSES):
        with timing.attributed(model_wake.LOGIN_JOB):
            begun = time.perf_counter()
            steps.append(model_wake.logins(context))
            passes.append(time.perf_counter() - begun)
    # the page is full, so the pass after it finds the end of the circle; every stop is decided once
    assert steps == [{"exhausted": len(waiting)}, *[{}] * (PASSES - 1)]
    statements = [kept for kept in figures.snapshot().statements if kept.owner.endswith(model_wake.LOGIN_JOB)]
    assert timing.shape_of(limits._DOUBTED).digest in {kept.shape.digest for kept in statements}
    slowest = max(statements, key=lambda kept: kept.largest)
    print(f"\n{model_wake.LOGIN_JOB}: ms per pass {[round(value * 1000, 1) for value in passes]}")
    measured("models.refused_logins", slowest.largest, slowest.shape.text[:120])


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_marked_record_at_a_time_is_read_within_the_maximum(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Every removed, moved and unmarked record is judged, because none of them was the marked one."""
    at = keys.hub.clock() - timedelta(minutes=1)
    with statement_budget.fixture_setup("marked_at"):
        _changed(keys, owner)
        quiet(migrated_db, "hub.row_history")
    names = {"owner": UUID(keys.bill.scene.writer.id), "kind": keys.kind, "at": at}
    spent: list[float] = []
    for _ in range(CALLS):
        begun = time.perf_counter()
        with transaction(keys.hub.pool) as connection:
            rows = connection.execute(refused_login._MARKED_AT, names).fetchall()
        spent.append(time.perf_counter() - begun)
        assert rows == []
    print(f"\nrefused_login._MARKED_AT: max {max(spent) * 1000:.1f} ms over {CALLS} calls")
    assert max(spent) < maximum.DEFAULT_SECONDS


@pytest.fixture(params=["given", "taken back"])
def moving(request: pytest.FixtureRequest, keys: Keys, migrated_db: HubDatabase) -> Iterator[tuple[bool, str, str]]:
    """A refused record about to change its key: whether it is given away (from the key of its owner to its ID) or taken
    back (the other way), the record and the key of the owner. Its former key holds blocks since the login and from
    before it, and the key of the owner those of another record as well. The newest block of the record is confirmed: it
    followed the end of the one before it, in a session placed since that end."""
    given, writer = request.param == "given", keys.bill.scene.writer.id
    settings.bind(keys.hub.config)
    with statement_budget.fixture_setup("moving"):
        sessions = _on_own(keys, keys.kind, 1)
        record, own = _record_id(keys, writer), keys.own_key(writer)
        keys.hub.clock.advance(AGE.total_seconds())
        late, _order = _placed(keys)
        keys.hub.clock.advance(60)
        now, former, named = keys.hub.clock(), own if given else record, record if given else "1"
        histories = ((former, named, now), (former, named, now - AGE), (own, str(uuid7()), now))
        with keys.hub.pool.connection() as connection, connection.transaction():
            for key, identity, until in histories:
                seeded = {"key": key, "record": identity, "blocks": FOLLOWED, "sessions": sessions, "now": until}
                connection.execute(ENDED, seeded)
        _confirming(keys, former, late, named)
        _limit(keys, former, "blocked", late, at=now, identity=named)
        quiet(migrated_db, "hub.access_limit", "hub.access_decision")
    yield given, record, own
    settings.unbind()


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_what_follows_a_moved_record_is_kept_within_the_maximum(keys: Keys, moving: tuple[bool, str, str]) -> None:
    """Every call finds the state before the move (it is rolled back) and keeps the confirmed block and the end it
    followed under the new key, and nothing else of the history."""
    given, record, own = moving
    now = keys.hub.clock()
    to, named = (record, None) if given else (own, record)
    kept = (
        "SELECT ended_by FROM hub.access_limit WHERE access_key = %s AND identity IS NOT DISTINCT FROM %s::text"
        " ORDER BY at"
    )
    spent: list[float] = []
    for _ in range(CALLS):
        with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            begun = time.perf_counter()
            if given:
                limits.carry(connection, own, UUID(record), now)
            else:
                limits.carry_back(connection, UUID(record), own, now)
            spent.append(time.perf_counter() - begun)
            assert connection.execute(kept, (to, named)).fetchall() == [("reading",), ("version",)]
    print(f"\nlimits.{'carry' if given else 'carry_back'}: max {max(spent) * 1000:.1f} ms over {CALLS} calls")
    assert max(spent) < maximum.DEFAULT_SECONDS
