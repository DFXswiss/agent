"""U-HUB-models: the placements a model-access decision counts are read without the history of ended sessions and give
the same answers as the read of every order ever placed (`agent_hub.models.access.placements`, `counted`, ADR-818
section 4, ADR-1191 section 4).

`OLD_PLACED`, `_old_count` and `_old_on_probation` are the read and the two counts of the decision before the change,
word for word: the reference. A scene of orders of every kind - live sessions that run on a subscription or wait for it,
ended ones placed before and after a reading, orders not carried out, the session's own order and an order whose
session the hub does not hold - is counted both ways for every reading time, also one equal to a placement's time and
none, and every probation the decision asks for."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, limits
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _session

OLD_PLACED = (
    "SELECT a.key, COALESCE(a.placed_at, a.decided_at), s.state NOT IN ('stopped', 'failed'), a.wait IS NULL,"
    " a.decided_at"
    " FROM hub.session_access a"
    " JOIN hub.session s ON s.id = a.session_id WHERE a.applied AND a.key = ANY(%s) AND a.session_id <> %s"
)
"""The read before the change (the reference): every order ever placed on the subscriptions, ended ones included."""


def _old_count(placed: Sequence[tuple[datetime, bool]], measured_at: datetime | None) -> int:
    if measured_at is None:
        return sum(1 for _at, live in placed if live)
    return sum(1 for at, _live in placed if at > measured_at)


def _old_on_probation(since: datetime | None, placed: Sequence[tuple[datetime, bool]]) -> datetime | None:
    if since is None:
        return None
    tried = [at for at, live in placed if live and at >= since]
    return max(tried) + limits.PROBATION_SPACING if tried else None


def _minutes(count: float) -> datetime:
    return T0 + timedelta(minutes=count)


WAIT = {"until": "2026-12-08T13:00:00.000Z", "dfx_choice": False}


def _order(
    keys: Keys,
    session: str,
    key: str,
    *,
    applied: bool,
    decided: datetime,
    placed: datetime | None,
    wait: dict[str, Any] | None = None,
) -> None:
    """The current order of `session` on the further subscription `key`."""
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at,"
        " placed_at) VALUES (%s, 1, 'subscription', 'shared', %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (session_id) DO UPDATE SET key = EXCLUDED.key, wait = EXCLUDED.wait,"
        " applied = EXCLUDED.applied, decided_at = EXCLUDED.decided_at, placed_at = EXCLUDED.placed_at",
        session,
        key,
        None if wait is None else json.dumps(wait),
        json.dumps({"trigger": "start", "reason": None}),
        applied,
        decided,
        placed,
    )


def _scene(keys: Keys) -> tuple[str, list[str]]:
    """The orders of the module docstring; the asking session and the keys (the third one without any order)."""
    first, second, third, other = (str(uuid7()) for _ in range(4))
    orders: list[tuple[str, str, bool, datetime, datetime | None, dict[str, Any] | None]] = [
        # state, key, applied, decided_at, placed_at, wait
        ("working", first, True, _minutes(1), _minutes(-10), None),  # live, placed long before the reading
        ("working", first, True, _minutes(2), None, WAIT),  # live, waits for it; no placed_at: decided_at counts
        ("idle", first, True, _minutes(5), _minutes(5), None),
        ("stopped", first, True, _minutes(3), _minutes(3), None),  # ended after the reading: counted with a reading
        ("failed", first, True, _minutes(-1440), _minutes(-1440), None),  # ended a day before
        ("stopped", first, True, _minutes(4), None, None),  # ended, no placed_at
        ("stopped", first, False, _minutes(6), _minutes(6), None),  # never carried out: never counted
        ("working", second, True, _minutes(1), _minutes(1), None),
        ("stopped", second, True, T0, T0, None),  # ended exactly at a reading's time: not after it
        ("stopped", second, True, _minutes(7), _minutes(7), None),
        ("failed", second, True, _minutes(8), _minutes(2), None),  # decided later, placed earlier: placed_at counts
        ("working", other, True, _minutes(1), _minutes(1), None),  # another subscription
    ]
    for state, key, applied, decided, placed, wait in orders:
        session = _session(keys)
        _order(keys, session, key, applied=applied, decided=decided, placed=placed, wait=wait)
        keys.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    asking = _session(keys)
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", asking)
    _order(keys, asking, first, applied=True, decided=_minutes(8), placed=_minutes(8))  # its own order: never counted
    # an order whose session the hub does not hold: the read joins the session, so it counts neither way
    _order(keys, str(uuid7()), first, applied=True, decided=_minutes(9), placed=_minutes(9))
    return asking, [first, second, third]


TIMES = [None, _minutes(-2880), _minutes(-1440), _minutes(-11), T0, _minutes(2), _minutes(3), _minutes(60)]
"""Reading times: none, before everything, equal to placements' times, between them and after all of them."""
SINCE = [None, _minutes(-1440), T0, _minutes(1), _minutes(5), _minutes(6)]
"""Times since when a record is on probation."""


def test_the_bounded_read_counts_every_placement_the_full_read_counts(keys: Keys) -> None:
    asking, wanted_keys = _scene(keys)
    wanted = [(key, at) for key in wanted_keys for at in TIMES]
    with keys.hub.pool.connection() as connection:
        placed: dict[str, list[tuple[datetime, bool]]] = {}
        running: dict[str, list[tuple[datetime, bool]]] = {}
        for key, at, live, runs, since in connection.execute(OLD_PLACED, (wanted_keys, asking)).fetchall():
            placed.setdefault(key, []).append((at, bool(live)))
            if runs:
                running.setdefault(key, []).append((since, bool(live)))
        before = {(key, at): _old_count(placed.get(key, ()), at) for key, at in wanted}
        tried_before = {
            (key, since): _old_on_probation(since, running.get(key, ())) for key in wanted_keys for since in SINCE
        }
        live, runs_now = access.placements(connection, asking, wanted_keys)
        after = access.counted(connection, asking, live, wanted)
        tried_after = {
            (key, since): access._on_probation(since, runs_now.get(key, ())) for key in wanted_keys for since in SINCE
        }
    first, second, third = wanted_keys
    # the scene counts what it should: ended sessions after the reading, strictly after it, never the own order,
    # an order not carried out or one without a session
    assert (before[(first, None)], before[(first, T0)], before[(first, _minutes(3))]) == (3, 4, 2)
    assert (before[(second, None)], before[(second, T0)], before[(second, _minutes(-11))]) == (1, 3, 4)
    assert before[(first, _minutes(-2880))] == 6
    assert all(before[(third, at)] == 0 for at in TIMES)
    assert tried_before[(first, T0)] == _minutes(5) + limits.PROBATION_SPACING
    assert after == before
    assert tried_after == tried_before


def test_without_a_reading_no_ended_session_is_read(keys: Keys) -> None:
    """Every candidate without a reading counts the live sessions alone: the decision then runs no count of the ended
    ones (`counted` makes no statement)."""
    asking, wanted_keys = _scene(keys)
    with keys.hub.pool.connection() as connection:
        live, _running = access.placements(connection, asking, wanted_keys)
        statements: list[str] = []

        class Watching:
            def execute(self, query: str, params: Any = None) -> Any:
                statements.append(query)
                return connection.execute(query, params)

        found = access.counted(Watching(), asking, live, [(key, None) for key in wanted_keys])  # type: ignore[arg-type]
    assert found == {(wanted_keys[0], None): 3, (wanted_keys[1], None): 1, (wanted_keys[2], None): 0}
    assert statements == []
