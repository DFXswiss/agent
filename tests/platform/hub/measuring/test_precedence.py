"""CI checks and test runs go before the measuring VMs (`agent_hub.measuring.precedence`, ADR-2852): the devices each
kind of wait holds, that a waiting check is placed first, that the guaranteed share of a run is placed all the same, and
that an urgent renewal goes before the test runs on one device.

The scene of `test_place`: `S` (`scene.short`) runs the main session of the organization's task, `R` (`scene.room`) runs
nothing. Both serve its workgroup, host measuring VMs and announced every placement of the hub."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import vm_size
from agent_hub.billing import credit
from agent_hub.ciplace import store as ciplace
from agent_hub.device.features import RUN_PLACED, WORK_PLACED
from agent_hub.measuring import place, plan, precedence, repositories, rules, settings, store
from agent_hub.pulls import owner
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.ciplace import test_routes as checks
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measuring.test_place import (
    CORE,
    OTHER,
    TIMES,
    UNIT,
    empty,
    end,
    finish,
    further,
    host,
    hosting,
    later,
    line,
    listed,
    of_another,
    online,
    placed,
    run_of,
    start,
    vm,
    vms,
)
from tests.platform.hub.orgs.support import Actor, World, new_id

BOTH = {"S", "R"}
ALL_THE_TIME = timedelta(hours=1)
"""How long a start waits that has to outlast a test which advances the clock."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    scene = hosting(world, fleet)
    scene.desk.execute(
        "UPDATE hub.device SET features = features || %s::text[]", [ciplace.FEATURE, RUN_PLACED, WORK_PLACED]
    )
    return scene


def held(scene: Moves) -> set[str]:
    """The devices that get no measuring VM beyond the guaranteed share now."""
    names = {scene.short.id: "S", scene.room.id: "R"}
    with scene.desk.hub.pool.connection() as connection:
        return {names[device] for device in precedence.held(connection, place.FEATURE, scene.now()).devices}


def session(scene: Moves) -> tuple[str, str]:
    """The main session of the organization's task, on `S`, and the task."""
    [found] = scene.desk.rows(
        "SELECT s.id::text, s.task_id::text FROM hub.session s JOIN hub.measuring_setting m ON m.task_id = s.task_id"
    )
    return found[0], found[1]


def requested(scene: Moves, cpus: int = 2, refused: Iterable[Actor] = (), cancel: str | None = None) -> str:
    """A CI check handed to the hub that has no device yet."""
    ident = new_id()
    scene.desk.execute(
        "INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, order_sealed, state,"
        " created_at, refused, cancel) VALUES (%s, %s, %s, %s, %s, 1, %s, %s, 'requested', %s, %s::uuid[], %s)",
        ident,
        scene.short.id,
        ident.replace("-", ""),
        session(scene)[0],
        scene.desk.wg,
        cpus,
        checks.ORDER,
        scene.now(),
        [device.id for device in refused],
        cancel,
    )
    return ident


def started(scene: Moves, kind: str, **values: Any) -> str:
    """A VM start the session's device asked the hub for and that waits; `values` replaces columns of it."""
    ticket = new_id().replace("-", "")[-16:]
    kept = {
        "session_id": session(scene)[0],
        "caller": scene.short.id,
        "ticket": ticket,
        "cpus": 2,
        "memory_mib": 4096,
        "kind": kind,
        "created_at": scene.now(),
        "expires_at": scene.now() + timedelta(minutes=2),
        "retry_at": scene.now(),
        "reason": "busy",
        "operation_id": new_id() if kind == "run" else None,
        **values,
    }
    scene.desk.execute(
        f"INSERT INTO hub.work_start ({', '.join(kept)}) VALUES ({', '.join(['%s'] * len(kept))})", *kept.values()
    )
    return ticket


def running(scene: Moves, state: str = "executing") -> str:
    """A `test.run` of the session that its device carries out."""
    ident = new_id()
    scene.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'test.run', %s, %s"
        " FROM hub.session WHERE id = %s",
        ident,
        state,
        scene.now(),
        session(scene)[0],
    )
    return ident


