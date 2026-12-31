"""U-HUB-stream (timing, rule E-87, ADR-1191 sections 2 and 6): the calls the free figure of ADR-2020 D-2020-15 (package
ML-21) adds or changes, each single one at a volume like production's, within the maximum (`BOUNDED`).

The estate of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`DEVICES` devices of one organization,
assigned to its workgroup and online, 100,000 tasks, 500,000 ended and 20,000 resting main sessions), the ended ones
with their end time an hour ago (`_ENDED`), `CANDIDATES` of the devices moved out of the workgroup as
certified platform devices (`_CANDIDATES`), and on top: every
device reports its disk figures and container size, the history `hub.device_load` holds `HISTORY` measurements per
device (15 s apart) with the newest copied to the device, `WAITING_STARTS` granted work starts and a session VM per
device count as the hub's reservations. Measured (the slowest of `TRIES` calls each): the heartbeat of the scene's
device with a load measurement and `NAMED_SESSIONS` sessions (`presence.heartbeat`, which writes the changed capacity,
what the frame names of the sessions, the history row with the free figure and its copy in one transaction), its
`record_load` alone and the read of the reservations it adds
(`diskroom.reservations` of one device), what the watchdog reads of a waiting session beside the heartbeats
(`_watchdog`), the first heartbeat on columns a hub without their bound filled (`_first_trim`), a
reconnect with full columns and the heartbeat after it (`_reconnect`), and the five
device lists that serve the figure at the hub: `GET /v1/orgs/{org}/devices`, `GET /v1/workgroups/{wg}` and
`GET /v1/workgroups/{wg}/device-candidates` (`agent_hub.workgroups.read`),
`GET /v1/platform/fleet` (`agent_hub.platform.fleet`) and
`GET /v1/monitoring/overview`. Every one is held to the bound, the overview too, which stays over it until its
violation V57 is repaired.

With `E87_BASE=1` the same estate is measured on a hub from before the figure (the figures "before" of the pull
request): the history then has no free columns, and `record_load` takes no disk figures."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.failover import watchdog
from agent_hub.http import maximum
from agent_hub.scheduler import diskroom
from agent_hub.stream import presence
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.placement.test_placement import grant_operator
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import (
    SEEDED,
    TRIES,
    HubTime,
    _at_hub,
    _checkpoint,
    _estate,
    _ok,
    _slowest,
)
from tests.platform.hub.tasks.support import Desk

BASE = os.environ.get("E87_BASE") == "1"
"""Measure a hub from before the free figure (module docstring)."""
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
HISTORY = 2_000
"""Measurements per device in `hub.device_load`: 8 hours and 20 minutes of heartbeats, 600,000 rows at 300 devices."""
WAITING_STARTS = 1_000
"""Granted work starts within the reservations' window, spread over the devices."""
NAMED_SESSIONS = 1_000
"""The sessions the measured heartbeat names, all at work: the most one frame may name (03-api.md section 6.2)."""
BESIDE = 5
"""The entries of `reported_states` beside the sessions: `presence.FRAME`, `BACK`, `WHOLE`, `UNSTEADY` and `BEFORE`."""
UNBOUNDED = 10_000
"""The sessions each column of the first trim holds before it: ten full frames, five times what the hub keeps."""
TRANSITIONS = 3
"""The transitions of each of the 500,000 ended sessions: 1,500,000 rows of `hub.session_transition`."""
TURNS = 2_000
"""The transitions of the waiting session the watchdog judges: a long session, two per turn."""
_ENDED_TRANSITIONS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, %(seq)s, (ARRAY['requested', 'working', 'stopped'])[%(seq)s], %(now)s - interval '1 hour',
  %(now)s - interval '1 hour'
