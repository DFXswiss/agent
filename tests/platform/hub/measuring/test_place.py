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
from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld
from agent_hub.capacity import disk
from agent_hub.centralbuilds.store import refusal_hold
from agent_hub.ciplace import store as ciplace
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device.features import RUN_PLACED
from agent_hub.measuring import place, plan, repositories, rules, settings, store
from agent_hub.scheduler import occupancy
from agent_runner.ci import measuring
from agent_runner.ci.central_build import WITHDRAWN, Built
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.outbox.support import item
from tests.platform.hub.tasks.support import Desk

HEAD = "a" * 40
CORE = "invented-org/core"
UNIT, OTHER = ("test-results", "unit"), ("test-results", "other")
ME, ORGS = ("response-times", "GET /v1/me"), ("response-times", "GET /v1/orgs")
NO_LISTS: list[str] = []


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    return hosting(world, fleet)


def hosting(world: World, fleet: Fleet) -> Moves:
    """The scene with an organization that measures; its setting names no bound, so the defaults hold."""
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
    """`ROOM` has 24 GiB of 32 GiB free: a VM of 2 cores (4 GiB) leaves 62.5 % of the budget, a second one half."""
    run_of(scene, vm(2, UNIT), vm(2, OTHER), vm(2, ("test-results", "third")))
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 63")
    assert placed(scene) == 0
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 62")
    assert placed(scene) == 2
    assert [len(listed(scene, device)) for device in (scene.short, scene.room)] == [1, 1]
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 50")
    assert placed(scene) == 1


def vms(count: int, cores: int, seconds: int = 100) -> list[store.Planned]:
    """VMs of one size; within a run those with more `seconds` are placed first, as no list has their rows."""
    names = (f"{cores} cores {number}" for number in range(count))
    return [store.Planned(rules.TEST, cores, seconds, (("test-results", name),)) for name in names]


def bound(scene: Moves, **bounds: int) -> None:
    """The setting with these bounds; it leaves no memory free, so that the bounds alone decide."""
    for name, value in {"free_percent": 0, **bounds}.items():
        scene.desk.execute(f"UPDATE hub.measuring_setting SET {name} = %s", value)


def running(scene: Moves) -> list[list[int]]:
    """The cores of the measuring VMs on each device that has one, the most first."""
    kept = "SELECT array_agg(cores ORDER BY cores) FROM hub.measuring_job WHERE state = 'placed' GROUP BY device_id"
    return sorted((list(cores) for (cores,) in scene.desk.rows(kept)), reverse=True)


def finish(scene: Moves, *devices: Actor) -> None:
    """The devices start their measuring VMs and report their ends."""
    for device in devices:
        for job in listed(scene, device):
            assert start(scene, device, job) is not None
            assert end(scene, device, job)


@pytest.mark.parametrize(
    ("bounds", "cores", "there"),
    [
        ({}, 1, [1, 1]),
        ({}, 2, [2, 2]),
        ({}, 4, [4]),
        ({"device_vms": 1}, 1, [1]),
        ({"device_vms": 3, "device_cores": 5}, 1, [1, 1, 1]),
        ({"device_vms": 3, "device_cores": 5}, 2, [2, 2]),
    ],
)
def test_one_device_holds_a_bounded_number_of_measuring_vms_and_cores(
    scene: Moves, bounds: dict[str, int], cores: int, there: list[int]
) -> None:
    bound(scene, **bounds)
    run_of(scene, *vms(9, cores))
    assert placed(scene) == 2 * len(there)
    assert running(scene) == [there, there]
    assert placed(scene) == 0
    finish(scene, scene.room)
    assert placed(scene) == len(there)  # only what ended makes room
    assert running(scene) == [there, there]


@pytest.mark.parametrize(
    ("bounds", "cores", "count"),
    [({"total_vms": 3}, 1, 3), ({"total_vms": 1}, 4, 1)],
)
def test_an_organization_has_a_bounded_number_of_measuring_vms_in_all(
    scene: Moves, bounds: dict[str, int], cores: int, count: int
) -> None:
    """The two devices alone would take four VMs of 1 core and two of 4."""
    bound(scene, **bounds)
    run_of(scene, *vms(8, cores))
    assert (placed(scene), placed(scene)) == (count, 0)
    finish(scene, scene.short, scene.room)
    assert (placed(scene), placed(scene)) == (count, 0)