def night(scene: Moves) -> list[Actor]:
    """A run of 1,166 rows in 276 VMs under the setting of production, and four invented devices it may use: two that
    hold VMs already and two that hold none, where a VM of 8 cores leaves the free share."""
    devices = [scene.short, scene.room, further(scene), further(scene)]
    scene.desk.execute(
        "UPDATE hub.device SET features = %s::text[]", [place.FEATURE, ciplace.FEATURE, RUN_PLACED, WORK_PLACED]
    )
    empty(scene, *devices[2:])
    scene.desk.execute(
        "UPDATE hub.measuring_setting SET free_percent = 50, device_vms = 2, device_cores = 4, total_vms = 8,"
        " total_cores = 24"
    )
    runs = [
        ("test-results", f"{cores} cores {number}", seconds, cores)
        for cores, count, seconds in ((8, 70, 900.0), (4, 120, 300.0), (2, 70, 200.0))
        for number in range(count)
    ]
    times = [("response-times", f"GET /v1/{number}", None, None) for number in range(906)]
    planned = plan.vms(repositories.Repository(CORE, 60, 13), [*runs, *times])
    assert (len(planned), sum(len(vm.rows) for vm in planned)) == (276, 1166)
    run_of(scene, *planned)
    return devices


def test_a_night_goes_on_while_a_check_and_a_test_run_wait_for_every_device(scene: Moves) -> None:
    """The working day of 2026-12-31: something waited at every pass, so the run of the night got no VM for hours."""
    devices = night(scene)
    requested(scene, cpus=8)
    started(scene, "run", cpus=8, expires_at=scene.now() + ALL_THE_TIME)
    for number in range(1, 6):
        assert (placed(scene), placed(scene)) == (4, 0)  # the share, whatever waits, and never more
        finish(scene, *devices)
        assert scene.desk.rows("SELECT count(*) FROM hub.measuring_job WHERE state = 'done'") == [(4 * number,)]
        assert placed(scene) == 0  # what waits has the devices first
        later(scene, place.FREED)
        online(scene)
        empty(scene, *devices[2:])


def test_a_run_reaches_its_end_while_a_test_run_waits_all_the_time(scene: Moves) -> None:
    run_of(scene, vm(4, UNIT), vm(2, OTHER))
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    for count in (2, 1, 0):  # the two that measure, the one that enters the results, nothing more
        later(scene, place.FREED)
        online(scene)
        assert (held(scene), placed(scene)) == (BOTH, count)
        for device in (scene.short, scene.room):
            for job in listed(scene, device):
                rows = [line((row["list"], row["entry"])) for row in start(scene, device, job)["rows"]]
                assert end(scene, device, job, rows=rows)
    assert scene.desk.rows("SELECT state FROM hub.measuring_run") == [("publishing",)]


def one_host(scene: Moves) -> Actor:
    """Only `R` hosts measuring VMs; the device itself."""
    without = "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s"
    scene.desk.execute(without, place.FEATURE, scene.short.id)
    return scene.room


def after(scene: Moves, by: timedelta) -> int:
    """How many VMs a pass places when this time has passed and both devices are still online with room."""
    later(scene, by)
    online(scene)
    return placed(scene)


def test_the_vms_of_an_awaited_device_leave_it_together(scene: Moves) -> None:
    """A check that needs the whole device waits all the time. The two VMs there end one after the other: none takes the
    place of the first, and after the second the device stays free for `FREED`, so the check can take it."""
    device = one_host(scene)
    run_of(scene, *vms(8, 2))
    assert placed(scene) == 2
    first, second = listed(scene, device)
    assert None not in [start(scene, device, job) for job in (first, second)]
    requested(scene, cpus=vm_size.CLASSES["M6"].cpus[-1])
    assert held(scene) == {"R"}
    assert end(scene, device, first)
    assert placed(scene) == 0
    assert after(scene, timedelta(minutes=5)) == 0  # however long the second one stays
    assert end(scene, device, second)
    assert placed(scene) == 0
    assert after(scene, place.FREED - timedelta(seconds=1)) == 0
    assert after(scene, timedelta(seconds=1)) == 1
    assert (placed(scene), after(scene, place.FREED)) == (0, 0)  # nothing joins it


def test_the_vm_of_another_organization_leaves_an_awaited_device_free_as_well(scene: Moves) -> None:
    device = one_host(scene)
    run_of(scene, *vms(8, 2))
    assert placed(scene) == 2
    found = listed(scene, device)
    assert None not in [start(scene, device, job) for job in found]
    requested(scene)
    of_another(scene)
    assert [end(scene, device, job) for job in found] == [True, True]
    assert placed(scene) == 0
    assert after(scene, place.FREED) == 1