FROM hub.session s WHERE s.state = 'stopped'
"""
_OWN_TRANSITIONS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)
SELECT %(session)s, n.seq + i, CASE WHEN i %% 2 = 1 THEN 'working' ELSE 'idle' END, %(now)s, %(now)s, %(device)s
FROM (SELECT max(seq) AS seq FROM hub.session_transition WHERE session_id = %(session)s) n,
  generate_series(1, %(count)s) i
"""
BOUNDED = frozenset(
    {
        "presence.heartbeat (measured)",
        "presence.heartbeat (first trim)",
        "presence.heartbeat (after a reconnect)",
        "presence.connect (full columns)",
        "presence.record_load",
        "watchdog.ENDED_SQL",
        "watchdog.judged (waiting session)",
        "watchdog._locked",
        "watchdog._locked (after a reconnect)",
        "watchdog.judged (after a reconnect)",
        "diskroom.reservations (one device)",
        "GET /v1/orgs/{org}/devices",
        "GET /v1/workgroups/{wg}",
        "GET /v1/platform/fleet",
        "GET /v1/workgroups/{wg}/device-candidates",
        "GET /v1/monitoring/overview",
    }
)
GIB = 1024
SIZE = 228 * GIB + 225
CAPACITY = {
    "vm_memory_budget_mib": 28672,
    "vm_memory_used_mib": 16853,
    "pool_ready": 0,
    "disk_container_free_mib": 120 * GIB,
    "disk_container_growth_mib": 100 * GIB,
}
"""The stored capacity of every device of the estate: its disk figures (the size beside them unless `BASE`)."""
_HISTORY = """
INSERT INTO hub.device_load (device_id, measured_at, cpu_use_pct, memory_use_pct, score<free>)
SELECT d.id, %(now)s - make_interval(secs => 15 * i), 20, 30, 30<values>
FROM hub.device d, generate_series(1, %(rows)s) i
"""
_COPY = """
UPDATE hub.device SET load_score = 30, load_measured_at = %(now)s - interval '15 seconds'<copy>, capacity = %(capacity)s
"""
_STARTS = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id) AS a FROM hub.device)
INSERT INTO hub.work_start (session_id, ticket, caller, kind, cpus, memory_mib, disk_mib, created_at, expires_at,
  retry_at, reason, granted_at)
SELECT s.a[1 + i %% cardinality(s.a)], lpad(to_hex(i), 16, '0'), d.a[1 + i %% cardinality(d.a)], 'work', 2, 4096, 30720,
  %(now)s - interval '2 minutes', %(now)s + interval '1 hour', %(now)s, 'disk', %(now)s + interval '2 minutes'
FROM s, d, generate_series(1, %(count)s) i
"""
_VMS = """
INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || substr(md5(d.id::text), 1, 8), d.id, %(wg)s, 'running', 'golden-1', 4, 8192, 20,
  %(now)s + interval '2 minutes', %(now)s
FROM hub.device d
"""
"""Granted and created after every disk measurement the test sends (its clock moves 40 s), so the reservations hold
them all."""
CANDIDATES = 100
"""Devices of the estate turned into certified platform devices that are not assigned to the workgroup, while its
organization has platform access: the rows of `GET /v1/workgroups/{wg}/device-candidates`."""
_CANDIDATES = """
WITH picked AS (SELECT id FROM hub.device WHERE NOT (id = ANY(%(keep)s::uuid[])) ORDER BY id LIMIT %(candidates)s),
  moved AS (UPDATE hub.device d SET kind = 'platform', owner_org = NULL, certified_seq = 1 FROM picked p
    WHERE d.id = p.id RETURNING d.id)
UPDATE hub.wg_device a SET unassigned_seq = 1 FROM moved m WHERE a.device_id = m.id AND a.wg_id = %(wg)s
"""
_ENDED = "UPDATE hub.session SET ended_at = %(now)s - interval '1 hour' WHERE state = 'stopped'"
"""The ended sessions of `_estate` ended an hour ago, as the product writes every stopped session (its end time with its
state, `agent_hub.sessions.transitions`): without it every copied session would count as visible to the overview, which
cannot occur. The resting sessions stay open."""


def _volume(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The figure's part of the estate (module docstring), through the test's own owner connection."""
    now = desk.hub.clock()
    capacity = dict(CAPACITY) if BASE else {**CAPACITY, "disk_container_size_mib": SIZE}
    free = "" if BASE else ", free_milli, free_binding, free_cpu_milli, free_memory_milli, free_disk_milli"
    values = "" if BASE else ", 85, 'disk', 800, 700, 85"
    copy = "" if BASE else ", free_milli = 85, free_binding = 'disk'"
    keep = [desk.scene.device.id, desk.scene.other_device.id]
    params = {
        "now": now,
        "rows": HISTORY,
        "capacity": Jsonb(capacity),
        "count": WAITING_STARTS,
        "wg": desk.wg,
        "keep": keep,
        "candidates": CANDIDATES,
    }
    with owner.transaction():
        owner.execute(_HISTORY.replace("<free>", free).replace("<values>", values), params)
        owner.execute(_COPY.replace("<copy>", copy), params)
        owner.execute(_STARTS, params)
        owner.execute(_VMS, params)
        owner.execute(_CANDIDATES, params)
        owner.execute(_ENDED, params)
        owner.execute("UPDATE hub.org SET platform_access = true WHERE id = %s", (desk.org,))
        owner.execute("ANALYZE hub.device_load, hub.device, hub.work_start, hub.vm, hub.wg_device, hub.org")


