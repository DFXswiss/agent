"""The VMs of the measuring runs on the devices (`agent_hub.measuring.place`, `.orders`, ADR-2852): the job places them,
the device reads them in its desired state, starts each once and reports its end.

The scene of the placed CI checks (`tests/platform/hub/capacity/test_moves.Moves`): `S` (`scene.short`) runs the main
session of the organization's task, `R` (`scene.room`) runs nothing; both have room and announced `ci.measuring`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.centralbuilds.store import refusal_hold
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, rules, store
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

HEAD = "a" * 40
CORE = "invented-org/core"
UNIT, OTHER = ("test-results", "unit"), ("test-results", "other")
ME, ORGS = ("response-times", "GET /v1/me"), ("response-times", "GET /v1/orgs")
FILES = [{"list": "test-results", "csv": "test,last_run\n"}]


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    scene = Moves(desk, fleet)
    desk.online(scene.short, ROOM)
    desk.online(scene.room, ROOM)
    task, _session = scene.task(state="working")
    desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6',"
        " features = array_append(coalesce(features, '{}'::text[]), %s)",
        place.FEATURE,
    )
    desk.execute(
        "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at) VALUES (%s, %s, 30, %s, %s)",
        desk.org,
        task,
        str(desk.scene.writer.id),
        scene.now(),
    )
    return scene


def written[T](scene: Moves, work: Callable[[store.Connection], T]) -> T:
    with transaction(scene.context.pool) as connection:
        return work(connection)


def run_of(scene: Moves, *jobs: store.Planned, name: str | None = CORE) -> UUID:
    """A run of a repository with these VMs to place."""
    repo = UUID(uuid7())
    scene.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, read_error, listed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        repo,
        scene.desk.org,
        name,
        None if name else "back",
        None if name else "alias_unmapped",
        scene.now(),
    )

    def begin(connection: store.Connection) -> UUID:
        now, person = scene.now(), UUID(str(scene.desk.scene.writer.id))
        run = store.start(connection, org_id=UUID(scene.desk.org), repo_id=repo, head=HEAD, now=now, person=person)
        assert store.planned(connection, run.run_id, HEAD, jobs, now)
        return run.run_id

    return written(scene, begin)


def vm(cores: int, *rows: tuple[str, str]) -> store.Planned:
    """A VM that runs these test runs."""
    return store.Planned(rules.TEST, cores, 100, rows)


TIMES = store.Planned(rules.TIME, 2, 60, (ME, ORGS))


def placed(scene: Moves) -> int:
    """One pass of the job `measuring.place`."""
    return place.place_waiting(scene.context)


def listed(scene: Moves, device: Actor) -> list[dict[str, Any]]:
    return list(scene.state(device)["measuring"])


def host(scene: Moves) -> tuple[Actor, dict[str, Any]]:
    """The device that holds the only placed VM, and what it reads of it."""
    [found] = [(device, job) for device in (scene.short, scene.room) for job in listed(scene, device)]
    return found


def start(scene: Moves, device: Actor, job: dict[str, Any], claim: str | None = None) -> Any:
    path = f"/v1/device/measuring-jobs/{job['job_id']}/start"
    body = {"placement": job["placement"], "claim": claim or uuid7()}
    response = scene.fleet.client(device).post(path, json=body)
    assert response.status_code == 200, response.text
    return response.json()["order"]


def end(scene: Moves, device: Actor, job: dict[str, Any], outcome: str = "done", **body: Any) -> bool:
    path = f"/v1/device/measuring-jobs/{job['job_id']}/end"
    response = scene.fleet.client(device).post(path, json={"placement": job["placement"], "outcome": outcome, **body})
    assert response.status_code == 200, response.text
    return bool(response.json()["taken"])


def line(row: tuple[str, str], verdict: str = "pass") -> dict[str, str]:
    return {"list": row[0], "entry": row[1], "line": f"line of {row[1]}", "verdict": verdict}


def jobs(scene: Moves) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in scene.desk.rows("SELECT kind, state, reason FROM hub.measuring_job ORDER BY id")]


def online(scene: Moves) -> None:
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOM)


def later(scene: Moves, by: timedelta) -> None:
    scene.desk.hub.clock.advance(int(by.total_seconds()))


def test_a_run_is_measured_and_entered_on_the_devices(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT, OTHER))
    assert (listed(scene, scene.short), listed(scene, scene.room)) == ([], [])
    assert placed(scene) == 1
    device, job = host(scene)
    other = scene.room if device is scene.short else scene.short
    assert job["placement"] == 1
    assert start(scene, other, job) is None  # it is not placed there
    claim = uuid7()
    order = start(scene, device, job, claim)
    [(task, wg, session)] = scene.desk.rows(
        "SELECT s.task_id::text, s.wg_id::text, s.id::text FROM hub.session s"
        " JOIN hub.measuring_setting m ON m.task_id = s.task_id"
    )
    assert order == {
        "org_id": scene.desk.org,
        "wg_id": wg,
        "task_id": task,
        "session_id": session,
        "kind": "test",
        "cpus": 4,
        "timeout_seconds": 5280,
        "head": HEAD,
        "url": f"https://codeload.github.com/{CORE}/tar.gz/{HEAD}",
        "rows": [{"list": "test-results", "entry": "other"}, {"list": "test-results", "entry": "unit"}],
        "results": [],
    }
    assert start(scene, device, job, claim) == order  # its answer was lost
    assert end(scene, device, job, rows=[line(UNIT, "fail"), line(OTHER)])
    assert not end(scene, device, job)  # the report sent twice
    assert listed(scene, device) == []
    assert placed(scene) == 1  # the VM that enters the results
    device, job = host(scene)
    order = start(scene, device, job)
    assert (order["kind"], order["cpus"], order["rows"]) == ("enter", 2, [])
    assert [result["line"] for result in order["results"]] == ["line of other", "line of unit"]
    assert end(scene, device, job, files=FILES)
    assert placed(scene) == 0
    assert scene.desk.rows("SELECT id, state FROM hub.measuring_run") == [(run, "publishing")]
    assert scene.desk.rows("SELECT list, csv FROM hub.measuring_file") == [("test-results", FILES[0]["csv"])]


def test_a_vm_that_measures_endpoints_is_alone_on_a_quiet_device(scene: Moves) -> None:
    run_of(scene, TIMES, TIMES_OF_ANOTHER, vm(1, UNIT), vm(1, OTHER))
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOM, load=(90, 90))
    assert placed(scene) == 2  # the two tests; no device is quiet
    assert {state for kind, state, _reason in jobs(scene) if kind == "time"} == {"waiting"}
    online(scene)
    held = {device.id for device in (scene.short, scene.room) if listed(scene, device)}
    assert placed(scene) == 2 - len(held)  # beside no other measuring VM
    for device in (scene.short, scene.room):
        for job in listed(scene, device):
            assert end(scene, device, job, rows=[line(UNIT), line(OTHER)])
    run_of(scene, vm(1, UNIT), name="invented-org/second")
    assert placed(scene) == 2  # the test first, then endpoints on the other device alone
    kinds = scene.desk.rows("SELECT device_id::text, kind FROM hub.measuring_job WHERE state = 'placed'")
    assert sorted(kind for _device, kind in kinds) == ["test", "time"]
    assert len({device for device, _kind in kinds}) == 2


TIMES_OF_ANOTHER = store.Planned(rules.TIME, 2, 50, (("response-times", "GET /v1/tasks"),))


def test_the_free_share_of_a_device_stays_free(scene: Moves) -> None:
    """`ROOM` has 24 GiB of 32 GiB free: a VM of 4 cores (8 GiB) leaves half of the budget, a second one a quarter."""
    run_of(scene, vm(4, UNIT), vm(4, OTHER), vm(4, ("test-results", "third")))
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 51")
    assert placed(scene) == 0
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 50")
    assert placed(scene) == 2
    assert [len(listed(scene, device)) for device in (scene.short, scene.room)] == [1, 1]
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 25")
    assert placed(scene) == 1


def test_a_refused_vm_goes_to_the_next_device_and_waits_when_none_is_left(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    seen = []
    for _ in range(2):
        assert placed(scene) == 1
        device, job = host(scene)
        seen.append(device.id)
        assert end(scene, device, job, "refused", reason="no_capacity")
    assert set(seen) == {scene.short.id, scene.room.id}
    assert placed(scene) == 0
    later(scene, timedelta(seconds=refusal_hold()))
    online(scene)
    assert placed(scene) == 1
    assert host(scene)[1]["placement"] == 3


def test_a_vm_nobody_starts_or_ends_is_not_waited_for(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    later(scene, rules.NOT_STARTED)
    online(scene)
    assert placed(scene) == 1  # given back, and placed on the other device
    assert start(scene, device, job) is None
    device, job = host(scene)
    assert job["placement"] == 2
    assert start(scene, device, job) is not None
    later(scene, rules.OFFLINE)  # no heartbeat of any device since
    assert placed(scene) == 0
    assert jobs(scene) == [("test", "waiting", "device_lost")]
    online(scene)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    later(scene, rules.SILENT)
    online(scene)
    assert placed(scene) == 0
    assert jobs(scene) == [("test", "unfinished", "vm_silent")]  # the second loss
    assert not end(scene, device, job, rows=[line(UNIT)])
    assert scene.desk.rows("SELECT state, reason FROM hub.measuring_run") == [("failed", "nothing_measured")]


def test_a_held_placement_lock_leaves_the_jobs_to_the_next_pass(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(place, "RETRY_SECONDS", 0.05)
    run_of(scene, vm(4, UNIT))
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert placed(scene) == 0
    assert placed(scene) == 1


def test_only_a_device_that_hosts_measuring_vms_gets_one(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, %s)", place.FEATURE)
    assert placed(scene) == 0
    assert "measuring" not in scene.state(scene.room)


def test_without_a_task_no_vm_is_placed_or_started(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()")  # another organization's
    assert start(scene, device, job) is None
    assert jobs(scene) == [("test", "waiting", "no_order")]
    assert placed(scene) == 0


def test_a_repository_without_a_name_gets_no_order(scene: Moves) -> None:
    """The hub knows the alias alone, so it cannot name the code."""
    run_of(scene, vm(4, UNIT), name=None)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is None
    assert jobs(scene) == [("test", "waiting", "no_order")]


def test_a_stop_takes_the_vm_from_its_device(scene: Moves) -> None:
    run = run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    person = UUID(str(scene.desk.scene.writer.id))
    told = written(
        scene, lambda connection: store.stop(connection, run, person, scene.now(), org_id=UUID(scene.desk.org))
    )
    assert told == [UUID(device.id)]
    assert listed(scene, device) == []
    assert not end(scene, device, job, rows=[line(UNIT)])


def test_the_largest_reports_and_orders_fit(scene: Moves) -> None:
    """A run of 2,000 rows, as many per VM as one may have; a statement over 100 ms fails every hub test."""
    rows = [("response-times", f"GET /v1/{number}") for number in range(2000)]
    batches = [rows[at : at + rules.MAX_ROWS] for at in range(0, len(rows), rules.MAX_ROWS)]
    run_of(scene, *(store.Planned(rules.TIME, 2, 60, tuple(batch)) for batch in batches))
    for _ in range(len(batches) // 2):
        assert placed(scene) == 2  # one alone on each device
        for device in (scene.short, scene.room):
            [job] = listed(scene, device)
            measured = [(row["list"], row["entry"]) for row in start(scene, device, job)["rows"]]
            assert len(measured) == rules.MAX_ROWS
            assert end(scene, device, job, rows=[line(row) for row in measured])
    assert placed(scene) == 1
    device, job = host(scene)
    assert len(start(scene, device, job)["results"]) == 2000
    text = "x" * (store.MAX_FILE_BYTES // 2)
    assert end(scene, device, job, files=[{"list": name, "csv": text} for name in ("test-results", "response-times")])