def test_a_vm_that_lived_as_long_as_one_may_leaves_the_device_free_as_well(scene: Moves) -> None:
    device = one_host(scene)
    in_all(scene, 1)
    run_of(scene, *vms(2, 2))
    assert placed(scene) == 1
    [job] = listed(scene, device)
    assert start(scene, device, job) is not None
    later(scene, rules.SILENT - timedelta(seconds=1))
    online(scene)
    assert end(scene, device, job)
    requested(scene)
    assert after(scene, place.FREED - timedelta(seconds=1)) == 0
    assert after(scene, timedelta(seconds=1)) == 1


def test_a_device_nothing_waits_for_is_refilled_at_once(scene: Moves) -> None:
    """Also two at a time, while the VM of a check waits for `S`, which gets one VM of the share and no second one."""
    run_of(scene, *vms(8, 2))
    started(scene, "ci")
    assert (held(scene), placed(scene)) == ({"S"}, 3)
    assert [len(listed(scene, device)) for device in (scene.short, scene.room)] == [1, 2]
    finish(scene, scene.room)
    assert (placed(scene), placed(scene)) == (2, 0)
    assert [len(listed(scene, device)) for device in (scene.short, scene.room)] == [1, 2]


def in_all(scene: Moves, total: int) -> None:
    """The organization may have so many measuring VMs in all, half of them in its guaranteed share."""
    scene.desk.execute("UPDATE hub.measuring_setting SET total_vms = %s", total)


@pytest.mark.parametrize(("total", "share"), [(1, 1), (2, 1), (3, 2), (4, 2)])
def test_half_of_the_vms_in_all_are_placed_while_something_waits(scene: Moves, total: int, share: int) -> None:
    in_all(scene, total)
    run_of(scene, *vms(8, 1))
    ticket = started(scene, "run")
    assert (placed(scene), placed(scene)) == (share, 0)
    scene.desk.execute("UPDATE hub.work_start SET closed_at = %s WHERE ticket = %s", scene.now(), ticket)
    assert (placed(scene), placed(scene)) == (total - share, 0)


def test_the_guaranteed_share_takes_no_room_from_people(scene: Moves) -> None:
    """Each device has 24 of its 32 GiB free: beside a VM of 2 cores (4 GiB) 62.5 % stay free."""
    run_of(scene, *vms(2, 2))
    started(scene, "run")
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 63")
    assert placed(scene) == 0
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 62")
    assert placed(scene) == 2


def test_the_guaranteed_share_measures_endpoints_on_a_quiet_device_alone(scene: Moves) -> None:
    run_of(scene, TIMES)
    started(scene, "run")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOM, load=(90, 90))
    assert placed(scene) == 0
    online(scene)
    assert placed(scene) == 1


def test_nothing_that_waits_holds_nothing(scene: Moves) -> None:
    assert held(scene) == set()


def test_a_check_the_hub_places_holds_every_device_that_could_take_it(scene: Moves) -> None:
    requested(scene, cancel="closed")
    requested(scene, cpus=16)  # no device of their class offers it
    assert held(scene) == set()
    requested(scene, refused=[scene.short])
    assert held(scene) == {"R"}
    requested(scene)
    assert held(scene) == BOTH
    without = "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s"
    scene.desk.execute(without, ciplace.FEATURE, scene.short.id)
    assert held(scene) == {"R"}


def test_a_device_of_another_workgroup_is_not_held(scene: Moves) -> None:
    requested(scene)
    gone = "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s"
    scene.desk.execute(gone, scene.room.id)
    assert held(scene) == {"S"}


def test_a_check_without_room_is_placed_before_the_next_measuring_vm(scene: Moves) -> None:
    """The controller of `S` keeps its check while no device has room, and asks again; the hub knows of it meanwhile.
    The guaranteed share is one VM here."""
    in_all(scene, 2)
    run_of(scene, *vms(2, 1))
    asking = checks.linked(scene)
    client = scene.fleet.client(scene.short)

    def room() -> bool:
        return bool(client.post(checks.BASE + "/room", json={"session_id": asking, "cpus": 2}).json()["room"])

    for device in (scene.short, scene.room):
        scene.desk.online(device, checks.FULL)
    assert room() is False
    online(scene)  # room comes free on both devices
    assert (held(scene), placed(scene), placed(scene)) == (BOTH, 1, 0)
    assert room() is True
    ident = checks.place(scene, asking).json()["id"]
    assert placed(scene) == 0
    assert checks.decided(scene) == 1
    assert checks.poll(scene, ident)["state"] == "placed"
    later(scene, ciplace.WAIT_LEASE)
    online(scene)
    assert held(scene) == set()
    assert placed(scene) == 1