def _heartbeats(connection: Any, device: UUID, figures: dict[str, list[float]], clock: Any) -> None:
    """The heartbeat of the scene's device with a load measurement, each a transaction of its own as the device
    socket runs it, with a changed capacity each time (its disk measurement moves), then `record_load` alone and the
    read of the reservations of one device."""
    row = connection.execute(
        "SELECT hub_instance, connected_at FROM hub.device_presence WHERE device_id = %s", (device,)
    ).fetchone()
    assert row is not None
    instance, connected_at = row

    def capacity() -> dict[str, int]:
        # measured on the device a second before the hub's clock: a changed capacity with every heartbeat
        at = int(clock().timestamp()) - 1
        found = {**CAPACITY, "cpu_use_pct": 19, "memory_use_pct": 14, "disk_measured_s": at}
        return found if BASE else {**found, "disk_container_size_mib": SIZE}

    def named() -> dict[str, Any]:
        # other sessions each time, so both columns reach their bound (`presence.KEPT_SESSIONS`) as well
        return {} if BASE else {"states": {str(new_id()): "working" for _ in range(NAMED_SESSIONS)}}

    frames = iter([named() for _ in range(TRIES)])

    def heartbeat() -> None:
        now, states = clock.advance(1), next(frames)
        with connection.transaction():
            beat = presence.heartbeat(
                connection, device, instance=instance, connected_at=connected_at, now=now, capacity=capacity(), **states
            )
        assert beat.current

    figures["presence.heartbeat (measured)"] = _slowest(heartbeat)

    def recorded() -> None:
        now = clock.advance(1)
        with connection.transaction():
            if BASE:
                assert presence.record_load(connection, device, now, 19, 14)
            else:
                assert presence.record_load(connection, device, now, 19, 14, figures=capacity())

    figures["presence.record_load"] = _slowest(recorded)
    figures["diskroom.reservations (one device)"] = _slowest(
        lambda: diskroom.reservations(connection, [str(device)], clock())
    )