@pytest.mark.parametrize(("total", "small"), [(16, 0), (17, 1), (18, 2)])
def test_an_organization_has_a_bounded_number_of_cores_in_all(scene: Moves, total: int, small: int) -> None:
    """Two VMs of 8 cores on two devices; the third one alone would take two small ones."""
    bound(scene, total_cores=total)
    third = further(scene)
    serves(scene, scene.short, scene.room, third)
    run_of(scene, *vms(2, 8, seconds=300), *vms(3, 1))
    assert (placed(scene), placed(scene)) == (2 + small, 0)
    assert running(scene) == [[8], [8], *([[1] * small] if small else [])]


@pytest.mark.parametrize(("total", "reached"), [(4, True), (7, True), (8, False)])
def test_the_only_vm_of_an_organization_has_no_more_cores_than_it_may_use(total: int, reached: bool) -> None:
    job = store.Job(UUID(uuid7()), UUID(uuid7()), UUID(uuid7()), rules.TEST, 8, (), None)
    assert place._reached(job, settings.Bounds(total_cores=total), {}) is reached


def test_every_vm_a_run_can_need_fits_the_least_cores_in_all(scene: Moves) -> None:
    """So no setting leaves a row unmeasured for ever."""
    planned = plan.vms(repositories.Repository(CORE, 1, 5), [("test-results", "unit", 60, 64)])
    assert [vm.cores for vm in planned] == [settings.LEAST_TOTAL_CORES]
    with pytest.raises(psycopg.errors.CheckViolation):
        bound(scene, total_cores=settings.LEAST_TOTAL_CORES - 1)
    bound(scene, total_cores=settings.LEAST_TOTAL_CORES)


def test_the_vms_of_another_organization_count_on_the_device_alone(scene: Moves) -> None:
    bound(scene, total_vms=2)
    run_of(scene, *vms(6, 1))
    assert (placed(scene), placed(scene)) == (2, 0)
    another = "UPDATE hub.measuring_job SET org_id = gen_random_uuid() WHERE state = 'placed'"
    scene.desk.execute(another)
    assert (placed(scene), placed(scene)) == (2, 0)
    scene.desk.execute(another)
    assert placed(scene) == 0  # none is its own, but both devices are full
    assert running(scene) == [[1, 1], [1, 1]]


def given(scene: Moves, *runs: UUID) -> list[int]:
    """How many placements each of these runs had."""
    kept = "SELECT run_id, sum(attempts)::integer FROM hub.measuring_job GROUP BY run_id"
    counted = dict(scene.desk.rows(kept))
    return [counted[run] for run in runs]


def test_the_repositories_take_turns(scene: Moves) -> None:
    """Within one pass and over the passes: the longer VMs of the first leave the second as many as the first has."""
    bound(scene, total_vms=2)
    runs = (run_of(scene, *vms(9, 1, seconds=900)), run_of(scene, *vms(3, 1), name="invented-org/second"))
    for turn in range(1, 4):
        online(scene)
        assert (placed(scene), given(scene, *runs)) == (2, [turn, turn])
        finish(scene, scene.short, scene.room)
        later(scene, timedelta(hours=1))
    online(scene)
    assert (placed(scene), given(scene, *runs)) == (2, [5, 3])  # alone it has every turn


def test_a_repository_without_a_device_leaves_its_turn(scene: Moves) -> None:
    """Its large VMs find none: the other repository has all that is there, and the first is next once one is free."""
    bound(scene, total_vms=2, device_cores=2)
    large = run_of(scene, *vms(3, 2, seconds=900))
    refused = [UUID(scene.short.id), UUID(scene.room.id)]
    scene.desk.execute("UPDATE hub.measuring_job SET refused = %s, refused_at = %s", refused, scene.now())
    small = run_of(scene, *vms(6, 1), name="invented-org/second")
    assert (placed(scene), given(scene, large, small)) == (2, [0, 2])
    finish(scene, scene.short, scene.room)
    later(scene, timedelta(seconds=refusal_hold()))
    online(scene)
    assert (placed(scene), given(scene, large, small)) == (2, [1, 3])


