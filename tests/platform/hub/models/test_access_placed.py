"""U-HUB-models (KONZEPT E-73, ADR-818 section 4, ADR-1191 section 4): which sessions count for a subscription
(`agent_hub.models.assigned`). What the choice makes of the count is defined in
[E-73](docs/platform/KONZEPT.md#e-73) alone.

Every kind of session is asked for by itself, then random scenes are compared with a count in Python (`_expected`).
The start of a probation (`assigned.Used.tried`) is compared with the read of every order ever placed and its counting
in Python that the decision made before 2026-12-24 (`OLD_PLACED`, `_old_on_probation`, word for word)."""

from __future__ import annotations

import json
import random
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, assigned, limits, refusals
from agent_hub.models.access import SHARED
from agent_hub.sessions.derive import RETRY_STARTS_S
from tests.platform.hub.models import programs
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _further, _session
from tests.platform.hub.models.test_program_limits_timing import clone

OLD_PLACED = (
    "SELECT a.key, COALESCE(a.placed_at, a.decided_at), s.state NOT IN ('stopped', 'failed'), a.wait IS NULL,"
    " a.decided_at"
    " FROM hub.session_access a"
    " JOIN hub.session s ON s.id = a.session_id WHERE a.applied AND a.key = ANY(%s) AND a.session_id <> %s"
)
"""The read before 2026-12-24 (the reference of the probations): every order ever placed, ended ones included."""


def _old_on_probation(since: datetime | None, placed: Sequence[tuple[datetime, bool]]) -> datetime | None:
    if since is None:
        return None
    tried = [at for at, live in placed if live and at >= since]
    return max(tried) + limits.PROBATION_SPACING if tried else None


def _minutes(count: float) -> datetime:
    return T0 + timedelta(minutes=count)


NOBODY = "00000000-0000-0000-0000-000000000000"
"""The session of a question nobody's decision asks."""
WAIT = {"until": "2026-12-08T13:00:00.000Z", "dfx_choice": False}
_ORDER = (
    "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)"
    ' VALUES (%s, %s, %s, %s, %s, %s, \'{"trigger": "start", "reason": null}\', %s, %s, %s)'
    " ON CONFLICT (session_id) DO UPDATE SET seq = EXCLUDED.seq, kind = EXCLUDED.kind, source = EXCLUDED.source,"
    " key = EXCLUDED.key, wait = EXCLUDED.wait, applied = EXCLUDED.applied, decided_at = EXCLUDED.decided_at,"
    " placed_at = EXCLUDED.placed_at"
)


def _order(
    keys: Keys,
    session: str,
    key: str | None,
    *,
    seq: int = 1,
    applied: bool = True,
    decided: datetime = T0,
    wait: dict[str, Any] | None = None,
    kind: str = "subscription",
) -> str:
    """The current order of `session`: on the record `key`, or on its owner's own access (None)."""
    source = "own" if key is None else SHARED
    waits = None if wait is None else json.dumps(wait)
    keys.execute(_ORDER, session, seq, kind, source, key, waits, applied, decided, decided)
    return session


def _state(keys: Keys, session: str, state: str, reason: str | None = None) -> None:
    keys.execute("UPDATE hub.session SET state = %s, state_reason = %s WHERE id = %s", state, reason, session)


def _used(
    keys: Keys,
    *asked: str,
    now: datetime = T0,
    session: str = NOBODY,
    probation: Mapping[str, datetime | None] | None = None,
) -> dict[str, assigned.Used]:
    with keys.hub.pool.connection() as connection:
        return assigned.sessions(connection, session, asked, probation or {}, now)


def _counts(keys: Keys, *asked: str, **options: Any) -> list[int]:
    found = _used(keys, *asked, **options)
    return [found[key].count for key in asked]


@pytest.mark.parametrize("state", ["working", *assigned.STARTING])
def test_a_session_that_works_or_starts_counts(keys: Keys, state: str) -> None:
    record, other = str(uuid7()), str(uuid7())
    session = _order(keys, _session(keys), record)
    _state(keys, session, state)
    assert _counts(keys, record, other) == [1, 0]
    # however long ago it was assigned
    assert _counts(keys, record, now=T0 + timedelta(days=3)) == [1]
    # never for its own decision
    assert _counts(keys, record, session=session) == [0]


