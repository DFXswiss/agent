"""U-HUB-models: the placements a model-access decision counts are counted by the database, without the history of
ended sessions, and give the same answers as the read of every order ever placed and its counting in Python
(`agent_hub.models.access.placements`, `counted`, `_on_probation`, ADR-818 section 4, ADR-1191 section 4).

`OLD_PLACED`, `_old_count` and `_old_on_probation` are the read and the two counts of the decision before the change:
the reference. With a reading it counts by the rule of the amendment of 2026-12-31: from
`access.PLACED_BEFORE_READING` before it on, and only orders that do not wait. A fixed scene of orders of every kind - live sessions that run on a subscription or wait
for it, ended ones placed before, at and after a reading, orders not carried out, the session's own order and an order
whose session the hub does not hold - and seeded random scenes on a coarse grid of times (so reading times, probation
starts and placements fall together often) are counted both ways for every reading time, none included, and every
probation start; the test fails on the first pair whose answers diverge."""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.models import access, limits
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _session
from tests.platform.hub.models.test_program_limits_timing import clone

OLD_PLACED = (
    "SELECT a.key, COALESCE(a.placed_at, a.decided_at), s.state NOT IN ('stopped', 'failed'), a.wait IS NULL,"
    " a.decided_at"
    " FROM hub.session_access a"
    " JOIN hub.session s ON s.id = a.session_id WHERE a.applied AND a.key = ANY(%s) AND a.session_id <> %s"
)
"""The read before the change (the reference): every order ever placed on the subscriptions, ended ones included."""


def _old_count(placed: Sequence[tuple[datetime, bool, bool]], measured_at: datetime | None) -> int:
    if measured_at is None:
        return sum(1 for _at, live, _runs in placed if live)
    since = measured_at - access.PLACED_BEFORE_READING
    return sum(1 for at, _live, runs in placed if runs and at > since)


def _old_on_probation(since: datetime | None, placed: Sequence[tuple[datetime, bool]]) -> datetime | None:
    if since is None:
        return None
    tried = [at for at, live in placed if live and at >= since]
    return max(tried) + limits.PROBATION_SPACING if tried else None


def old_answers(
    connection: Any, session: str, keys: list[str], times: Sequence[datetime | None], sinces: Sequence[datetime | None]
) -> tuple[dict[tuple[str, datetime | None], int], dict[tuple[str, datetime | None], datetime | None]]:
    """The counts and probations of the decision before the change (the reference), for every key and reading time
    and every key and probation start; shared with the timing test."""
    placed: dict[str, list[tuple[datetime, bool, bool]]] = {}
    running: dict[str, list[tuple[datetime, bool]]] = {}
    for key, at, live, runs, since in connection.execute(OLD_PLACED, (keys, session)).fetchall():
        placed.setdefault(key, []).append((at, bool(live), bool(runs)))
        if runs:
            running.setdefault(key, []).append((since, bool(live)))
    counts = {(key, at): _old_count(placed.get(key, ()), at) for key in keys for at in times}
    tried = {(key, since): _old_on_probation(since, running.get(key, ())) for key in keys for since in sinces}
    return counts, tried


def new_answers(
    connection: Any, session: str, keys: list[str], times: Sequence[datetime | None], sinces: Sequence[datetime | None]
) -> tuple[dict[tuple[str, datetime | None], int], dict[tuple[str, datetime | None], datetime | None]]:
    """The same answers by the change's statements: `placements` once per probation start (every key on probation
    since it), `counted` for every key and reading time."""
    tried: dict[tuple[str, datetime | None], datetime | None] = {}
    live = access.placements(connection, session, keys, {})
    for since in sinces:
        live = access.placements(connection, session, keys, dict.fromkeys(keys, since))
        tried.update({(key, since): access._on_probation(live[key]) for key in keys})
    counts = access.counted(connection, session, live, [(key, at) for key in keys for at in times])
    return counts, tried


def _minutes(count: float) -> datetime:
    return T0 + timedelta(minutes=count)


WAIT = {"until": "2026-12-08T13:00:00.000Z", "dfx_choice": False}
_ORDER = (
    "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)"
    " VALUES (%s, 1, 'subscription', 'shared', %s, %s, '{\"trigger\": \"start\", \"reason\": null}', %s, %s, %s)"
    " ON CONFLICT (session_id) DO UPDATE SET key = EXCLUDED.key, wait = EXCLUDED.wait,"
    " applied = EXCLUDED.applied, decided_at = EXCLUDED.decided_at, placed_at = EXCLUDED.placed_at"
)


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
    keys.execute(_ORDER, session, key, None if wait is None else json.dumps(wait), applied, decided, placed)


def _scene(keys: Keys) -> tuple[str, list[str]]:
    """The fixed orders of the module docstring; the asking session and the keys (the third one without any order)."""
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


COUNTED = [_minutes(-2880), _minutes(-1440), _minutes(-11), T0, _minutes(2), _minutes(3), _minutes(60)]
TIMES = [None, *(at + access.PLACED_BEFORE_READING for at in COUNTED)]
"""Reading times: none, and those whose placements count from the times `COUNTED` on - before everything, equal to
placements' times, between them and after all of them."""
SINCE = [None, _minutes(-1440), T0, _minutes(1), _minutes(5), _minutes(6)]
"""Times since when a record is on probation."""


