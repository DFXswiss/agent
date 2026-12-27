"""U-HUB-scheduler (timing, ADR-1191 sections 2 and 6): the two readings of the job `scheduler.delivery` - the prompts
that wait too long (`delivery.measure`) and those delivered late since the last measurement (`delivery.delivered`) -
answer within 100 ms each at a volume like production's, all their statements together, each single call. So does the
statement that stores the steps with `ready_since` (`sessions.transitions`), for one session and for `CROWD` at once.

The estate is that of the scheduler's timing test (100,000 tasks, 520,000 main sessions on 300 devices); `CROWD` resting
sessions of it stand on one connected device, more than the largest device held on 2026-12-26 (128), every second one
suspended for model quota, each with `STEPS` transitions and `CREDITS` bookings of its organization, so the statement
reads the newest of many. Every step to `working` names since when its session could have taken a prompt, as the hub
stores it. For `delivered` every one of them took a turn up just before, after a long rest, and `LONG` of them have the
longest history of production (933 steps on 2026-12-25)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.scheduler import delivery, load
from agent_hub.sessions import transitions
from tests.platform.hub.billing.support import price_list
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import BOUND, SEEDED, _estate, _slowest
from tests.platform.hub.tasks.support import Desk

CROWD = 200
STEPS = 40
LONG = 5
LONG_STEPS = 933
CREDITS = 1000
"""The credit entries of every organization of the crowd, every second one with credit left before it."""


def _credited(owner: psycopg.Connection[Any], sessions: list[UUID], now: datetime) -> None:
    """Billing is active, and every organization of `sessions` has credit and `CREDITS` bookings a minute ago."""
    owner.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        (now - timedelta(days=1), Jsonb(price_list()), now - timedelta(days=1)),
    )
    owner.execute(
        "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd, updated_at)"
        " SELECT DISTINCT org_id, 1, 1, %s::timestamptz FROM hub.session WHERE id = ANY(%s)"
        " ON CONFLICT (org_id) DO UPDATE SET balance_micro_usd = 1, booked_micro_usd = 1",
        (now, sessions),
    )
    owner.execute(
        "INSERT INTO hub.credit_entry (org_id, n, at, kind, amount_micro_usd, balance_micro_usd, reason, actor)"
        " SELECT o.org_id, 1000000 + n, %s, 'manual', 1, 1 + 10 * (n %% 2), NULL, 'operator'"
        " FROM (SELECT DISTINCT org_id FROM hub.session WHERE id = ANY(%s)) o, generate_series(1, %s::int) n",
        (now - timedelta(minutes=1), sessions, CREDITS),
    )


def _stored(desk: Desk, owner: psycopg.Connection[Any], crowd: list[UUID]) -> dict[str, list[float]]:
    """The durations of storing the next step of the paused sessions of the crowd (`resuming`) and of its idle ones
    (`working`), each call rolled back: of one paused session with the longest history, and of all at once."""
    now = desk.hub.clock()
    owner.execute("UPDATE hub.session SET state = 'idle', state_reason = NULL WHERE id = ANY(%s)", (crowd[1::2],))
    statement = transitions._STORE_ALL.format(ready=delivery.ready_since_sql())
    figures = {}
    with desk.hub.pool.connection() as connection:
        for name, count in (("one step after 933", 1), (f"{CROWD} steps at once", CROWD)):
            states = ["resuming" if place % 2 == 0 else "working" for place in range(count)]
            values = (crowd[:count], states, [None] * count, [now] * count, [now] * count, [None] * count)

            def store(values: tuple[Any, ...] = values, count: int = count) -> None:
                with connection.transaction(force_rollback=True):
                    ready = connection.execute(statement + " RETURNING ready_since", values).fetchall()
                assert len(ready) == count
                assert all(row[0] is not None for row in ready)

            figures[f"transitions: {name}"] = _slowest(store)
    return figures


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_late_prompts_are_measured_within_100_ms_at_production_volume(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any]
) -> None:
    desk = Desk(org_device_scene(world))
    task, session = _estate(desk, owner)
    device, now = UUID(desk.scene.device.id), desk.hub.clock()
    # as in production: the hub matches steps to prompts by time since long before
    owner.execute("UPDATE hub.prompt_steps_by_time SET since = %s", (now - timedelta(days=1),))
    crowd = [
        row[0]
        for row in owner.execute(
            "SELECT id FROM hub.session WHERE state = 'idle' AND depth = 0 AND device_id <> %s ORDER BY id LIMIT %s",
            (device, CROWD),
        ).fetchall()
    ]
    assert len(crowd) == CROWD
    owner.execute("UPDATE hub.session SET device_id = %s WHERE id = ANY(%s)", (device, crowd))
    owner.execute(
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted' WHERE id = ANY(%s)",
        (crowd[::2],),
    )
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, ready_since)"
        " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, %(old)s + n * interval '1 minute',"
        " %(old)s + n * interval '1 minute', CASE WHEN n %% 2 = 1 THEN %(old)s END"
        " FROM unnest(%(ids)s::uuid[]) s(id), generate_series(1, %(steps)s) n",
        {"old": now - timedelta(hours=3), "ids": crowd, "steps": STEPS},
    )
    desk.hub.clock.advance(1)
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    # suspended for a model quota that is back: the credit of its organization is asked as well
    owner.execute(
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted' WHERE id = %s", (session,)
    )
    desk.hub.clock.advance(60)
    desk.online(desk.scene.device)
    now = desk.hub.clock()
    _credited(owner, [*crowd, UUID(session)], now)
    quiet(migrated_db, *SEEDED, "hub.session_transition", "hub.credit_entry")
    with desk.hub.pool.connection() as connection:
        after = load.online_after(now, 30)
        assert delivery.measure(connection, now, after) == {str(device): delivery.Waits(1, 60.0)}
        figures = {"delivery.measure": _slowest(lambda: delivery.measure(connection, now, after))}
    # the steps between: every session's last one before the turn, all of them for the long histories
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, ready_since)"
        " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'working' ELSE 'idle' END, %(old)s, %(old)s,"
        " CASE WHEN n %% 2 = 0 THEN %(old)s::timestamptz END"
        " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY s(id, place), generate_series(%(first)s::int, %(last)s::int) n"
        " WHERE n = %(last)s OR s.place <= %(long)s",
        {"old": now - timedelta(hours=2), "ids": crowd, "first": STEPS + 1, "last": LONG_STEPS, "long": LONG},
    )
    # a new process reads one interval and the overlap back
    since, taken_at = delivery.State().since(now), now - timedelta(seconds=delivery.INTERVAL_SECONDS)
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, ready_since)"
        " SELECT s.id, %(seq)s, 'working', %(at)s, %(at)s, %(old)s FROM unnest(%(ids)s::uuid[]) s(id)",
        {"seq": LONG_STEPS + 1, "at": taken_at, "ids": crowd, "old": now - timedelta(hours=2)},
    )
    owner.execute("UPDATE hub.session SET active_at = %s WHERE id = ANY(%s)", (taken_at, crowd))
    owner.execute(
        "UPDATE hub.session SET state = 'idle', state_reason = NULL WHERE id = %s AND state = 'suspended'", (session,)
    )
    desk.transition(session, "working", device=desk.scene.device)
    quiet(migrated_db, *SEEDED, "hub.session_transition")
    with desk.hub.pool.connection() as connection:
        # the resting ones took no prompt of the queue (their turn was typed), the one of the scene did
        assert delivery.delivered(connection, after, since) == {str(device): delivery.Waits(1, 60.0)}
        figures["delivery.delivered"] = _slowest(lambda: delivery.delivered(connection, after, since))
    figures |= _stored(desk, owner, crowd)
    for name, found in figures.items():
        print(f"{name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}")
    assert all(value < BOUND for found in figures.values() for value in found), figures
