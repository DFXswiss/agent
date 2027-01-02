"""U-HUB-scheduler (timing, rule E-87, ADR-1191 section 6): the statements of the refused VM starts
(`agent_hub.scheduler.refusals`) at a volume no production hub has: `DEVICES` devices with `EACH` ended refusals each,
and the scene's device with `OPEN` more that still stand.

`TRIES` calls of each, one after the other: storing a refusal, ending the standing ones with a heartbeat, the standing
ones with the candidates of a placement, the newest one of a page of devices and the frame for the open pages. The row
`WORK refusals.statements` of the response times takes the slowest of all of them (`tests/platform/hub/measured.py`),
and the list alone judges it."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.scheduler import diskroom, load, refusals
from agent_hub.scheduler.refusals import Refused
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import CAPACITY, Desk

WORK = "refusals.statements"
DEVICES, EACH, OPEN, TRIES = 2_000, 500, 200, 40
PAGE = 200
"""The devices of one page of `GET /v1/orgs/{org}/devices` at most."""
FREE = 20_000
_ROWS = """
INSERT INTO hub.vm_refusal (session_id, device_id, resource, need_mib, free_mib, reported_mib, refused_at, changed_at)
SELECT gen_random_uuid(), d.id, 'memory', 8400, 900, %(free)s, %(now)s - i * interval '1 minute',
  CASE WHEN %(ended)s THEN %(now)s END
FROM unnest(%(devices)s::uuid[]) AS d (id), generate_series(1, %(each)s) i
"""


@pytest.mark.timing
def test_the_statements_of_the_refused_starts_are_measured_at_production_volume(
    desk: Desk, migrated_db: HubDatabase, owner: psycopg.Connection[Any]
) -> None:
    device = desk.scene.device
    report = {**CAPACITY, "memory_measured_free_mib": FREE}
    desk.online(device, report)
    _task, session = desk.started()
    now = desk.hub.clock()
    with owner.transaction():
        made = owner.execute("SELECT gen_random_uuid()::text FROM generate_series(1, %s)", (DEVICES,)).fetchall()
        others = [str(row[0]) for row in made]
        rows = {"now": now, "free": FREE}
        owner.execute(_ROWS, {**rows, "devices": [*others, device.id], "each": EACH, "ended": True})
        owner.execute(_ROWS, {**rows, "devices": [device.id], "each": OPEN, "ended": False})
    quiet(migrated_db, "hub.vm_refusal")
    refused = Refused("memory", 8192 + diskroom.VM_HOST_MIB, 900)
    window = desk.hub.config.device_online_seconds
    with desk.hub.pool.connection() as connection:
        calls: dict[str, Callable[[], object]] = {
            "record": lambda: refusals.record(connection, session, refused, now),
            "settle, nothing ends": lambda: refusals.settle(connection, UUID(device.id), report, now),
            "settle, all end": lambda: refusals.settle(
                connection, UUID(device.id), {**report, "memory_measured_free_mib": 0}, now
            ),
            "load.candidates": lambda: load.candidates(connection, desk.wg, now, window),
            "newest": lambda: refusals.newest(connection, [device.id, *others[: PAGE - 1]]),
            "frames": lambda: refusals.frames(connection, device.id),
        }
        found: dict[str, Any] = {}
        for name, call in calls.items():
            figures = []
            for _ in range(TRIES):
                started = time.perf_counter()
                found[name] = call()
                figures.append(time.perf_counter() - started)
                connection.rollback()
            measured(WORK, max(figures), f"{name}, slowest of {TRIES}")
    assert [org for org, _data in found["record"]] == [UUID(desk.scene.org)]
    assert (found["settle, nothing ends"], found["settle, all end"]) == (False, True)
    assert [len(item.standing) for item in found["load.candidates"] if item.device_id == device.id] == [OPEN]
    assert len(found["newest"]) == PAGE
    assert [org for org, _data in found["frames"]] == [UUID(desk.scene.org)]