def _watchdog(
    desk: Desk, owner: psycopg.Connection[Any], task: str, session: str, figures: dict[str, list[float]]
) -> None:
    """What the watchdog reads of a waiting session a heartbeat named at work (Review 2 of #4633): the end of its last
    turn (`ENDED_SQL`) and its whole judgment (`watchdog.judged`), and the task and the session under their locks
    (`watchdog._locked`, Review 2 of #4645), over `TRANSITIONS` rows of every ended session and `TURNS` of its own, with
    both columns of the heartbeats at their bound (`presence.KEPT_SESSIONS`)."""
    device, own, now = UUID(desk.scene.device.id), UUID(session), desk.hub.clock()
    # the trigger that keeps each session's order has its own test; run for every row it would write all sessions again
    owner.execute("ALTER TABLE hub.session_transition DISABLE TRIGGER session_transition_active_at")
    for seq in range(1, TRANSITIONS + 1):
        owner.execute(_ENDED_TRANSITIONS, {"seq": seq, "now": now})
        _checkpoint()
    owner.execute(_OWN_TRANSITIONS, {"session": own, "device": device, "now": now, "count": TURNS})
    owner.execute("ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER session_transition_active_at")
    owner.execute("ANALYZE hub.session_transition")
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        for _ in range(presence.KEPT_SESSIONS // NAMED_SESSIONS):
            others = {str(new_id()): "working" for _ in range(NAMED_SESSIONS)}
            _beat(connection, device, desk.hub.clock.advance(1), others)
        for state in ("working", "idle"):
            _beat(connection, device, desk.hub.clock.advance(1), {session: state})
        now = desk.hub.clock()
        assert _held(connection, device) == (presence.KEPT_SESSIONS, presence.KEPT_SESSIONS + BESIDE)
        assert watchdog.judged(connection, own, device, "idle", now, now=now).ended is not None
        figures["watchdog.ENDED_SQL"] = _slowest(lambda: connection.execute(watchdog.ENDED_SQL, (own,)).fetchone())
        figures["watchdog.judged (waiting session)"] = _slowest(
            lambda: watchdog.judged(connection, own, device, "idle", now, now=now)
        )

        def locked() -> None:
            with connection.transaction():
                found = watchdog._locked(connection, UUID(task), own, now)
            assert found is not None
            assert found[1].heard is not None
            assert found[1].heard.named == "idle"

        figures["watchdog._locked"] = _slowest(locked)


def _held(connection: Any, device: UUID) -> Any:
    """How many entries the row of the device holds in `worked_at` and in `reported_states`, there `BESIDE` that are no
    sessions."""
    return connection.execute(
        "SELECT (SELECT count(*) FROM jsonb_object_keys(worked_at)),"
        " (SELECT count(*) FROM jsonb_object_keys(reported_states)) FROM hub.device_presence WHERE device_id = %s",
        (device,),
    ).fetchone()


def _beat(connection: Any, device: UUID, now: datetime, states: dict[str, str]) -> None:
    """One heartbeat frame of the device's connection, a transaction of its own."""
    ((instance, connected_at),) = connection.execute(
        "SELECT hub_instance, connected_at FROM hub.device_presence WHERE device_id = %s", (device,)
    ).fetchall()
    capacity = {**CAPACITY, "disk_container_size_mib": SIZE}
    with connection.transaction():
        beat = presence.heartbeat(
            connection, device, instance=instance, connected_at=connected_at, now=now, capacity=capacity, states=states
        )
    assert beat.current


def _reconnect(desk: Desk, task: str, session: str, figures: dict[str, list[float]]) -> None:
    """A connect of a device whose columns are full, with as many words from before its last connect (Review 2 of
    #4663), the first heartbeat after it, which reads twice `presence.KEPT_SESSIONS` of them, and what the watchdog
    reads of the waiting `session` then, which each last frame before a connect names."""
    own, device, window = UUID(session), UUID(desk.scene.device.id), desk.hub.config.device_online_seconds
    connects, beats = list[float](), list[float]()
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        for turn in range(TRIES + 1):
            for frame in range(presence.KEPT_SESSIONS // NAMED_SESSIONS):
                now, states = desk.hub.clock.advance(1), {str(new_id()): "working" for _ in range(NAMED_SESSIONS - 1)}
                states[session if frame else str(new_id())] = "idle"
                started = time.perf_counter()
                _beat(connection, device, now, states)
                if turn and not frame:
                    beats.append(time.perf_counter() - started)
            now = desk.hub.clock.advance(1)
            started = time.perf_counter()
            with connection.transaction():
                assert presence.connect(connection, device, "hub-reconnect", now, window) is not None
            if turn:  # the first one has no words from before yet
                connects.append(time.perf_counter() - started)
            assert _held(connection, device) == (presence.KEPT_SESSIONS, BESIDE)
        ((before,),) = connection.execute(
            "SELECT count(*) FROM hub.device_presence, jsonb_object_keys(reported_states -> %s::text)"
            " WHERE device_id = %s",
            (presence.BEFORE, device),
        ).fetchall()
        assert before == 2 * presence.KEPT_SESSIONS - 1  # the session itself was named before both connects
        now = desk.hub.clock()

        def locked() -> None:
            with connection.transaction():
                found = watchdog._locked(connection, UUID(task), own, now)
            assert found is not None
            assert found[1].heard is not None
            assert found[1].heard.before

        figures["watchdog._locked (after a reconnect)"] = _slowest(locked)
        figures["watchdog.judged (after a reconnect)"] = _slowest(
            lambda: watchdog.judged(connection, own, device, "idle", now, now=now)
        )
    figures["presence.connect (full columns)"] = connects
    figures["presence.heartbeat (after a reconnect)"] = beats


def _first_trim(desk: Desk, owner: psycopg.Connection[Any], figures: dict[str, list[float]]) -> None:
    """The first heartbeat on a row whose two columns a hub without the bound filled with `UNBOUNDED` sessions each
    (Review 2 of #4633): it reads them all once and leaves `presence.KEPT_SESSIONS`."""
    device, found = UUID(desk.scene.device.id), []
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        for _ in range(TRIES):
            now = desk.hub.clock.advance(1)
            names = [str(new_id()) for _ in range(UNBOUNDED)]
            owner.execute(
                "UPDATE hub.device_presence SET worked_at = %s, reported_states = %s WHERE device_id = %s",
                (Jsonb(dict.fromkeys(names, now.timestamp())), Jsonb(dict.fromkeys(names, "working")), device),
            )
            states = {str(new_id()): "working" for _ in range(NAMED_SESSIONS)}
            started = time.perf_counter()
            _beat(connection, device, now, states)
            found.append(time.perf_counter() - started)
            assert _held(connection, device) == (presence.KEPT_SESSIONS, NAMED_SESSIONS + BESIDE)
    figures["presence.heartbeat (first trim)"] = found


@pytest.fixture
def fleet(world: World) -> Fleet:
    """The fleet of the device suites (`tests/platform/hub/device/conftest.py`), which this directory's conftest does
    not define."""
    return Fleet(world)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_free_figure_answers_within_the_maximum_at_production_volume(
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    task, session = _estate(desk, owner)
    _volume(desk, owner)
    grant_operator(desk, fleet, scene.writer)
    quiet(migrated_db, *SEEDED, "hub.device_load", "hub.work_start", "hub.vm")
    figures: dict[str, list[float]] = {}
    with hub.pool.connection() as connection:
        connection.autocommit = True
        _heartbeats(connection, UUID(scene.device.id), figures, hub.clock)
        if not BASE:
            ((free, binding),) = connection.execute(
                "SELECT free_milli, free_binding FROM hub.device WHERE id = %s", (UUID(scene.device.id),)
            ).fetchall()
            # 20 GiB of the device's room less its reservations (its session VM, its work starts) of 228.22 GiB
            assert binding == "disk"
            assert 0 <= free < 20 * GIB * 1000 // SIZE
    browser = scene.writer.browser
    if not BASE:
        _watchdog(desk, owner, task, session, figures)
        _reconnect(desk, task, session, figures)
        _first_trim(desk, owner, figures)
        built(browser)  # the stored answer of the fleet (`agent_hub.platform.fleet_store`)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    client: dict[str, list[float]] = {}
    calls: dict[str, Callable[[], object]] = {
        "GET /v1/orgs/{org}/devices": lambda: _ok(browser.get(f"/v1/orgs/{desk.org}/devices")),
        "GET /v1/workgroups/{wg}": lambda: _ok(browser.get(f"/v1/workgroups/{desk.wg}")),
        "GET /v1/platform/fleet": lambda: _ok(browser.get("/v1/platform/fleet")),
        "GET /v1/workgroups/{wg}/device-candidates": lambda: _ok(
            browser.get(f"/v1/workgroups/{desk.wg}/device-candidates")
        ),
        "GET /v1/monitoring/overview": lambda: _ok(browser.get("/v1/monitoring/overview", params={"org": desk.org})),
    }
    for name, call in calls.items():
        figures[name], client[name] = _at_hub(hub_time, call)
    listed = browser.get(f"/v1/workgroups/{desk.wg}/device-candidates").json()["candidates"]
    assert len(listed) == CANDIDATES
    if not BASE:
        devices = browser.get(f"/v1/orgs/{desk.org}/devices").json()["devices"]
        assert all(item["load"]["free_binding"] in ("disk", None) for item in devices)
    label = "ML-21 before" if BASE else "ML-21"
    print(
        "\n".join(
            f"{label} {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            + ("" if name not in client else f"; client {max(client[name]) * 1000:.1f} ms")
            for name, found in figures.items()
        )
    )
    slowest = {name: max(found) for name, found in figures.items() if name in BOUNDED}
    assert all(seconds < BOUND for seconds in slowest.values()), figures
