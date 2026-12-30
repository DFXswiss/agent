"""U-HUB-capacity (timing, ADR-1191 sections 2 and 6): the two lists of the job `capacity.rebalance` that leave a
session alone after its device answered `busy` - the idle sessions the balancing step judges (`balance.idle`,
`IDLE_SQL`) and the sessions of a short device (`rebalance.candidates`) - answer within the maximum at a volume like
production's, each single call.

The estate is that of the scheduler's timing test (100,000 tasks, 520,000 main sessions on 300 devices); `CROWD` resting
sessions of it stand on one device, several times what the largest device holds, each with `STEPS` transitions, and the
device answered `busy` to every second one a minute ago. What the balancing step reads again of one session under its
locks (`balance._movable`) stays within the bound as well."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.capacity import balance, rebalance
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import BOUND, SEEDED, _estate, _slowest
from tests.platform.hub.tasks.support import Desk

CROWD = 500
STEPS = 40


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_sessions_a_round_may_ask_are_listed_within_the_maximum_at_production_volume(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any]
) -> None:
    desk = Desk(org_device_scene(world))
    _estate(desk, owner)
    device, now = UUID(desk.scene.device.id), desk.hub.clock()
    crowd = [
        row[0]
        for row in owner.execute(
            "SELECT id FROM hub.session WHERE state = 'idle' AND depth = 0 AND device_id <> %s ORDER BY id LIMIT %s",
            (device, CROWD),
        ).fetchall()
    ]
    assert len(crowd) == CROWD
    answered = {"device": device, "at": now - timedelta(minutes=1)}
    owner.execute("UPDATE hub.session SET device_id = %s WHERE id = ANY(%s)", (device, crowd))
    owner.execute(
        "UPDATE hub.session SET release_requested_at = %(at)s, release_closed_at = %(at)s, release_outcome = 'busy',"
        " release_target = %(device)s, release_cut = false, release_need_mib = 4096 WHERE id = ANY(%(ids)s)",
        {**answered, "ids": crowd[::2]},
    )
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, %(old)s + n * interval '1 minute',"
        " %(old)s + n * interval '1 minute' FROM unnest(%(ids)s::uuid[]) s(id), generate_series(1, %(steps)s) n",
        {"old": now - timedelta(hours=3), "ids": crowd, "steps": STEPS},
    )
    quiet(migrated_db, *SEEDED, "hub.session_transition")
    [(task,)] = owner.execute("SELECT task_id FROM hub.session WHERE id = %s", (crowd[1],)).fetchall()
    with desk.hub.pool.connection() as connection:
        assert balance._movable(connection, task, crowd[1], now)
        assert len(balance.idle(connection, str(device), now)) == balance.TRIES_PER_DEVICE
        assert len(rebalance.candidates(connection, str(device), now)) >= CROWD // 2
        figures = {
            "balance.idle": _slowest(lambda: balance.idle(connection, str(device), now)),
            "balance._movable": _slowest(lambda: balance._movable(connection, task, crowd[1], now)),
            "rebalance.candidates": _slowest(lambda: rebalance.candidates(connection, str(device), now)),
        }
    for name, found in figures.items():
        print(f"{name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}")
    assert all(value < BOUND for found in figures.values() for value in found), figures