@pytest.mark.parametrize("state", ["idle", "suspended", "stopping", "stopped", "failed"])
def test_a_session_that_does_not_work_counts_nowhere(keys: Keys, state: str) -> None:
    record = str(uuid7())
    session = _order(keys, _session(keys), record)
    _state(keys, session, state)
    assert _counts(keys, record) == [0]
    if state in ("idle", "suspended"):  # it counts from the moment it works again, under the same order
        _state(keys, session, "resuming")
        assert _counts(keys, record, now=T0 + timedelta(days=1)) == [1]
        _state(keys, session, "working")
        assert _counts(keys, record, now=T0 + timedelta(days=1)) == [1]


@pytest.mark.parametrize("state", ["working", "requested", "suspended"])
def test_an_order_that_waits_or_that_no_runner_carries_out_counts_nowhere(keys: Keys, state: str) -> None:
    record = str(uuid7())
    waits = _order(keys, _session(keys), record, seq=2, wait=WAIT)
    unapplied = _order(keys, _session(keys), record, seq=2, applied=False)
    for session in (waits, unapplied):
        _state(keys, session, state)
        keys.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", _minutes(5), session)
    assert _counts(keys, record) == [0]


# --- a session the hub gave a further order and whose turn goes on by itself ---

AGO = timedelta(seconds=20)
"""How long ago the further order of these cases was made."""


def _paused(keys: Keys, session: str, reason: str, ended: timedelta | None) -> None:
    """The session suspended 30 seconds before `T0` with `reason`; its last work ended `ended` before that, reported on
    its own (None: with the suspension)."""
    at = T0 - timedelta(seconds=30)
    walk = [("working", at - timedelta(hours=1))]
    if ended is not None:
        walk.append(("idle", at - ended))
    walk.append(("suspended", at))
    for state, when in walk:
        keys.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
            " SELECT %s, COALESCE(max(seq), 0) + 1, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
            session,
            state,
            when,
            when,
            session,
        )
    _state(keys, session, "suspended", reason)
    keys.execute("UPDATE hub.session SET active_at = %s WHERE id = %s", at, session)


def test_a_moved_session_whose_continuation_is_due_counts_until_the_bound(keys: Keys) -> None:
    """The runner's `session_wait` with the cause `model_retry` names a turn to continue: the session counts under its
    new order, idle or suspended, through the longest wait and hold of the schedule, and for `CONTINUES_WITHIN` at
    most."""
    record, left = str(uuid7()), str(uuid7())
    after, spread = refusals.WAITS[-1]
    held = T0 - AGO + timedelta(seconds=after + spread + after - 1)
    second = timedelta(seconds=1)
    for state in ("idle", "suspended"):
        session = _order(keys, _session(keys), record, seq=2, decided=T0 - AGO)
        _state(keys, session, state)
        assert _counts(keys, record, left) == [0, 0]  # merely decided again
        keys.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", held, session)
        for now in (T0, _minutes(20), held):
            assert _counts(keys, record, left, now=now) == [1, 0], now
        # a time that lies days ahead, as after a limit whose end is known, does not count for days
        keys.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", T0 + timedelta(days=3), session)
        bound = T0 - AGO + assigned.CONTINUES_WITHIN
        assert (_counts(keys, record, now=bound - second), _counts(keys, record, now=bound)) == ([1], [0])
        # its first order is no move
        _order(keys, session, record, seq=1, decided=T0 - AGO)
        assert _counts(keys, record) == [0]
        _order(keys, session, record, seq=2, decided=T0 - AGO)
        keys.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE id = %s", session)
        assert _counts(keys, record) == [0]


def test_a_moved_session_whose_runner_gave_the_turn_up_counts_nowhere(keys: Keys) -> None:
    """The null of a runner after a refused turn stays as a time that just passed (`outbox.HANDED`): it counts while the
    turn may start, and not until the bound of the order."""
    record = str(uuid7())
    meter, clock = keys.bill.meter, keys.hub.clock
    _task, session = meter.session("subscription")
    for state, reason in (("working", None), ("idle", "model_rate_limit")):
        body = {"session_id": session, "state": state, "reason": reason, "at": meter.time(-0.1)}
        assert keys.status("session_transition", body, keys.device) == ("ok", None)
    _order(keys, session, record, seq=2, decided=clock())
    for until, at in ((meter.time(1500), meter.time()), (None, meter.time(1))):
        wait = {"session_id": session, "wait_until": until, "dfx_choice": False, "cause": "model_retry", "at": at}
        assert keys.status("session_wait", wait, keys.device) == ("ok", None)
        assert _counts(keys, record, now=clock()) == [1]
    starts = timedelta(seconds=RETRY_STARTS_S)
    [(stored,)] = keys.rows("SELECT retry_wait_until FROM hub.session WHERE id = %s", session)
    assert stored is not None
    assert stored <= clock()
    assert _counts(keys, record, now=stored + starts) == [0]