def test_a_check_nobody_asks_for_any_more_is_not_waited_for(scene: Moves) -> None:
    kept = "INSERT INTO hub.ci_wait (source_id, wg_id, cpus, asked_at) VALUES (%s, %s, 16, %s)"
    scene.desk.execute(kept, scene.short.id, scene.desk.wg, scene.now())
    assert held(scene) == {"S"}  # its controller's device; no other one could take it
    later(scene, ciplace.WAIT_LEASE - timedelta(seconds=1))
    assert held(scene) == {"S"}
    later(scene, timedelta(seconds=1))
    assert held(scene) == set()


def test_the_vm_of_a_check_holds_its_own_device_alone(scene: Moves) -> None:
    """Also the guaranteed share leaves it that device while the other one has room."""
    run_of(scene, *vms(2, 2))
    started(scene, "ci")
    assert held(scene) == {"S"}
    assert placed(scene) == 2
    assert [len(listed(scene, device)) for device in (scene.short, scene.room)] == [0, 2]


def test_a_test_run_is_placed_before_the_next_measuring_vm(scene: Moves) -> None:
    """The VMs that run stay; none follows them for `FREED`, and beyond the guaranteed share none until the test run has
    its VM."""
    in_all(scene, 4)
    run_of(scene, *vms(8, 1))
    assert placed(scene) == 4
    ticket = started(scene, "run")
    finish(scene, scene.short, scene.room)
    assert (held(scene), placed(scene)) == (BOTH, 0)
    later(scene, place.FREED)
    online(scene)
    assert (held(scene), placed(scene), placed(scene)) == (BOTH, 2, 0)
    scene.desk.execute("UPDATE hub.work_start SET reason = NULL, target = %s WHERE ticket = %s", scene.room.id, ticket)
    assert (held(scene), placed(scene)) == (set(), 2)


@pytest.mark.parametrize(
    "values",
    [
        {"reason": "ineligible"},  # no device may take it
        {"reason": None},  # placed
        {"vault_items": [UUID(new_id())]},  # goes to an own device alone
        {"cpus": 16},
    ],
)
def test_a_test_run_no_platform_device_waits_for_holds_nothing(scene: Moves, values: dict[str, Any]) -> None:
    started(scene, "run", **values)
    assert held(scene) == set()


@pytest.mark.parametrize("kind", ["run", "ci", "work"])
def test_a_start_that_ended_or_lapsed_holds_nothing(scene: Moves, kind: str) -> None:
    running(scene)
    started(scene, kind, closed_at=scene.now())
    started(scene, kind, expires_at=scene.now())
    assert held(scene) == set()


def test_a_work_vm_waits_first_while_its_session_runs_a_test(scene: Moves) -> None:
    """The device of the session starts the VM of a test run as a work VM, so the two cannot be told apart."""
    ticket = started(scene, "work")
    assert held(scene) == set()
    running(scene, "succeeded")
    assert held(scene) == set()
    running(scene)
    assert held(scene) == BOTH
    scene.desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at) SELECT %s, seq, session_id, task_id, caller, %s, 2, 4096, 30720,"
        " 'accepted', created_at, expires_at FROM hub.work_start WHERE ticket = %s",
        new_id(),
        scene.room.id,
        ticket,
    )
    assert held(scene) == set()


def test_the_test_run_of_an_own_device_holds_no_platform_device(scene: Moves) -> None:
    running(scene)
    started(scene, "work")
    own = "UPDATE hub.device SET kind = 'org', owner_org = %s WHERE id = %s"
    scene.desk.execute(own, scene.desk.org, scene.short.id)
    assert held(scene) == set()


