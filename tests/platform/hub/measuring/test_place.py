"""The VMs of the measuring runs on the devices (`agent_hub.measuring.place`, `.orders`, ADR-2852): the job places them,
the device reads them in its desired state, starts each once and reports its end.

The scene of the placed CI checks (`tests/platform/hub/capacity/test_moves.Moves`): `S` (`scene.short`) runs the main
session of the organization's task, `R` (`scene.room`) runs nothing; both have room and announced `ci.measuring`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import vm_size
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import disk
from agent_hub.centralbuilds.store import refusal_hold
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.measuring import place, rules, store
from agent_hub.scheduler import occupancy
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import Desk

HEAD = "a" * 40
CORE = "invented-org/core"
UNIT, OTHER = ("test-results", "unit"), ("test-results", "other")
ME, ORGS = ("response-times", "GET /v1/me"), ("response-times", "GET /v1/orgs")
NO_LISTS: list[str] = []


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    scene = Moves(desk, fleet)
    desk.online(scene.short, ROOM)
    desk.online(scene.room, ROOM)
    task = working(scene)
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


def working(scene: Moves) -> Any:
    """A task whose session runs since an hour: one placed just now would still wait for its VM and hold its room."""
    task, _session = scene.task(state="working")
    scene.desk.execute(
        "UPDATE hub.session SET placed_at = %s WHERE task_id = %s", scene.now() - timedelta(hours=1), task
    )
    return task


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
        org = UUID(scene.desk.org)
        run = store.start(connection, org_id=org, repo_id=repo, head=HEAD, lists=NO_LISTS, now=now, person=person)
        assert store.planned(connection, run.run_id, jobs, now)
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


def line(row: tuple[str, str], verdict: str = "pass", size: int = 0) -> dict[str, str]:
    return {"list": row[0], "entry": row[1], "line": f"line of {row[1]}".ljust(size), "verdict": verdict}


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
    assert end(scene, device, job)
    assert placed(scene) == 0
    assert scene.desk.rows("SELECT id, state FROM hub.measuring_run") == [(run, "publishing")]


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
            assert start(scene, device, job) is not None
            assert end(scene, device, job, rows=[line(UNIT), line(OTHER)])
    run_of(scene, vm(1, UNIT), name="invented-org/second")
    assert placed(scene) == 2  # the test first, then endpoints on the other device alone
    kinds = scene.desk.rows("SELECT device_id::text, kind FROM hub.measuring_job WHERE state = 'placed'")
    assert sorted(kind for _device, kind in kinds) == ["test", "time"]
    assert len({device for device, _kind in kinds}) == 2


TIMES_OF_ANOTHER = store.Planned(rules.TIME, 2, 50, (("response-times", "GET /v1/tasks"),))


def test_no_test_joins_a_vm_that_measures_endpoints(scene: Moves) -> None:
    run_of(scene, TIMES)
    assert placed(scene) == 1
    device, job = host(scene)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id <> %s", place.FEATURE, device.id
    )
    run_of(scene, vm(1, UNIT), name="invented-org/second")
    assert placed(scene) == 0
    assert start(scene, device, job) is not None
    assert end(scene, device, job)
    assert placed(scene) == 1
    assert [found["job_id"] == job["job_id"] for found in listed(scene, device)] == [False]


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


@pytest.mark.parametrize(
    ("size", "budget", "used", "free", "admitted"),
    [
        ((16, "M5"), 98304, 0, 50, True),  # its 48 GiB leave half of 96 GiB
        ((16, "M5"), 98304, 0, 51, False),
        ((16, "M5"), 98304, 8192, 50, False),
        ((12, "M6"), 32768, 0, 90, True),  # the whole device, which holds no VM
        ((12, "M6"), 32768, 2048, 0, False),
    ],
)
def test_the_memory_of_a_vm_is_that_of_its_class(
    size: tuple[int, str], budget: int, used: int, free: int, admitted: bool
) -> None:
    job = store.Job(UUID(uuid7()), UUID(uuid7()), UUID(uuid7()), rules.TEST, size[0], (), None)
    capacity = SimpleNamespace(vm_memory_budget_mib=budget, vm_memory_used_mib=used)
    candidates = [SimpleNamespace(device_id="a", capacity=capacity, load=None, reserved=disk.NONE)]
    assert place._admits(job, free, {}, {"a": size[1]})(candidates, {}) == (candidates if admitted else [])


@pytest.mark.parametrize(
    ("promised", "fresh", "admitted"), [(0, (), True), (1, (), False), (0, (4,), True), (1, (4,), False)]
)
def test_memory_promised_since_the_last_report_is_no_free_share(
    promised: int, fresh: tuple[int, ...], admitted: bool
) -> None:
    budget = 98304
    used = budget // 2 - vm_size.memory_mib(4, "M5", budget) * (1 + len(fresh))
    capacity = SimpleNamespace(vm_memory_budget_mib=budget, vm_memory_used_mib=used)
    job = store.Job(UUID(uuid7()), UUID(uuid7()), UUID(uuid7()), rules.TEST, 4, (), None)
    hosted = {"a": place.Hosted((rules.TEST,) * len(fresh), fresh, fresh)}
    reserved = disk.Reserved(work_memory_mib=promised)
    candidates = [SimpleNamespace(device_id="a", capacity=capacity, load=None, reserved=reserved)]
    assert place._admits(job, 50, hosted, {"a": "M5"})(candidates, {}) == (candidates if admitted else [])


def test_at_most_one_device_is_taken_whole(scene: Moves) -> None:
    run_of(scene, vm(12, UNIT), vm(12, OTHER), vm(2, ("test-results", "small")))
    assert placed(scene) == 1  # the small one; each device holds a VM
    for device in (scene.short, scene.room):
        for job in listed(scene, device):
            assert not end(scene, device, job)  # it never started
            assert start(scene, device, job) is not None
            assert end(scene, device, job)
        scene.desk.online(device, {**ROOM, "vm_memory_used_mib": 0})
    assert placed(scene) == 1
    assert sorted(state for _kind, state, _reason in jobs(scene)) == ["done", "placed", "waiting"]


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


def test_refused_vms_without_a_device_cost_one_try(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also after the hold: what found no device once is not tried again for every job of the same kind."""
    run_of(scene, *(vm(4, ("test-results", f"run {number}")) for number in range(4)))
    devices = [UUID(scene.short.id), UUID(scene.room.id)]
    scene.desk.execute("UPDATE hub.measuring_job SET refused = %s, refused_at = %s", devices, scene.now())
    step, tried = place._step, []

    def counted(context: Any, job: store.Job, until: float) -> store.Placement | None:
        tried.append(job.id)
        return step(context, job, until)

    monkeypatch.setattr(place, "_step", counted)
    assert (placed(scene), len(tried)) == (0, 1)
    later(scene, timedelta(seconds=refusal_hold()))
    online(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 90")
    assert (placed(scene), len(tried)) == (0, 2)


def test_one_pass_places_a_bounded_number_and_the_next_one_goes_on(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound holds for the whole pass, also over VMs of two sizes, which `store.waiting` counts apart."""
    monkeypatch.setattr(place, "PER_PASS", 1)
    run_of(scene, vm(4, UNIT), vm(2, OTHER))
    assert [placed(scene), placed(scene), placed(scene)] == [1, 1, 0]


def test_a_lost_vm_is_repeated_for_its_open_rows(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT, OTHER))
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job, "lost", rows=[line(UNIT)])
    assert jobs(scene) == [("test", "waiting", "vm_lost")]
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job)["rows"] == [{"list": "test-results", "entry": "other"}]


def test_a_job_a_stop_holds_is_not_waited_for(scene: Moves) -> None:
    """The stop waits for the placement lock next, which the placement holds."""
    run = run_of(scene, vm(4, UNIT))
    person = UUID(str(scene.desk.scene.writer.id))
    with transaction(scene.context.pool) as connection:
        store.stop(connection, run, person, scene.now(), org_id=UUID(scene.desk.org))
        assert placed(scene) == 0
    assert jobs(scene) == [("test", "unfinished", "stopped")]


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


def test_a_start_between_the_read_and_the_end_of_a_placement_counts(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device starts the VM after the hub read it as not started: it keeps it."""
    run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    later(scene, rules.NOT_STARTED)
    online(scene)
    read, orders = store.watched, []

    def watched(connection: store.Connection) -> list[store.Placed]:
        found = read(connection)
        orders.append(start(scene, device, job))
        return found

    monkeypatch.setattr(store, "watched", watched)
    assert placed(scene) == 0
    assert orders[0] is not None
    assert jobs(scene) == [("test", "placed", None)]


def test_a_vm_belongs_to_the_task_it_was_placed_for(scene: Moves) -> None:
    """The device was chosen among those of that task's workgroup, so another task gets a placement of its own."""
    run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    other = working(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET task_id = %s", other)
    assert start(scene, device, job) is None
    assert jobs(scene) == [("test", "waiting", "no_order")]
    assert placed(scene) == 1
    device, job = host(scene)
    claim = uuid7()
    order = start(scene, device, job, claim)
    assert order["task_id"] == str(other)
    third = working(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET task_id = %s", third)
    assert start(scene, device, job, claim) == order  # its answer was lost; the VM may run already


@pytest.mark.parametrize("key", [AUDIT_LOCK, occupancy.LOCK], ids=["audit", "placement"])
def test_a_held_audit_or_placement_lock_leaves_the_jobs_to_the_next_pass(
    scene: Moves, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, key: int
) -> None:
    monkeypatch.setattr(place, "RETRY_SECONDS", 0.05)
    run_of(scene, vm(4, UNIT))
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (key,))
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


def change(row: tuple[str, str]) -> dict[str, str]:
    was, becomes = (f"{row[1]},{at}".ljust(rules.MAX_LINE_BYTES) for at in (1, 2))
    return {"list": row[0], "entry": row[1], "was": was, "becomes": becomes}


def test_the_largest_reports_and_orders_fit(scene: Moves) -> None:
    """A run of 2,000 rows, as many per VM as one may have, each with the longest line, measured and entered; a
    statement over 100 ms fails every hub test."""
    rows = [("response-times", f"GET /v1/{number}") for number in range(2000)]
    batches = [rows[at : at + rules.MAX_ROWS] for at in range(0, len(rows), rules.MAX_ROWS)]
    run_of(scene, *(store.Planned(rules.TIME, 2, 60, tuple(batch)) for batch in batches))
    for _ in range(len(batches) // 2):
        assert placed(scene) == 2  # one alone on each device
        for device in (scene.short, scene.room):
            [job] = listed(scene, device)
            measured = [(row["list"], row["entry"]) for row in start(scene, device, job)["rows"]]
            assert len(measured) == rules.MAX_ROWS
            assert end(scene, device, job, rows=[line(row, size=rules.MAX_LINE_BYTES) for row in measured])
    left = set(rows)
    while placed(scene):
        for device in (scene.short, scene.room):
            for job in listed(scene, device):
                entered = [
                    (row["list"], row["line"].removeprefix("line of ").rstrip())
                    for row in start(scene, device, job)["results"]
                ]
                assert len(entered) == rules.MAX_ROWS
                assert end(scene, device, job, changes=[change(row) for row in entered])
                left -= set(entered)
    assert not left
    assert scene.desk.rows("SELECT count(*) FROM hub.measuring_row WHERE was IS NOT NULL") == [(2000,)]