@pytest.mark.parametrize("reason", assigned.PAUSES)
def test_a_session_paused_in_the_middle_of_a_turn_counts_once_it_has_a_new_order(keys: Keys, reason: str) -> None:
    record = str(uuid7())
    for ended, counts in ((None, 1), (timedelta(seconds=10), 1), (assigned.CUT + timedelta(seconds=1), 0)):
        session = _order(keys, _session(keys), record, seq=2, decided=T0 - AGO)
        _paused(keys, session, reason, ended)
        assert _counts(keys, record) == [counts], ended
        assert _counts(keys, record, now=T0 - AGO + assigned.PAUSED_WITHIN) == [0]
        _state(keys, session, "stopped")


@pytest.mark.parametrize("reason", [None, "idle_timeout", "requested_by_user"])
def test_a_session_suspended_for_another_reason_counts_nowhere(keys: Keys, reason: str | None) -> None:
    record = str(uuid7())
    session = _order(keys, _session(keys), record, seq=2, decided=T0 - AGO)
    _paused(keys, session, reason or "", None)
    if reason is None:
        _state(keys, session, "suspended")
    assert _counts(keys, record) == [0]


def test_a_paused_session_without_a_kept_transition_counts_nowhere(keys: Keys) -> None:
    record = str(uuid7())
    session = _order(keys, _session(keys), record, seq=2, decided=T0 - AGO)
    _state(keys, session, "suspended", assigned.PAUSES[0])
    assert _counts(keys, record) == [0]


# --- one record is one subscription ---


@programs.both
def test_the_orders_on_a_marked_record_count_under_both_of_its_names(keys: Keys, program: programs.Program) -> None:
    """An order on the owner's marked record names no record (`own`), one of another person's session names its ID: both
    count, whichever name the choice asks for, and each session once."""
    program.own(keys)
    writer = keys.bill.scene.writer.id
    [(record,)] = keys.rows(
        "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s", writer, program.kind
    )
    own = program.key(writer)
    _order(keys, program.session(keys), None)
    _order(keys, program.session(keys, keys.issuer), None)
    _order(keys, program.session(keys), record)
    assert _counts(keys, own, record) == [3, 3]
    assert (_counts(keys, own), _counts(keys, record)) == ([3], [3])
    # an own order of a session of the other program, or on an own key, is one on another access
    other = next(item for item in programs.PROGRAMS if item is not program)
    _order(keys, other.session(keys), None)
    _order(keys, program.session(keys), None, kind="api_key")
    # and an own order of somebody else is one on their record
    stranger = program.session(keys, owner_id=keys.bill.scene.reader.id)
    _order(keys, stranger, None)
    assert _counts(keys, own, record, program.key(keys.bill.scene.reader.id), other.key(writer)) == [3, 3, 1, 1]