def of_another(scene: Moves, **bounds: int) -> None:
    """The placed VMs belong to another organization, whose setting has these bounds."""
    org = uuid7()
    scene.desk.execute("UPDATE hub.measuring_job SET org_id = %s WHERE state = 'placed'", org)
    scene.desk.execute(
        "INSERT INTO hub.measuring_setting (org_id, task_id, free_percent, set_by, set_at)"
        " SELECT %s, task_id, 0, set_by, set_at FROM hub.measuring_setting",
        org,
    )
    for name, value in bounds.items():
        scene.desk.execute(f"UPDATE hub.measuring_setting SET {name} = %s WHERE org_id = %s", value, org)


def test_a_vm_is_large_by_the_setting_of_its_own_organization(scene: Moves) -> None:
    """Nothing joins the two of 4 cores, which would leave room by the setting of the one that comes, and beside them no
    third large VM runs."""
    bound(scene, device_cores=6)
    serves(scene, scene.short, scene.room, further(scene), further(scene))
    run_of(scene, *vms(2, 4))
    assert (placed(scene), running(scene)) == (2, [[4], [4]])
    of_another(scene, device_cores=2)
    run_of(scene, *vms(1, 8, seconds=300), *vms(6, 1), name="invented-org/second")
    assert (placed(scene), placed(scene)) == (4, 0)
    assert running(scene) == [[4], [4], [1, 1], [1, 1]]


@pytest.mark.parametrize(
    ("bounds", "there"),
    [({}, [1, 1, 1, 1]), ({"device_vms": 2}, [1, 1]), ({"device_cores": 3}, [1, 1, 1])],
)
def test_a_device_gives_what_the_strictest_of_its_organizations_allows(
    scene: Moves, bounds: dict[str, int], there: list[int]
) -> None:
    loose = {"device_vms": 4, "device_cores": 6}
    bound(scene, **loose)
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s", place.FEATURE, scene.short.id
    )
    run_of(scene, *vms(1, 1))
    assert placed(scene) == 1
    of_another(scene, **{**loose, **bounds})
    run_of(scene, *vms(5, 1), name="invented-org/second")
    assert (placed(scene), placed(scene)) == (len(there) - 1, 0)
    assert running(scene) == [there]


