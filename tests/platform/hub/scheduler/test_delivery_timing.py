"""U-HUB-scheduler (timing, ADR-1191 sections 2 and 6): the measurement of the late prompts (`delivery.measure`, the job
`scheduler.delivery`) answers within 100 ms at a volume like production's, all its statements together, each single
call.

The estate is that of the scheduler's timing test (100,000 tasks, 520,000 main sessions on 300 devices); `CROWD` resting
sessions of it stand on one connected device, more than the largest device held on 2026-12-26 (128), every second one
suspended, each with `STEPS` transitions, so the statement reads the newest of many."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.scheduler import delivery, load
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import BOUND, SEEDED, _estate, _slowest
from tests.platform.hub.tasks.support import Desk

CROWD = 200
STEPS = 40


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_late_prompts_are_measured_within_100_ms_at_production_volume(
    world: World, migrated_db: HubDatabase, owner: psycopg.Connection[Any]
) -> None:
    desk = Desk(org_device_scene(world))
    task, session = _estate(desk, owner)
    device, now = UUID(desk.scene.device.id), desk.hub.clock()
    crowd = [
        row[0]
        for row in owner.execute(
            "SELECT id FROM hub.session WHERE state = 'idle' AND depth = 0 AND device_id <> %s ORDER BY id LIMIT %s",
            (device, CROWD),
        ).fetchall()
    ]
    assert len(crowd) == CROWD
    owner.execute("UPDATE hub.session SET device_id = %s WHERE id = ANY(%s)", (device, crowd))
    owner.execute("UPDATE hub.session SET state = 'suspended' WHERE id = ANY(%s)", (crowd[::2],))
    owner.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
        " SELECT s.id, n, CASE WHEN n %% 2 = 0 THEN 'idle' ELSE 'working' END, %(old)s + n * interval '1 minute',"
        " %(old)s + n * interval '1 minute' FROM unnest(%(ids)s::uuid[]) s(id), generate_series(1, %(steps)s) n",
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
    quiet(migrated_db, *SEEDED, "hub.session_transition")
    with desk.hub.pool.connection() as connection:
        after = load.online_after(now, 30)
        assert delivery.measure(connection, now, after) == {str(device): delivery.Waits(1, 60.0)}
        found = _slowest(lambda: delivery.measure(connection, now, after))
    print(f"delivery.measure: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}")
    assert all(value < BOUND for value in found), found
