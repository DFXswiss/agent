"""ADR-953: every grant from the work VM queue - a new VM, a pool entry, a stopped VM started again - is recorded as
`runner.sync_state` key `workvm_granted`, the fact the doctor reports and the runner release's preflight judges by
(Review 1 of 7080a3e: a resume creates no `runner.workvm` row, so the age of the newest row proves nothing)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.github import snapshot
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.manager import WorkVms

from .kit import TASK, World, session


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


def granted_at(world: World) -> list[tuple[str]]:
    with psycopg.connect(world.dsn, autocommit=True) as conn:
        return [
            (str(row[0]),)
            for row in conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (records.GRANTED_KEY,))
        ]


def test_every_grant_of_the_queue_is_recorded_a_resume_as_well(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[list[tuple[str]], list[tuple[str]], int]:
        created = await vms.request(session(), {"cpus": 4})
        first = granted_at(world)
        found = await records.for_scope(vms.deps.db, task_id=TASK, session_id=None)
        assert found is not None
        await vms.stop(found, reason="idle")
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            conn.execute("DELETE FROM runner.sync_state WHERE key = %s", (records.GRANTED_KEY,))
        world.now += timedelta(seconds=300)
        resumed = await vms.request(session(), {"cpus": 4})
        assert resumed["workvm_id"] == created["workvm_id"]  # the same VM: started again, no new row
        with psycopg.connect(world.dsn, autocommit=True) as conn:
            rows = conn.execute("SELECT count(*) FROM runner.workvm").fetchone()
        assert rows is not None
        return first, granted_at(world), int(rows[0])

    first, second, rows = world.run(body)
    assert (len(first), len(second), rows) == (1, 1, 1)
    assert int(second[0][0]) - int(first[0][0]) >= 300  # the resume wrote its own grant
    assert int(second[0][0]) <= int(world.now.timestamp())


def test_a_failing_record_of_a_grant_never_fails_the_start(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(db: Any, at: Any) -> None:
        raise RuntimeError("store away")

    monkeypatch.setattr(records, "granted", broken)
    created = world.run(lambda vms: vms.request(session(), {"cpus": 4}))
    assert created["created"] is True
    assert granted_at(world) == []