def test_a_placement_reads_the_setting_under_its_lock(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """One that was written until then holds, here one that leaves the VM no memory."""
    bound(scene)
    tried = occupancy.tried

    def written_first(connection: store.Connection) -> None:
        tried(connection)
        bound(scene, free_percent=90)

    monkeypatch.setattr(occupancy, "tried", written_first)
    run_of(scene, *vms(1, 1))
    assert placed(scene) == 0


def test_a_run_past_its_last_limit_places_nothing_and_ends(scene: Moves) -> None:
    """The hub was down: a result waits to be entered, a VM still waits to measure, and both limits have passed."""
    run_of(scene, vm(4, UNIT), vm(2, OTHER))
    bound(scene, total_vms=1)
    assert placed(scene) == 1
    device, job = host(scene)
    assert start(scene, device, job) is not None
    assert end(scene, device, job, rows=[line(UNIT), line(OTHER)])
    later(scene, rules.ENTERED_WITHIN)
    online(scene)
    assert [placed(scene) for _ in range(3)] == [0, 0, 0]
    assert sorted(jobs(scene)) == [
        ("enter", "unfinished", rules.TOO_LATE),
        ("test", "done", None),
        ("test", "unfinished", rules.TOO_LATE),
    ]
    assert scene.desk.rows("SELECT state, reason FROM hub.measuring_run") == [("failed", "enter_unfinished")]


def until_the_limit(scene: Moves, left: timedelta = timedelta(seconds=1)) -> None:
    """The run began so long ago that this is left until its last limit; both devices are online, and its VM waits since
    now, so that the shorter limit without a device (`rules.NO_ROOM`) is far."""
    later(scene, rules.MEASURED_WITHIN - left)
    online(scene)
    scene.desk.execute("UPDATE hub.measuring_job SET waits_since = %s", scene.now())


def test_a_run_that_passes_its_last_limit_while_the_placements_are_watched_ends_in_the_same_pass(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_of(scene, vm(4, UNIT))
    until_the_limit(scene)
    watch = place._watch

    def slow(*said: Any) -> set[UUID]:
        told = watch(*said)
        later(scene, timedelta(seconds=1))
        return told

    monkeypatch.setattr(place, "_watch", slow)
    assert placed(scene) == 0
    assert jobs(scene) == [("test", "unfinished", rules.TOO_LATE)]


@pytest.mark.parametrize("late", [True, False])
def test_a_run_that_passes_its_last_limit_while_a_lock_is_held_gets_no_vm(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    run_of(scene, vm(4, UNIT))
    until_the_limit(scene, timedelta(seconds=1 if late else 2))
    tried, tries = occupancy.tried, []

    def held_once(connection: store.Connection) -> None:
        tries.append(scene.now())
        if len(tries) == 1:
            later(scene, timedelta(seconds=1))
            raise AuditHeld
        tried(connection)

    monkeypatch.setattr(occupancy, "tried", held_once)
    assert placed(scene) == (0 if late else 1)
    assert len(tries) == 2
    if late:
        assert jobs(scene) == [("test", "waiting", None)]
        assert placed(scene) == 0
        assert jobs(scene) == [("test", "unfinished", rules.TOO_LATE)]


@pytest.mark.parametrize("late", [True, False])
def test_a_vm_given_back_after_the_last_limit_is_not_placed_again(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    """The device refuses it after the pass ended what was late and before it reads what waits."""
    run_of(scene, vm(4, UNIT))
    until_the_limit(scene, timedelta(seconds=1 if late else 2))
    assert placed(scene) == 1
    device, job = host(scene)
    later(scene, timedelta(seconds=1))
    read = store.waiting

    def refused_first(*said: Any) -> list[store.Job]:
        assert end(scene, device, job, "refused", reason="no_capacity")
        return read(*said)

    with monkeypatch.context() as patched:
        patched.setattr(store, "waiting", refused_first)
        assert placed(scene) == (0 if late else 1)
    if late:
        assert jobs(scene) == [("test", "waiting", "no_capacity")]
        assert placed(scene) == 0
        assert jobs(scene) == [("test", "unfinished", rules.TOO_LATE)]


def serves(scene: Moves, *devices: Actor) -> None:
    """These devices take the CI checks and the test runs the hub places."""
    scene.desk.execute(
        "UPDATE hub.device SET features = features || %s::text[] WHERE id = ANY(%s::uuid[])",
        [ciplace.FEATURE, RUN_PLACED],
        [device.id for device in devices],
    )


def further(scene: Moves) -> Actor:
    """One more device of the platform, like the two of the scene."""
    device = scene.device()
    scene.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6', features = ARRAY[%s]::text[]"
        " WHERE id = %s",
        place.FEATURE,
        device.id,
    )
    return device


def empty(scene: Moves, *devices: Actor) -> None:
    """The devices hold no VM, so that one may be taken whole."""
    for device in devices:
        scene.desk.online(device, {**ROOM, "vm_memory_used_mib": 0})


def test_a_vm_with_more_cores_than_a_device_may_give_is_alone_on_its_device(scene: Moves) -> None:
    bound(scene)
    serves(scene, scene.short, scene.room)
    run_of(scene, *vms(2, 8, seconds=300), *vms(3, 1))
    assert placed(scene) == 3
    assert running(scene) == [[8], [1, 1]]  # nothing joins it, and a second one would leave the CI no device
    [large] = [device for device in (scene.short, scene.room) if len(listed(scene, device)) == 1]
    finish(scene, large)
    assert placed(scene) == 1
    assert running(scene) == [[8], [1, 1]]


@pytest.mark.parametrize(("more", "for_the_ci", "large"), [(1, 1, 2), (1, 0, 1), (2, 2, 2)])
def test_large_vms_run_on_two_devices_while_another_one_stays_for_the_ci(
    scene: Moves, more: int, for_the_ci: int, large: int
) -> None:
    """`for_the_ci` of the further devices take CI checks; the bound of all cores alone would let three VMs run."""
    bound(scene)
    devices = [further(scene) for _ in range(more)]
    serves(scene, *devices[:for_the_ci])
    if for_the_ci:
        serves(scene, scene.short, scene.room)
    run_of(scene, *vms(4, 8))
    assert (placed(scene), placed(scene)) == (large, 0)
    assert running(scene) == [[8]] * large
    finish(scene, scene.short, scene.room, *devices)
    assert (placed(scene), placed(scene)) == (large, 0)


def test_the_only_device_of_the_ci_is_never_taken_whole(scene: Moves) -> None:
    """While the other one is offline, a large VM that leaves a part of the device still runs there."""
    bound(scene)
    serves(scene, scene.short, scene.room)
    empty(scene, scene.short, scene.room)
    scene.desk.offline(scene.short)
    run_of(scene, *vms(1, 12, seconds=300), *vms(1, 8))
    assert (placed(scene), running(scene)) == (1, [[8]])
    finish(scene, scene.room)
    assert placed(scene) == 0
    empty(scene, scene.short, scene.room)
    assert (placed(scene), running(scene)) == (1, [[12]])


def test_a_device_that_takes_no_ci_check_does_not_stay_for_the_ci(scene: Moves) -> None:
    bound(scene)
    empty(scene, scene.short, scene.room)
    run_of(scene, *vms(1, 12))
    assert placed(scene) == 0
    serves(scene, scene.short)
    assert placed(scene) == 1
    assert host(scene)[0] is scene.room


def test_a_run_goes_on_by_day_under_the_same_bounds(scene: Moves) -> None:
    """Every three hours for fifteen hours, as from 02:00 over the end of the night at 05:00 to 17:00: no hour lets the
    run grow, and its waiting VMs wait on until its last limit (`rules.MEASURED_WITHIN`)."""
    run_of(scene, *vms(60, 1))
    for _ in range(6):
        online(scene)
        assert placed(scene) == 4
        assert running(scene) == [[1, 1], [1, 1]]
        finish(scene, scene.short, scene.room)
        later(scene, timedelta(hours=3))
    assert scene.desk.rows("SELECT state, count(*) FROM hub.measuring_job GROUP BY state ORDER BY state") == [
        ("done", 24),
        ("waiting", 36),
    ]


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
    setting = settings.Setting(UUID(uuid7()), free)
    admits = place._admits(job, setting, {}, {"a": size[1]}, frozenset({"another"}))
    assert admits(candidates, {}) == (candidates if admitted else [])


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
    bounds, count = settings.Bounds(device_cores=8), len(fresh)
    hosted = {"a": place.Hosted((rules.TEST,) * count, fresh, fresh, (job.org_id,) * count, (bounds,) * count)}
    reserved = disk.Reserved(work_memory_mib=promised)
    candidates = [SimpleNamespace(device_id="a", capacity=capacity, load=None, reserved=reserved)]
    setting = settings.Setting(UUID(uuid7()), 50, bounds)
    admits = place._admits(job, setting, hosted, {"a": "M5"}, frozenset())
    assert admits(candidates, {}) == (candidates if admitted else [])


def test_at_most_one_device_is_taken_whole(scene: Moves) -> None:
    """Although a third one stays for the CI."""
    devices = scene.short, scene.room, further(scene)
    serves(scene, *devices)
    run_of(scene, vm(12, UNIT), vm(12, OTHER), vm(2, ("test-results", "small")))
    assert placed(scene) == 1  # the small one; each device holds a VM
    for device in devices:
        for job in listed(scene, device):
            assert not end(scene, device, job)  # it never started
            assert start(scene, device, job) is not None
            assert end(scene, device, job)
    empty(scene, *devices)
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
    lost, (device, job) = device, host(scene)
    assert device is not lost  # it may still run the first VM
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


def stop(scene: Moves, run: UUID) -> None:
    """Stop a run by hand while a device holds a VM of it."""
    person, org = UUID(str(scene.desk.scene.writer.id)), UUID(scene.desk.org)
    assert written(scene, lambda connection: store.stop(connection, run, person, scene.now(), org_id=org))


def stopped(scene: Moves) -> tuple[Actor, dict[str, Any], Any]:
    """A run whose only VM its device started, stopped by hand: the device, the job and the order of its VM."""
    run = run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    device, job = host(scene)
    order = start(scene, device, job)
    stop(scene, run)
    return device, job, order


def deleted(scene: Moves, device: Actor, job: dict[str, Any], order: Any, number: int) -> None:
    """The audit row the device writes after it deleted the VM of this placement of the job, as the runner makes it."""
    row = measuring.job_item((job["job_id"], number), order, Built("failed", reason=WITHDRAWN), 1)
    [(_seq, status, _error)] = scene.outbox.statuses(
        item(scene.outbox.position(device) + 1, "audit", row), device=device
    )
    assert status == "ok"


def test_a_vm_the_hub_gave_up_counts_until_its_device_has_ended_it(scene: Moves) -> None:
    bound(scene)
    device, job, order = stopped(scene)
    run_of(scene, *vms(2, 4), name="invented-org/second")
    assert (placed(scene), placed(scene)) == (1, 0)
    assert host(scene)[0] is not device
    deleted(scene, device, job, order, job["placement"] + 1)  # the end of another placement says nothing of this one
    assert placed(scene) == 0
    deleted(scene, device, job, order, job["placement"])
    assert placed(scene) == 1
    assert running(scene) == [[4], [4]]


def test_every_vm_of_a_job_the_hub_gave_up_counts_until_its_own_end(scene: Moves) -> None:
    """The first device went offline with its VM, and a stop took the repetition from the second one."""
    bound(scene)
    run = run_of(scene, vm(4, UNIT))
    assert placed(scene) == 1
    first, job = host(scene)
    order = start(scene, first, job)
    later(scene, rules.OFFLINE)
    assert placed(scene) == 0
    assert jobs(scene) == [("test", "waiting", "device_lost")]
    online(scene)
    assert placed(scene) == 1
    second, again = host(scene)
    assert second is not first
    assert start(scene, second, again) is not None
    stop(scene, run)
    run_of(scene, *vms(2, 4), name="invented-org/second")
    assert placed(scene) == 0  # each device may still run one
    deleted(scene, first, job, order, job["placement"])
    assert (placed(scene), placed(scene)) == (1, 0)
    assert host(scene)[0] is first
    deleted(scene, second, again, order, again["placement"])
    assert placed(scene) == 1
    assert running(scene) == [[4], [4]]


def test_a_vm_the_hub_gave_up_counts_in_all_and_no_longer_than_a_vm_lives(scene: Moves) -> None:
    """Its device may never say that it ended: a runner that restarts loses the VM without a word."""
    bound(scene, total_vms=1)
    stopped(scene)
    run_of(scene, *vms(1, 1), name="invented-org/second")
    assert placed(scene) == 0
    later(scene, rules.SILENT - timedelta(seconds=1))
    online(scene)
    assert placed(scene) == 0
    later(scene, timedelta(seconds=1))
    assert placed(scene) == 1


def change(row: tuple[str, str]) -> dict[str, str]:
    was, becomes = (f"{row[1]},{at}".ljust(rules.MAX_LINE_BYTES) for at in (1, 2))
    return {"list": row[0], "entry": row[1], "was": was, "becomes": becomes}


def test_the_largest_reports_and_orders_fit(scene: Moves) -> None:
    """A run of 2,000 rows, as many per VM as one may have, each with the longest line, measured and entered; a
    statement over the maximum fails every hub test."""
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
