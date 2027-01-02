"""U-HUB-scheduler (timing, ADR-1191 sections 2 and 6): the readings of the job `scheduler.delivery` - the prompts that
wait too long (`delivery.measure`), the reports that are missing (`watchdog.unheard`), how far the reports of the
devices run behind (`delivery.behind`) and the prompts delivered late since the last measurement
(`delivery.delivered`) - answer within the maximum each at a volume like
production's, all their statements together, each single call. So does the statement that stores the steps with
`ready_since` (`sessions.transitions`), for one session and for `CROWD` at once.

The estate is that of the scheduler's timing test (100,000 tasks, 520,000 main sessions on 300 devices); `CROWD`
resting sessions of it stand on one connected device, more than the largest device held on 2026-12-26 (128), every
second one suspended for model quota with platform access, each with `STEPS` transitions, so the statement reads the
newest of many. The heartbeat of every device names all of its open sessions and when each worked last; those
of the crowd it names further on than the hub reads, so a report of each is missing. Every step to `working` names
since when its session could have taken a prompt, as the hub stores it.
For `delivered` every one of them took a turn up just before, after a long rest, and `LONG` of them have the longest
history of production (933 steps on 2026-12-25).

`delivery.behind` reads every connected device in one statement and, for each of its open sessions, the newest step the
device reported. So every open session of the estate has `STEPS` reported steps, and one device reports late. Its figure
is the row `WORK delivery.behind` of the response times (`measured-work.csv`), which the list alone judges.

`watchdog.unheard` reads every connected device in one statement as well: its open sessions, and what its heartbeats
name of them - here every open session of the estate twice, by its state and by when it last worked, beside `ENDED`
sessions per device that worked within the last two hours and ended since. Its figure is the row
`WORK delivery.unheard`.

Two calls that store such steps are measured as a whole at the hub (ADR-1191 section 2, `HubTime`), each call for
another session with such a history: `POST /v1/device/outbox` with a paused session's step to `resuming`, which reads
all of `ready_since`, and `POST /v1/tasks/{task}/close`, whose step to `stopping` reads none of it. Every other call
that stores a step does so by the same statement."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.failover import watchdog
from agent_hub.scheduler import delivery, load
from agent_hub.sessions import transitions
from agent_hub.stream import presence
from tests.platform.hub.billing.support import price_list
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.measured import measured
from tests.platform.hub.orgs.support import World
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    BOUND,
    DEVICES,
    RESTING,
    SEEDED,
    STEP,
    TRIES,
    HubTime,
    _at_hub,
    _checkpoint,
    _estate,
    _ok,
    _slowest,
)
from tests.platform.hub.tasks.support import Desk

CROWD = 200
STEPS = 40
LONG = 2 * TRIES
LONG_STEPS = 933
LATE_SECONDS = 600
"""How late the reports of one device of the estate reach the hub: more than `delivery.BEHIND_SECONDS`."""
ENDED = 1_600
"""Ended sessions each device still names in `worked_at`: nearly all of the about 1,650 that ended on each device of
the estate, so with its open ones a device stays below what the column keeps (`presence.KEPT_SESSIONS`)."""


def _credited(owner: psycopg.Connection[Any], sessions: list[UUID], now: datetime) -> None:
    """Billing is active, and every organization of `sessions` has credit that was filled up again a minute ago."""
    owner.execute(
        "INSERT INTO hub.price_list (version, valid_from, document, created_at) VALUES (1, %s, %s, %s)",
        (now - timedelta(days=1), Jsonb(price_list()), now - timedelta(days=1)),
    )
    owner.execute(
        "INSERT INTO hub.credit_account (org_id, balance_micro_usd, booked_micro_usd, updated_at, refilled_at)"
        " SELECT DISTINCT org_id, 1, 1, %(at)s::timestamptz, %(at)s::timestamptz FROM hub.session"
        " WHERE id = ANY(%(ids)s)"
        " ON CONFLICT (org_id) DO UPDATE SET balance_micro_usd = 1, booked_micro_usd = 1, refilled_at = %(at)s",
        {"at": now - timedelta(minutes=1), "ids": sessions},
    )


def _reported(owner: psycopg.Connection[Any], late: UUID, now: datetime) -> None:
    """Every open session without a step gets `STEPS` its device reported, one a minute until ten minutes ago: on time,
    those of the device `late` `LATE_SECONDS` after they happened. Written in steps of `STEP` rows, each followed by a
    checkpoint, as the estate is."""
    resting = [
        row[0]
        for row in owner.execute(
            "SELECT s.id FROM hub.session s WHERE s.state NOT IN ('stopped', 'failed')"
            " AND NOT EXISTS (SELECT 1 FROM hub.session_transition t WHERE t.session_id = s.id)"
        ).fetchall()
    ]
    assert len(resting) >= RESTING - CROWD
    each = STEP // STEPS
    for first in range(0, len(resting), each):
        owner.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
            " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END,"
            " r.at - CASE WHEN s.device_id = %(late)s THEN %(seconds)s ELSE 0 END * interval '1 second',"
            " r.at, s.device_id FROM hub.session s, generate_series(1, %(steps)s) n,"
            " LATERAL (SELECT %(newest)s::timestamptz - (%(steps)s - n) * interval '1 minute' AS at) r"
            " WHERE s.id = ANY(%(ids)s)",
            {
                "late": late,
                "seconds": LATE_SECONDS,
                "steps": STEPS,
                "newest": now - timedelta(minutes=10),
                "ids": resting[first : first + each],
            },
        )
        _checkpoint()


def _stored(desk: Desk, owner: psycopg.Connection[Any], crowd: list[UUID]) -> dict[str, list[float]]:
    """The durations of storing the next step of the paused sessions of the crowd (`resuming`) and of its idle ones
    (`working`), each call rolled back: of one paused session with the longest history, and of all at once."""
    now = desk.hub.clock()
    owner.execute("UPDATE hub.session SET state = 'idle', state_reason = NULL WHERE id = ANY(%s)", (crowd[1::2],))
    statement = transitions._STORE_ALL.format(ready=delivery.ready_since_sql())
    figures = {}
    with desk.hub.pool.connection() as connection:
        for name, count in ((f"one step after {LONG_STEPS + 1}", 1), (f"{CROWD} steps at once", CROWD)):
            states = ["resuming" if place % 2 == 0 else "working" for place in range(count)]
            reported = ([None] * count, [now] * count, [now] * count, [None] * count, [False] * count)
            values = (crowd[:count], states, *reported)

            def store(values: tuple[Any, ...] = values, count: int = count) -> None:
                with connection.transaction(force_rollback=True):
                    ready = connection.execute(statement + " RETURNING ready_since", values).fetchall()
                assert len(ready) == count
                assert all(row[0] is not None for row in ready)

            figures[f"transitions: {name}"] = _slowest(store)
    return figures


def _called(
    desk: Desk, fleet: Fleet, crowd: list[UUID], tasks: dict[UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> dict[str, list[float]]:
    """The durations at the hub of the two calls (module docstring): the paused and the idle sessions of the crowd with
    the longest history, one per call."""
    outbox, stack = Outbox(desk, fleet), desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    paused, idle = iter(crowd[:LONG:2]), iter(crowd[1:LONG:2])
    seq = outbox.position()

    def resumed() -> None:
        nonlocal seq
        seq += 1
        response = outbox.push(outbox.transition(seq, str(next(paused)), "resuming"))
        _ok(response)
        assert [result["status"] for result in response.json()["results"]] == ["ok"]

    def closed() -> None:
        desk.hub.clock.advance(1)
        _ok(desk.scene.writer.browser.post(f"/v1/tasks/{tasks[next(idle)]}/close", json={}))

    figures = {
        "POST /v1/device/outbox": _at_hub(hub_time, resumed)[0],
        "POST /v1/tasks/{task}/close": _at_hub(hub_time, closed)[0],
    }
    newest = desk.rows(
        "SELECT DISTINCT ON (session_id) state, ready_since IS NULL FROM hub.session_transition"
        " WHERE session_id = ANY(%s) ORDER BY session_id, seq DESC",
        crowd[:LONG],
    )
    assert sorted(newest) == [("resuming", False)] * TRIES + [("stopping", True)] * TRIES
    return figures


def _named(owner: psycopg.Connection[Any], crowd: list[UUID], now: datetime) -> None:
    """The heartbeats of every device name its open sessions, those of the crowd at work and the others as the hub reads
    them, each at work once before the hub's last report; every device has sent a sample. `worked_at` also holds
    `ENDED` sessions that ended on the device since, each at work an hour ago: the column keeps a session for two
    hours, whatever became of it."""
    owner.execute(
        "UPDATE hub.device_presence p SET reported_states = n.named, worked_at = n.worked FROM (SELECT s.device_id,"
        " jsonb_object_agg(s.id::text, jsonb_build_array(CASE WHEN s.id = ANY(%(crowd)s) THEN 'working'"
        " ELSE s.state END, %(at)s::float8)) AS named,"
        " jsonb_object_agg(s.id::text, extract(epoch FROM s.active_at)::float8 - 60) AS worked FROM hub.session s"
        " WHERE s.device_id IS NOT NULL AND s.state NOT IN ('stopped', 'failed') GROUP BY s.device_id) n"
        " WHERE n.device_id = p.device_id",
        {"crowd": crowd, "at": now.timestamp()},
    )
    owner.execute(
        "UPDATE hub.device_presence p SET worked_at = COALESCE(p.worked_at, '{}'::jsonb) || n.worked FROM ("
        "SELECT k.device_id, jsonb_object_agg(k.id::text, %(at)s::float8) AS worked FROM ("
        "SELECT s.device_id, s.id, row_number() OVER (PARTITION BY s.device_id ORDER BY s.id) AS place"
        " FROM hub.session s WHERE s.device_id IS NOT NULL AND s.state = 'stopped') k"
        " WHERE k.place <= %(ended)s GROUP BY k.device_id) n WHERE n.device_id = p.device_id",
        {"at": (now - timedelta(hours=1)).timestamp(), "ended": ENDED},
    )
    named = owner.execute(
        "SELECT count(*), min(n.sessions), max(n.sessions) FROM hub.device_presence p, LATERAL ("
        "SELECT count(*) AS sessions FROM jsonb_object_keys(p.worked_at)) n WHERE p.worked_at IS NOT NULL"
    ).fetchone()
    assert named is not None
    assert named[0] >= DEVICES
    assert ENDED <= named[1] <= named[2] <= presence.KEPT_SESSIONS, named
    owner.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries)"
        " SELECT p.device_id, %s, '{}', '[]' FROM hub.device_presence p ON CONFLICT (device_id) DO NOTHING",
        (now,),
    )


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_late_prompts_are_measured_within_the_maximum_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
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
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted', model_access = 'platform'"
        " WHERE id = ANY(%s)",
        (crowd[::2],),
    )
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by, ready_since)"
        " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, %(old)s + n * interval '1 minute',"
        " %(old)s + n * interval '1 minute', %(device)s, CASE WHEN n %% 2 = 1 THEN %(old)s END"
        " FROM unnest(%(ids)s::uuid[]) s(id), generate_series(1, %(steps)s) n",
        {"old": now - timedelta(hours=3), "ids": crowd, "device": device, "steps": STEPS},
    )
    desk.hub.clock.advance(1)
    assert desk.prompt(desk.scene.writer, task).status_code == 200
    # suspended for a model quota that is back: the credit of its organization is asked as well
    owner.execute(
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted', model_access = 'platform'"
        " WHERE id = %s",
        (session,),
    )
    desk.hub.clock.advance(60)
    desk.online(desk.scene.device)
    now = desk.hub.clock()
    _credited(owner, [*crowd, UUID(session)], now)
    _reported(owner, UUID(desk.scene.other_device.id), now)
    _named(owner, crowd, now)
    quiet(migrated_db, *SEEDED, "hub.session_transition", "hub.device_vm_queue")
    with desk.hub.pool.connection() as connection:
        after = load.online_after(now, 30)
        assert delivery.measure(connection, now, after) == {str(device): delivery.Waits(1, 60.0)}
        figures = {"delivery.measure": _slowest(lambda: delivery.measure(connection, now, after))}
        # every device of the estate counts as connected, so one reading covers all of them; timed before it is
        # checked, so the first call is among the figures
        every = now - timedelta(hours=1)
        owed = _slowest(lambda: watchdog.unheard(connection, every, {}))
        volume = f"{DEVICES} devices, {RESTING} open sessions, each named twice, {ENDED} ended ones named per device"
        measured("delivery.unheard", max(owed), volume)
        missing = watchdog.unheard(connection, every, {})
        assert set(missing) == {str(item) for item in crowd}
        assert {owes.device for owes in missing.values()} == {str(device)}
        found = _slowest(lambda: delivery.behind(connection, now, every, missing))
        measured("delivery.behind", max(found), f"{DEVICES} devices, {RESTING} open sessions, {STEPS} steps each")
        assert len(watchdog.report_lags(connection, now, every)) >= DEVICES
        # the reports of the crowd are missing since just now, so only the late device is behind
        assert delivery.behind(connection, now, every, missing) == {desk.scene.other_device.id: LATE_SECONDS}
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
    tasks = dict(owner.execute("SELECT id, task_id FROM hub.session WHERE id = ANY(%s)", (crowd,)).fetchall())
    quiet(migrated_db, *SEEDED, "hub.session_transition")
    figures |= _called(desk, fleet, crowd, tasks, monkeypatch)
    for name, found in figures.items():
        print(f"{name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}")
    assert all(value < BOUND for found in figures.values() for value in found), figures