def test_a_further_record_of_the_owner_is_a_subscription_of_its_own(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    programs.FIRST.own(keys)
    further = _further(keys, writer)
    _order(keys, _session(keys), None)
    _order(keys, _session(keys), further)
    assert _counts(keys, limits.own_key(writer), further) == [1, 1]


def test_the_count_spans_devices_and_organizations(keys: Keys) -> None:
    record = str(uuid7())
    for device in (keys.device, keys.issuer):
        _order(keys, _session(keys, device), record)
        _order(keys, _session(keys, device, org_id=str(uuid7()), wg_id=str(uuid7())), record)
    # a session between two devices: its attempt has none yet
    _order(keys, _session(keys, device_id=None, state="requested"), record)
    assert _counts(keys, record) == [5]


def test_an_own_order_without_a_device_counts(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    programs.FIRST.own(keys)
    _order(keys, _session(keys, device_id=None, state="requested"), None)
    assert _counts(keys, limits.own_key(writer)) == [1]


def test_nothing_asked_reads_nothing(keys: Keys) -> None:
    assert _used(keys) == {}
    record = str(uuid7())
    assert _used(keys, record, record) == {record: assigned.NOBODY}


# --- random scenes ---

GRID = [_minutes(10 * step) for step in range(-8, 1)]
"""The coarse grid of times of the random scenes: placements and probation starts fall together often."""
STATES = ["working", "idle", "suspended", "requested", "resuming", "stopped", "failed"]
ROUNDS = 4
ORDERS = 120


def _random_scene(keys: Keys, template: str, seed: int) -> tuple[str, list[str], list[tuple[Any, ...]]]:
    """`ORDERS` orders of random kind on four subscriptions, the asking session's own order among them, and orders whose
    session the hub does not hold; the asking session, the three subscriptions it asks for (the fourth one's orders
    must count for none of them) and the orders: `(session, state, continues, seq, key, waits, applied, decided)`."""
    rng = random.Random(seed)
    subscriptions = [str(uuid7()) for _ in range(4)]
    prefix = f"placed-{seed}-{uuid7()}"
    states = [rng.choice(STATES) for _ in range(ORDERS)]
    continues = [rng.random() < 0.5 for _ in range(ORDERS)]
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(
            connection,
            "session",
            template,
            ORDERS,
            {
                "id": "md5(%(prefix)s || i)::uuid",
                "task_id": "md5(%(prefix)s || 'task' || i)::uuid",
                "state": "(%(states)s::text[])[i]",
                "retry_wait_until": "CASE WHEN (%(continues)s::boolean[])[i] THEN %(now)s::timestamptz END",
            },
            prefix=prefix,
            states=states,
            continues=continues,
            now=T0,
        )
        made = connection.execute(
            "SELECT md5(%s || i)::uuid FROM generate_series(1, %s) i ORDER BY i", (prefix, ORDERS)
        ).fetchall()
        ids = [str(row[0]) for row in made]
        rows = [
            (session, state, goes_on, rng.choice((1, 2)), rng.choice(subscriptions), rng.random() < 0.3,
             rng.random() < 0.85, rng.choice(GRID))
            for session, state, goes_on in zip(ids, states, continues, strict=True)
        ]  # fmt: skip
        gone = [(str(uuid7()), 1, rng.choice(subscriptions), rng.choice(GRID)) for _ in range(5)]
        with connection.cursor() as cursor:
            cursor.executemany(
                _ORDER,
                [
                    (session, seq, "subscription", SHARED, key, json.dumps(WAIT) if waits else None, applied, at, at)
                    for session, _state, _goes_on, seq, key, waits, applied, at in rows
                ]
                + [(session, seq, "subscription", SHARED, key, None, True, at, at) for session, seq, key, at in gone],
            )
    return rng.choice(ids), subscriptions[:3], rows


def _expected(rows: Sequence[tuple[Any, ...]], asking: str, key: str) -> int:
    """The count of `key` at `T0` in Python."""
    found = 0
    for session, state, goes_on, seq, on, waits, applied, decided in rows:
        if session == asking or on != key or waits or not applied:
            continue
        moved = goes_on and seq > 1 and decided > T0 - assigned.CONTINUES_WITHIN
        found += state in ("working", *assigned.STARTING) or (state in ("idle", "suspended") and moved)
    return found


def test_the_database_counts_as_python_does_on_random_scenes(keys: Keys) -> None:
    template = _session(keys)
    for seed in range(ROUNDS):
        asking, subscriptions, rows = _random_scene(keys, template, seed)
        found = _counts(keys, *subscriptions, session=asking)
        assert found == [_expected(rows, asking, key) for key in subscriptions], seed
        assert all(count > 0 for count in found)  # the random scene is no empty one
        with keys.hub.pool.connection() as connection:
            running: dict[str, list[tuple[datetime, bool]]] = {}
            for key, _at, live, runs, decided in connection.execute(OLD_PLACED, (subscriptions, asking)).fetchall():
                if runs:
                    running.setdefault(key, []).append((decided, bool(live)))
        for since in (None, *GRID):
            used = _used(keys, *subscriptions, session=asking, probation=dict.fromkeys(subscriptions, since))
            tried = {key: access._on_probation(used[key]) for key in subscriptions}
            before = {key: _old_on_probation(since, running.get(key, ())) for key in subscriptions}
            assert tried == before, (seed, since)
            assert since != GRID[0] or any(at is not None for at in tried.values())