def test_the_database_counts_every_placement_the_full_read_counts(keys: Keys) -> None:
    asking, wanted_keys = _scene(keys)
    with keys.hub.pool.connection() as connection:
        before, tried_before = old_answers(connection, asking, wanted_keys, TIMES, SINCE)
        after, tried_after = new_answers(connection, asking, wanted_keys, TIMES, SINCE)
    first, second, third = wanted_keys
    # the scene counts what it should: ended sessions after the reading, strictly after it, never the own order,
    # an order not carried out, one that waits or one without a session
    since = {at: at + access.PLACED_BEFORE_READING for at in COUNTED}
    assert (before[(first, None)], before[(first, since[T0])], before[(first, since[_minutes(3)])]) == (3, 3, 2)
    assert (before[(second, None)], before[(second, since[T0])], before[(second, since[_minutes(-11)])]) == (1, 3, 4)
    assert before[(first, since[_minutes(-2880)])] == 5
    assert all(before[(third, at)] == 0 for at in TIMES)
    assert tried_before[(first, T0)] == _minutes(5) + limits.PROBATION_SPACING
    assert after == before
    assert tried_after == tried_before


GRID = [_minutes(30 * step) for step in range(-8, 9)]
"""The coarse grid of times of the random scenes: placements, readings and probation starts fall together often."""
STATES = ["working", "idle", "requested", "stopped", "failed", "stopped"]
ROUNDS = 4
ORDERS = 120


def _random_scene(keys: Keys, template: str, seed: int) -> tuple[str, list[str]]:
    """`ORDERS` orders of random kind on four subscriptions, the asking session's own order among them, and orders whose
    session the hub does not hold; the asking session and the three subscriptions it asks for (the fourth one's orders
    must count for none of them)."""
    rng = random.Random(seed)
    subscriptions = [str(uuid7()) for _ in range(4)]
    prefix = f"placed-{seed}-{uuid7()}"
    states = [rng.choice(STATES) for _ in range(ORDERS)]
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
            },
            prefix=prefix,
            states=states,
        )
        made = connection.execute(
            "SELECT md5(%s || i)::uuid FROM generate_series(1, %s) i ORDER BY i", (prefix, ORDERS)
        ).fetchall()
        ids = [str(row[0]) for row in made]
        orders = []
        for session in [*ids, *(str(uuid7()) for _ in range(5))]:
            decided = rng.choice(GRID)
            placed = None if rng.random() < 0.3 else rng.choice([at for at in GRID if at <= decided])
            wait = json.dumps(WAIT) if rng.random() < 0.3 else None
            orders.append((session, rng.choice(subscriptions), wait, rng.random() < 0.85, decided, placed))
        with connection.cursor() as cursor:
            cursor.executemany(_ORDER, orders)
    asking = ids[rng.randrange(len(ids))]
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", asking)
    return asking, subscriptions[:3]


def test_the_database_counts_the_same_on_random_scenes(keys: Keys) -> None:
    template = _session(keys)
    times: list[datetime | None] = [None, *GRID]
    sinces: list[datetime | None] = [None, *GRID]
    for seed in range(ROUNDS):
        asking, subscriptions = _random_scene(keys, template, seed)
        with keys.hub.pool.connection() as connection:
            before, tried_before = old_answers(connection, asking, subscriptions, times, sinces)
            after, tried_after = new_answers(connection, asking, subscriptions, times, sinces)
        diverged = [pair for pair in before if before[pair] != after[pair]]
        assert diverged == [], (seed, [(pair, before[pair], after[pair]) for pair in diverged[:5]])
        moved = [pair for pair in tried_before if tried_before[pair] != tried_after[pair]]
        assert moved == [], (seed, [(pair, tried_before[pair], tried_after[pair]) for pair in moved[:5]])
        # the random scene is no empty one: placements were counted and probations found
        assert sum(before.values()) > 0
        assert any(value is not None for value in tried_before.values())


def test_without_a_reading_no_ended_session_is_read(keys: Keys) -> None:
    """Every candidate without a reading counts the live sessions alone: the decision then runs no count of the ended
    ones (`counted` makes no statement)."""
    asking, wanted_keys = _scene(keys)
    with keys.hub.pool.connection() as connection:
        live = access.placements(connection, asking, wanted_keys, {})
        statements: list[str] = []

        class Watching:
            def execute(self, query: str, params: Any = None) -> Any:
                statements.append(query)
                return connection.execute(query, params)

        found = access.counted(Watching(), asking, live, [(key, None) for key in wanted_keys])  # type: ignore[arg-type]
    assert found == {(wanted_keys[0], None): 3, (wanted_keys[1], None): 1, (wanted_keys[2], None): 0}
    assert statements == []
    # one row per subscription, never one per session
    assert sorted(live) == sorted(wanted_keys)
    assert live[wanted_keys[2]] == access.Live(0, None)