def test_an_organization_without_credit_holds_nothing(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    requested(scene)
    started(scene, "ci")
    asked: list[set[str]] = []

    def exhausted(_connection: Any, orgs: Iterable[Any], _now: Any) -> dict[str, bool]:
        asked.append({str(org) for org in orgs})
        return dict.fromkeys(asked[-1], True)

    monkeypatch.setattr(credit, "exhausted_orgs", exhausted)
    assert held(scene) == set()
    assert asked == [{scene.desk.org}]


SECOND = "invented-org/second"


def renews(scene: Moves, hours: dict[str, int], *, name: str = CORE, cores: int = 2, night: date | None = None) -> UUID:
    """A run the hub started, for a `night` or to renew rows: one VM per row of develop, which is too old in so many
    hours."""
    run = run_of(scene, *(vm(cores, ("test-results", entry)) for entry in hours), name=name)
    now = scene.now()
    scene.desk.execute("UPDATE hub.measuring_run SET started_by = NULL, night = %s WHERE id = %s", night, run)
    scene.desk.execute(
        "INSERT INTO hub.core_list (org_id, repo_id, branch, list, path, seen_sha, seen_at, blob_sha, written_at)"
        " SELECT org_id, repo_id, 'develop', 'test-results', 'docs/test-results.csv', head, %s, head, %s"
        " FROM hub.measuring_run WHERE id = %s",
        now,
        now,
        run,
    )
    for entry, left in hours.items():
        scene.desk.execute(
            "INSERT INTO hub.core_list_row (org_id, repo_id, branch, list, entry, state, at, result)"
            " SELECT org_id, repo_id, 'develop', 'test-results', %s, 'run', %s, 'pass'"
            " FROM hub.measuring_run WHERE id = %s",
            entry,
            now + timedelta(hours=left) - owner.MAX_AGE,
            run,
        )
    return run


def measured(scene: Moves) -> dict[str, str]:
    """The rows whose VMs are placed, each with its device."""
    found = scene.desk.rows(
        "SELECT r.entry, j.device_id::text FROM hub.measuring_job j JOIN hub.measuring_row r ON r.job_id = j.id"
        " WHERE j.state = 'placed'"
    )
    return {row[0]: row[1] for row in found}


def test_an_urgent_renewal_is_placed_next_beside_many_waiting_test_runs(scene: Moves) -> None:
    """Another run has used the guaranteed share, which is one VM here."""
    in_all(scene, 2)
    run_of(scene, *vms(6, 2))
    for _ in range(30):
        started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    assert (held(scene), placed(scene), placed(scene)) == (BOTH, 1, 0)
    renews(scene, {"soon": 5}, name=SECOND)
    assert placed(scene) == 1
    assert "soon" in measured(scene)


def test_urgent_rows_are_placed_in_the_order_they_expire(scene: Moves) -> None:
    """Over two repositories, and without the pause after a VM on a device a test run waits for."""
    device = one_host(scene)
    in_all(scene, 1)
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    renews(scene, {"last": 9, "first": 3})
    renews(scene, {"second": 6}, name=SECOND)
    for entry in ("first", "second", "last"):
        assert placed(scene) == 1
        assert measured(scene) == {entry: device.id}
        finish(scene, device)


def test_an_urgent_renewal_takes_no_second_device_from_the_test_runs(scene: Moves) -> None:
    """A VM of 4 cores is all a device gives here. Without a test run that waits the next one has the other device."""
    in_all(scene, 2)
    ticket = started(scene, "run")
    renews(scene, {"first": 3, "second": 4, "third": 5}, cores=4)
    assert (placed(scene), placed(scene)) == (1, 0)
    assert measured(scene).keys() == {"first"}
    scene.desk.execute("UPDATE hub.work_start SET closed_at = %s WHERE ticket = %s", scene.now(), ticket)
    assert placed(scene) == 1
    assert len(set(measured(scene).values())) == 2


def test_the_vms_of_an_urgent_renewal_share_their_device(scene: Moves) -> None:
    in_all(scene, 2)
    started(scene, "run")
    renews(scene, {"first": 3, "second": 4})
    assert placed(scene) == 2
    found = measured(scene)
    assert found["first"] == found["second"]


@pytest.mark.parametrize(
    ("hours", "night"), [(3, date(2027, 1, 14)), (settings.RENEW_HOURS + 1, None)], ids=["the night", "not soon"]
)
def test_no_other_run_of_the_hub_goes_before_a_test_run(scene: Moves, hours: int, night: date | None) -> None:
    """It has the guaranteed share, one VM here, and comes after every urgent one."""
    in_all(scene, 2)
    started(scene, "run")
    renews(scene, {"one": hours, "other": hours}, night=night)
    assert (placed(scene), placed(scene)) == (1, 0)
    renews(scene, {"soon": 20}, name=SECOND)
    assert placed(scene) == 1
    assert "soon" in measured(scene)


def test_an_urgent_renewal_comes_before_the_night_where_nothing_waits(scene: Moves) -> None:
    in_all(scene, 1)
    renews(scene, {"of the night": 1}, night=date(2027, 1, 14))
    renews(scene, {"soon": 20}, name=SECOND)
    assert placed(scene) == 1
    assert measured(scene).keys() == {"soon"}


def test_an_urgent_renewal_keeps_to_the_limits_of_a_device_and_ends_nothing(scene: Moves) -> None:
    """Beside a VM of 2 cores 62.5 % of the memory stay free, and one measuring VM is all the setting allows at last."""
    started(scene, "run")
    renews(scene, {"soon": 3})
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 63")
    assert placed(scene) == 0
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 62")
    assert placed(scene) == 1
    in_all(scene, 1)
    renews(scene, {"sooner": 1}, name=SECOND)
    assert placed(scene) == 0
    assert measured(scene).keys() == {"soon"}


def test_a_ci_check_goes_before_an_urgent_renewal(scene: Moves) -> None:
    """Also on a device a test run waits for as well."""
    one_host(scene)
    in_all(scene, 2)
    run_of(scene, *vms(1, 2))
    assert placed(scene) == 1  # the guaranteed share
    requested(scene)
    started(scene, "run")
    renews(scene, {"soon": 3}, name=SECOND)
    assert placed(scene) == 0
    scene.desk.execute("UPDATE hub.ci_placement SET cancel = 'closed'")
    assert placed(scene) == 1


def test_an_urgent_renewal_has_the_guaranteed_share_beside_a_ci_check_like_every_run(scene: Moves) -> None:
    """The share, one VM here, is all it gets of a device a check waits for."""
    one_host(scene)
    in_all(scene, 2)
    requested(scene)
    started(scene, "run")
    renews(scene, {"soon": 3, "next": 4})
    assert (placed(scene), placed(scene)) == (1, 0)
    assert measured(scene).keys() == {"soon"}
    scene.desk.execute("UPDATE hub.ci_placement SET cancel = 'closed'")
    assert placed(scene) == 1


def test_a_row_whose_device_drops_out_is_placed_next_on_another_one(scene: Moves) -> None:
    """A VM of 4 cores is all a device gives here, and the test runs wait for both."""
    in_all(scene, 2)
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    renews(scene, {"first": 3, "second": 4}, cores=4)
    assert placed(scene) == 1
    device, job = host(scene)
    other = scene.room if device is scene.short else scene.short
    assert start(scene, device, job) is not None
    later(scene, rules.OFFLINE - timedelta(seconds=1))
    scene.desk.online(other, ROOM)
    assert placed(scene) == 0
    later(scene, timedelta(seconds=1))
    scene.desk.online(other, ROOM)
    assert (placed(scene), placed(scene)) == (1, 0)
    assert measured(scene) == {"first": other.id}


def between(monkeypatch: pytest.MonkeyPatch, happens: Callable[[], None]) -> None:
    """`happens` comes after the next pass has read what waits and before it places a VM."""
    step, waits = place._step, [happens]

    def late(*args: Any) -> store.Placement | None:
        if waits:
            waits.pop()()
        return step(*args)

    monkeypatch.setattr(place, "_step", late)


def test_a_vm_a_pass_beside_it_took_does_not_hide_the_next_one_of_its_run(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hubs read the same VMs. The second one finds the first VM taken and goes on with the next row that is too old,
    not with a later one of another run."""
    in_all(scene, 2)
    renews(scene, {"first": 3, "second": 4})
    renews(scene, {"later": 5}, name=SECOND)

    def beside() -> None:
        with monkeypatch.context() as one:
            one.setattr(place, "PER_PASS", 1)
            assert placed(scene) == 1

    between(monkeypatch, beside)
    assert placed(scene) == 1
    assert measured(scene).keys() == {"first", "second"}


@pytest.mark.parametrize(
    "change", ["UPDATE hub.core_list_row SET at = %s", "UPDATE hub.measuring_setting SET renew_hours = 12"]
)
def test_a_renewal_that_is_not_urgent_any_more_goes_before_no_test_run(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Somebody renewed its row, or an admin shortened the lead time, after the pass had read what waits. Another run has
    used the guaranteed share."""
    one_host(scene)
    in_all(scene, 2)
    run_of(scene, *vms(1, 2))
    assert placed(scene) == 1
    started(scene, "run")
    renews(scene, {"soon": 20}, name=SECOND)
    values = [scene.now()] if "%s" in change else []
    between(monkeypatch, lambda: scene.desk.execute(change, *values))
    assert (placed(scene), placed(scene)) == (0, 0)


def test_the_results_of_an_urgent_renewal_are_entered_before_test_runs(scene: Moves) -> None:
    device = one_host(scene)
    in_all(scene, 1)
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    renews(scene, {"soon": 3})
    assert placed(scene) == 1
    [job] = listed(scene, device)
    assert start(scene, device, job) is not None
    assert end(scene, device, job, rows=[line(("test-results", "soon"))])
    assert placed(scene) == 1  # without the pause
    [job] = listed(scene, device)
    assert start(scene, device, job)["kind"] == rules.ENTER


@pytest.mark.parametrize(("finished", "count"), [((), 1), (("soon",), 0)], ids=["still to measure", "measured"])
def test_a_repeated_vm_is_urgent_only_for_a_row_it_still_has_to_measure(
    scene: Moves, finished: tuple[str, ...], count: int
) -> None:
    """Its other row only came along, and another run has used the guaranteed share, which is one VM here."""
    device = one_host(scene)
    in_all(scene, 2)
    run_of(scene, *vms(1, 2))
    assert placed(scene) == 1
    [other] = listed(scene, device)
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    renews(scene, {"soon": 3, "came along": settings.RENEW_HOURS + 2}, name=SECOND)
    rows = "UPDATE hub.measuring_row SET job_id = (SELECT job_id FROM hub.measuring_row WHERE entry = 'soon')"
    scene.desk.execute(f"{rows} WHERE entry = 'came along'")
    scene.desk.execute(
        "UPDATE hub.measuring_job SET state = 'done', ended_at = %s WHERE state = 'waiting' AND id NOT IN"
        " (SELECT job_id FROM hub.measuring_row)",
        scene.now(),
    )
    assert placed(scene) == 1
    [job] = [one for one in listed(scene, device) if one["job_id"] != other["job_id"]]
    assert start(scene, device, job) is not None
    lines = [line(("test-results", entry)) for entry in finished]
    assert end(scene, device, job, outcome="lost", rows=lines)
    assert (placed(scene), after(scene, place.FREED)) == (count, 0)


def test_the_waits_of_checks_and_of_test_runs_are_told_apart(scene: Moves) -> None:
    started(scene, "run")
    running(scene)
    started(scene, "work")
    with scene.desk.hub.pool.connection() as connection:
        found = precedence.held(connection, place.FEATURE, scene.now())
        assert (len(found.devices), found.runs) == (2, found.devices)
        started(scene, "ci")
        found = precedence.held(connection, place.FEATURE, scene.now())
    assert found.checks == {scene.short.id}
    assert found.runs == {scene.room.id}


@pytest.mark.parametrize(
    ("urgent", "hosts", "devices"),
    [
        (True, "", {"a", "b"}),
        (True, "a", {"a"}),
        (True, "c", set()),  # a CI check waits for it
        (True, "d", set()),  # nothing waits for it
        (True, "ab", set()),
        (False, "", set()),
    ],
)
def test_a_renewal_has_one_device_before_the_test_runs(urgent: bool, hosts: str, devices: set[str]) -> None:
    run, due_at = UUID(new_id()), datetime(2027, 1, 14, tzinfo=UTC) if urgent else None
    job = store.Job(UUID(new_id()), run, UUID(new_id()), rules.TEST, 2, (), None, due_at)
    hosted = {"b": place.Hosted(runs=(UUID(new_id()), None))} | {name: place.Hosted(runs=(run,)) for name in hosts}
    awaited = precedence.Held(frozenset("abc"), frozenset("c"))
    assert place._preferred(job, hosted, awaited) == devices
