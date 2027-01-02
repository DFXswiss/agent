"""The room the hub keeps for the guaranteed share of the measuring VMs (`agent_hub.measuring.share`, ADR-2852): when
and on which devices it holds, every path of a CI check and of a test VM that has to leave it free, and what it never
holds back.

The scene of `test_precedence`: `S` (`scene.short`) runs the main session of the organization's task, `R` (`scene.room`)
runs nothing. Of two devices the hub keeps one. Half of a device's memory stays free, so `ROOM` has just the room for a
measuring VM of 4 cores, and nothing else starts there."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.billing import credit
from agent_hub.capacity import disk, starts
from agent_hub.ciplace import store as ciplace
from agent_hub.device.features import RUN_PLACED, WORK_PLACED
from agent_hub.device.runner_version import KEPT_DISK_VERSION, MINIMUM
from agent_hub.measuring import share
from tests.platform.hub.capacity import test_run_placement as runs
from tests.platform.hub.capacity import test_work_start_placed as works
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.ciplace import test_routes as checks
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measuring.test_place import (
    TIMES,
    further,
    hosting,
    later,
    listed,
    of_another,
    placed,
    run_of,
    running,
    start,
    vms,
)
from tests.platform.hub.measuring.test_precedence import ALL_THE_TIME, one_host, renews, requested, started
from tests.platform.hub.orgs.support import Actor, World, new_id

NIGHT = date(2027, 1, 14)
HALF = 16384
"""The free share of a device of 32 GiB, in MiB."""
OF_TWO, OF_FOUR, OF_EIGHT = 4096, 8192, 16384
"""The memory of a VM of so many cores in MiB."""


def filled(used: int, figures: dict[str, int] = ROOM) -> dict[str, int]:
    """A device whose VMs use `used` MiB of its 32 GiB, with the rest of them as its measured free RAM."""
    return {**figures, "vm_memory_used_mib": used, "memory_free_mib": 32768 - used}


TAKEN = filled(32768, works.ROOMY)
"""A device with disk whose memory is all in use."""


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    scene = hosting(world, fleet)
    ready(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 50")
    return scene


def ready(scene: Moves) -> None:
    """Every device takes every placement of the hub."""
    features = [share.FEATURE, ciplace.FEATURE, RUN_PLACED, WORK_PLACED]
    scene.desk.execute("UPDATE hub.device SET features = %s::text[], runner_version = %s", features, KEPT_DISK_VERSION)


def waiting(scene: Moves, count: int = 1, cores: int = 4) -> UUID:
    """A run of the night whose VMs of this size wait."""
    return renews(scene, {f"{cores} cores {number}": 100 for number in range(count)}, cores=cores, night=NIGHT)


def kept(scene: Moves, waited: timedelta = timedelta()) -> dict[str, int]:
    """The memory a start that has waited so long has to leave free, by device."""
    online = scene.context.config.device_online_seconds
    with scene.desk.hub.pool.connection() as connection:
        found = share.kept(connection, scene.now(), online, since=scene.now() - waited)
    return {device: room.memory_mib for device, room in found.items()}


def paused(scene: Moves, device: Actor) -> None:
    """A person closes the device for new placements."""
    scene.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s,"
        " placement_pause_reason = 'maintenance' WHERE id = %s",
        scene.now(),
        new_id(),
        device.id,
    )


def test_room_is_kept_only_while_a_vm_of_a_night_or_a_renewal_waits(scene: Moves) -> None:
    assert kept(scene) == {}
    by_hand = run_of(scene, *vms(1, 4))
    assert kept(scene) == {}
    for night in (NIGHT, None):
        scene.desk.execute("UPDATE hub.measuring_run SET started_by = NULL, night = %s WHERE id = %s", night, by_hand)
        assert list(kept(scene).values()) == [HALF + OF_FOUR]
    scene.desk.execute("UPDATE hub.measuring_job SET state = 'done', ended_at = %s", scene.now())
    assert kept(scene) == {}


def test_what_waits_is_held_back_for_a_bounded_time(scene: Moves) -> None:
    waiting(scene)
    assert kept(scene, share.WAITED - timedelta(seconds=1)) != {}
    assert kept(scene, share.WAITED) == {}


@pytest.mark.parametrize(
    ("devices", "total", "count"), [(1, 8, 0), (2, 8, 1), (3, 8, 1), (5, 8, 2), (9, 8, 4), (10, 8, 4), (9, 2, 1)]
)
def test_room_is_kept_on_half_of_the_devices_and_for_the_share_at_most(
    scene: Moves, devices: int, total: int, count: int
) -> None:
    """Of devices alike in all; `total` VMs in all, half of them in the share."""
    if devices == 1:
        one_host(scene)
    for _ in range(devices - 2):
        further(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET total_vms = %s", total)
    waiting(scene, 9)
    assert list(kept(scene).values()) == [HALF + OF_FOUR] * count


def test_the_devices_nearest_to_having_the_room_are_kept(scene: Moves) -> None:
    devices = [scene.short, scene.room, further(scene), further(scene)]
    for device, used in zip(devices, (30000, 12000, 31000, 9000), strict=True):
        scene.desk.online(device, {**ROOM, "vm_memory_used_mib": used})
    waiting(scene, 9)
    assert kept(scene).keys() == {devices[1].id, devices[3].id}
    scene.desk.offline(devices[3])
    assert kept(scene).keys() == {devices[1].id}
    paused(scene, devices[1])
    scene.desk.online(devices[3], ROOM)
    assert kept(scene).keys() == {devices[3].id}


def test_a_device_whose_disk_does_not_hold_the_next_vm_does_not_count(scene: Moves) -> None:
    """Neither as room, although all of its memory is free, nor among the devices half of which stay open."""
    devices = [scene.short, scene.room, further(scene), further(scene)]
    for device in devices:
        scene.desk.online(device, TAKEN)
    waiting(scene, 9)
    assert len(kept(scene)) == 2
    scene.desk.online(devices[0], {**works.FULL, "vm_memory_used_mib": 0})
    [found] = kept(scene)
    assert found != devices[0].id
    for device in devices[1:3]:
        scene.desk.online(device, {**works.FULL, "vm_memory_used_mib": 0})
    assert kept(scene) == {}


def test_a_paused_device_does_not_count(scene: Moves) -> None:
    """Neither as room, although it is empty, nor among the devices half of which stay open."""
    devices = [scene.short, scene.room, further(scene), further(scene)]
    for device in devices:
        scene.desk.online(device, TAKEN)
    scene.desk.online(devices[0], {**ROOM, "vm_memory_used_mib": 0})
    waiting(scene, 9)
    assert len(kept(scene)) == 2
    assert devices[0].id in kept(scene)
    paused(scene, devices[0])
    [found] = kept(scene)
    assert found != devices[0].id


def test_the_device_whose_cpu_holds_the_next_vm_comes_first(scene: Moves) -> None:
    """Of two with the memory for it, although the other one has more of it."""
    scene.desk.online(scene.short, {**ROOM, "cpus": 12, "vm_memory_used_mib": 0}, load=(90, 10))
    scene.desk.online(scene.room, {**ROOM, "cpus": 12}, load=(50, 10))
    waiting(scene)
    assert kept(scene).keys() == {scene.room.id}


@pytest.mark.parametrize(
    ("sizes", "least"),
    [
        ((2, 4), HALF + OF_FOUR),  # the largest size a device gives beside others
        ((2, 8), HALF + OF_TWO),
        ((8, 12), HALF + OF_EIGHT),  # the smallest one that is alone on its device
        ((12,), None),  # it takes the whole device, which no free share can hold
    ],
)
def test_the_room_is_that_of_the_next_vm(scene: Moves, sizes: tuple[int, ...], least: int | None) -> None:
    run = run_of(scene, *(one for cores in sizes for one in vms(1, cores)))
    scene.desk.execute("UPDATE hub.measuring_run SET started_by = NULL WHERE id = %s", run)
    assert list(kept(scene).values()) == ([] if least is None else [least])


def test_no_room_is_kept_that_a_device_never_has(scene: Moves) -> None:
    scene.desk.execute("UPDATE hub.measuring_setting SET free_percent = 76")  # beside 24 % no VM of 8 GiB fits
    waiting(scene)
    assert kept(scene) == {}


def test_a_device_that_hosts_a_vm_keeps_the_free_share_alone(scene: Moves) -> None:
    """Until its report shows the VM, the room of that VM as well. The device comes before one with more room."""
    waiting(scene, 9)
    scene.desk.online(scene.short, TAKEN)
    assert placed(scene) == 1
    assert kept(scene) == {scene.room.id: HALF + OF_FOUR}
    [job] = listed(scene, scene.room)
    assert start(scene, scene.room, job) is not None
    later(scene, timedelta(seconds=5))
    scene.desk.online(scene.short, {**ROOM, "vm_memory_used_mib": 0})
    scene.desk.online(scene.room, {**ROOM, "vm_memory_used_mib": HALF})
    assert kept(scene) == {scene.room.id: HALF}


def test_no_further_device_is_kept_once_the_cores_in_all_are_used(scene: Moves) -> None:
    """Ten devices and a share of 5 VMs, of which 18 cores in all allow 4 of 4 cores and one more of 2."""
    for _ in range(8):
        further(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET total_vms = 10, total_cores = 18")
    waiting(scene, 9)
    assert placed(scene) == 4
    hosts = {row[0] for row in scene.desk.rows("SELECT device_id::text FROM hub.measuring_job WHERE state = 'placed'")}
    assert kept(scene).keys() == hosts
    renews(scene, {"2 cores": 100}, name="invented-org/second", cores=2, night=NIGHT)
    found = kept(scene)
    assert [found[device] for device in found.keys() - hosts] == [HALF + OF_TWO]
    scene.desk.execute("UPDATE hub.measuring_setting SET total_cores = 24")
    found = kept(scene)
    assert [found[device] for device in found.keys() - hosts] == [HALF + OF_FOUR]


def test_several_organizations_keep_half_of_the_devices_together(scene: Moves) -> None:
    """Of six devices each hosts a VM of one of two organizations with a share of 2 VMs, and VMs of both wait."""
    for _ in range(4):
        further(scene)
    scene.desk.execute("UPDATE hub.measuring_setting SET total_vms = 3")
    waiting(scene, 9)
    assert placed(scene) == 3
    of_another(scene, total_vms=3)
    assert placed(scene) == 3
    assert len(kept(scene)) == 2  # the other organization waits for nothing
    scene.desk.execute(
        "UPDATE hub.measuring_job SET org_id = (SELECT org_id FROM hub.measuring_setting WHERE org_id <> %s)"
        " WHERE id = (SELECT id FROM hub.measuring_job WHERE state = 'waiting' LIMIT 1)",
        scene.desk.org,
    )
    assert len(kept(scene)) == 3


def test_several_organizations_take_turns_with_the_smallest_part_of_its_share_first() -> None:
    def wish(part: float, counting: str, **rooms: int) -> share._Wish:
        return share._Wish(frozenset(counting), {name: share.Room(mib, "M6", 2) for name, mib in rooms.items()}, part)

    def joined(*wishes: share._Wish) -> dict[str, int]:
        return {device: room.memory_mib for device, room in share._joined(wishes).items()}

    assert joined(wish(0.5, "abcd", a=1, b=1), wish(0.0, "abcd", c=1, d=1)) == {"c": 1, "a": 1}
    assert joined(wish(0.5, "ab", a=1), wish(0.0, "abc", b=1)) == {"b": 1}
    # a device both name is one device, with the larger room
    assert joined(wish(0.0, "abcd", a=1, b=1), wish(0.5, "abcd", a=2, c=1)) == {"a": 2, "b": 1}


def no_credit(_scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credit, "exhausted_orgs", lambda _db, orgs, _now: {str(org): True for org in orgs})


def no_session(scene: Moves, _monkeypatch: pytest.MonkeyPatch) -> None:
    """The task of the setting has none any more."""
    scene.desk.execute(
        "UPDATE hub.session SET task_id = gen_random_uuid()"
        " WHERE task_id IN (SELECT task_id FROM hub.measuring_setting)"
    )


def old_runner(scene: Moves, _monkeypatch: pytest.MonkeyPatch) -> None:
    scene.desk.execute("UPDATE hub.device SET runner_version = %s", MINIMUM - 1)


@pytest.mark.parametrize("missing", [no_credit, no_session, old_runner])
def test_no_room_is_kept_while_no_vm_would_be_placed(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, missing: Callable[[Moves, pytest.MonkeyPatch], None]
) -> None:
    waiting(scene)
    assert len(kept(scene)) == 1
    missing(scene, monkeypatch)
    assert kept(scene) == {}
    assert placed(scene) == 0


def test_room_for_a_vm_that_measures_endpoints_is_kept_only_where_the_load_is_low(scene: Moves) -> None:
    """Of four devices the empty one is the nearest, but its load is high: it does not count until a VM that may go
    there waits, or its load is low."""
    devices = [scene.short, scene.room, further(scene), further(scene)]
    for device in devices[1:]:
        scene.desk.online(device, TAKEN, load=(10, 10))
    empty = {**works.ROOMY, "vm_memory_used_mib": 0}
    scene.desk.online(devices[0], empty, load=(90, 10))
    run = run_of(scene, TIMES)
    scene.desk.execute("UPDATE hub.measuring_run SET started_by = NULL WHERE id = %s", run)
    [found] = kept(scene)
    assert found != devices[0].id
    scene.desk.online(devices[0], empty, load=(10, 10))
    assert devices[0].id in kept(scene)
    for device in devices:
        scene.desk.online(device, empty, load=(90, 10))
    assert kept(scene) == {}
    renews(scene, {"2 cores": 100}, name="invented-org/second", cores=2, night=NIGHT)
    assert len(kept(scene)) == 2


@pytest.mark.parametrize("held", [True, False])
def test_the_share_is_reached_while_checks_and_a_test_run_wait_all_the_time(
    scene: Moves, monkeypatch: pytest.MonkeyPatch, held: bool
) -> None:
    """Eight full devices. In every step one VM of 2 cores ends on each, and as many checks as there are devices want
    its room first. Without the hold no measuring VM ever starts; with it the share runs after six steps, and the other
    half of the devices takes a check each in every step."""
    if not held:
        monkeypatch.setattr(share, "kept", lambda *_args, **_more: {})
    devices = [scene.short, scene.room, *(further(scene) for _ in range(6))]
    ready(scene)
    waiting(scene, 9)
    started(scene, "run", expires_at=scene.now() + ALL_THE_TIME)
    used = {device.id: 32768 for device in devices}
    for _ in range(8):
        later(scene, timedelta(seconds=5))
        for device in devices:
            used[device.id] = max(used[device.id] - OF_TWO, ROOM["vm_memory_used_mib"])
            scene.desk.online(device, filled(used[device.id]))
        for _ in devices:
            requested(scene)
        checks.decided(scene)
        targets = scene.desk.rows("SELECT target_id::text FROM hub.ci_placement WHERE state = 'placed'")
        assert len(targets) == (4 if held else 8)
        for (target,) in targets:
            used[target] += OF_TWO
            [device] = [one for one in devices if one.id == target]
            scene.desk.online(device, filled(used[target]))
        scene.desk.execute("UPDATE hub.ci_placement SET state = 'ended', ended_at = %s", scene.now())
        placed(scene)
    assert running(scene) == ([[4]] * 4 if held else [])


def only(scene: Moves, device: Actor) -> None:
    """Only this device has room for anything; what runs in the scene was placed long ago."""
    for other in (scene.short, scene.room):
        scene.desk.online(other, works.ROOMY if other is device else TAKEN)
    hour = scene.now() - timedelta(hours=1)
    scene.desk.execute("UPDATE hub.session SET placed_at = %s WHERE placed_at > %s", hour, hour)


def session(scene: Moves, device: Actor) -> str:
    """A working session on `S` that carries out a `test.run`, while only `device` has room, for a measuring VM."""
    _task, found = scene.task(state="working")
    runs.operation(scene, found)
    only(scene, device)
    waiting(scene)
    assert kept(scene) == {device.id: HALF + OF_FOUR}
    return found


def waits_for_the_bound(scene: Moves, device: Actor, ask: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """The first answer after `share.WAITED` to a start that asks every minute; until then it waits, a placed run as
    `unplaced` with a reason the backstop never ends (`starts.BOUNDED`)."""
    for _ in range(int(share.WAITED / timedelta(minutes=1))):
        answer = ask()
        assert answer["state"] == "waiting" or answer == {"state": "unplaced", "reason": starts.BUSY}
        later(scene, timedelta(minutes=1))
        only(scene, device)
    return ask()


def test_a_check_leaves_the_kept_room_until_it_has_waited(scene: Moves) -> None:
    only(scene, scene.room)
    waiting(scene)
    ident = requested(scene)
    late = requested(scene)
    created = scene.now() - share.WAITED
    scene.desk.execute("UPDATE hub.ci_placement SET created_at = %s WHERE id = %s", created, late)
    checks.decided(scene)
    found = scene.desk.rows("SELECT id::text, state, reason, target_id::text FROM hub.ci_placement")
    assert {row[0]: row[1:] for row in found} == {
        ident: ("gone", "no_room", None),
        late: ("placed", None, scene.room.id),
    }


def test_the_question_for_room_leaves_the_kept_room(scene: Moves) -> None:
    asking = checks.linked(scene)
    client = scene.fleet.client(scene.short)

    def room() -> bool:
        return bool(client.post(checks.BASE + "/room", json={"session_id": asking, "cpus": 2}).json()["room"])

    only(scene, scene.room)
    assert room() is True
    waiting(scene)
    assert room() is False
    scene.desk.online(scene.room, {**works.ROOMY, "vm_memory_used_mib": 4096})  # room for both
    assert room() is True
    scene.desk.online(scene.room, {**works.ROOMY, "vm_memory_used_mib": 4097})
    assert room() is False


def asks(scene: Moves, asking: str) -> bool:
    """Whether the controller on `S` hears that there is room for its check, while only `R` has some."""
    only(scene, scene.room)
    body = {"session_id": asking, "cpus": 2}
    return bool(scene.fleet.client(scene.short).post(checks.BASE + "/room", json=body).json()["room"])


def waits_since(scene: Moves) -> Any:
    [(since,)] = scene.desk.rows("SELECT since FROM hub.ci_wait_since")
    return since


def old(scene: Moves, asking: str) -> Any:
    """A check has waited at its controller for the bound; since when."""
    assert asks(scene, asking) is False
    since = scene.now() - share.WAITED
    scene.desk.execute("UPDATE hub.ci_wait_since SET since = %s", since)
    return since


def test_a_check_waits_at_its_controller_for_the_bound_at_most(scene: Moves) -> None:
    """The controller asks every 15 seconds and hands its check over after the first yes. Red before: the hub knew no
    age, so the answer stayed no for as long as a measuring VM waited."""
    asking = checks.linked(scene)
    waiting(scene)
    for _ in range(int(share.WAITED / timedelta(seconds=15))):
        assert asks(scene, asking) is False
        later(scene, timedelta(seconds=15))
    assert asks(scene, asking) is True
    answer = checks.placed(scene, asking)
    assert (answer["state"], answer["target_id"]) == ("placed", scene.room.id)
    assert waits_since(scene) is None
    scene.desk.execute("UPDATE hub.ci_placement SET state = 'ended', ended_at = %s", scene.now())
    assert asks(scene, asking) is False  # the next check waits anew
    assert waits_since(scene) == scene.now()


def test_the_wait_at_a_controller_ends_with_its_questions(scene: Moves) -> None:
    asking = checks.linked(scene)
    waiting(scene)
    first = scene.now()
    assert asks(scene, asking) is False
    later(scene, ciplace.WAIT_LEASE - timedelta(seconds=1))
    assert asks(scene, asking) is False
    assert waits_since(scene) == first
    later(scene, ciplace.WAIT_LEASE)
    assert asks(scene, asking) is False
    assert waits_since(scene) == scene.now()


def test_the_checks_a_controller_hands_over_together_have_waited_alike(scene: Moves) -> None:
    asking = checks.linked(scene)
    waiting(scene)
    old(scene, asking)
    idents = [checks.place(scene, asking, ticket).json()["id"] for ticket in (1, 2)]
    checks.decided(scene)
    assert [checks.poll(scene, ident)["state"] for ident in idents] == ["placed", "placed"]
    assert waits_since(scene) is None


def test_a_check_that_got_no_device_has_still_waited(scene: Moves) -> None:
    """Something else took the room between the answer and the placement."""
    asking = checks.linked(scene)
    waiting(scene)
    since = old(scene, asking)
    assert asks(scene, asking) is True
    scene.desk.online(scene.room, TAKEN)
    assert checks.placed(scene, asking)["reason"] == "no_room"
    later(scene, timedelta(seconds=30))
    assert asks(scene, asking) is True
    assert waits_since(scene) == since


@pytest.mark.parametrize(
    ("figures", "load", "room"),
    [
        # a check of 2 cores takes 30 GiB of the room an older runner reports, the measuring VM of 4 cores 60 GiB
        ({disk.ROOM: 90 * works.GIB}, (0, 10), True),
        ({disk.ROOM: 89 * works.GIB}, (0, 10), False),
        # 6 of 12 cores free hold both VMs, fewer do not
        ({"cpus": 12}, (50, 10), True),
        ({"cpus": 12}, (51, 10), False),
    ],
)
def test_the_kept_room_counts_on_what_binds_the_device(
    scene: Moves, figures: dict[str, int], load: tuple[int, int], room: bool
) -> None:
    """Its memory holds both, its disk or its CPU decides; without a measuring VM that waits the check has its room."""
    asking = checks.linked(scene)
    client = scene.fleet.client(scene.short)
    only(scene, scene.room)
    scene.desk.online(scene.room, {**works.ROOMY, "vm_memory_used_mib": 0, **figures}, load=load)
    body = {"session_id": asking, "cpus": 2}
    assert client.post(checks.BASE + "/room", json=body).json()["room"] is True
    waiting(scene)
    assert kept(scene).keys() == {scene.room.id}
    assert client.post(checks.BASE + "/room", json=body).json()["room"] is room


def test_a_placed_test_vm_leaves_the_kept_room_until_it_has_waited(scene: Moves) -> None:
    found = session(scene, scene.room)
    answer = waits_for_the_bound(scene, scene.room, lambda: dict(works.poll(scene, found, scope="run")))
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


def test_a_placed_test_run_leaves_the_kept_room_until_it_has_waited(scene: Moves) -> None:
    found = session(scene, scene.room)
    operation = runs.operation(scene, found)
    answer = waits_for_the_bound(scene, scene.room, lambda: dict(runs.poll(scene, found, operation).json()))
    assert (answer["state"], answer["device_id"]) == ("placed", scene.room.id)


def test_a_test_vm_on_its_own_device_leaves_the_kept_room_until_it_has_waited(scene: Moves) -> None:
    """Its runner names no scope and is never placed; the running `test.run` of the session tells what the VM is for."""
    found = session(scene, scene.short)
    answer = waits_for_the_bound(scene, scene.short, lambda: dict(works.poll(scene, found, scope=None)))
    assert answer == {"state": "grant"}


@pytest.mark.parametrize("scope", ["task", None])
def test_an_ordinary_work_vm_is_never_held_back(scene: Moves, scope: str | None) -> None:
    """Named so by its source, or by a session that runs no test."""
    found = session(scene, scene.short)
    scene.desk.execute("UPDATE hub.operation SET state = 'succeeded'")
    assert works.poll(scene, found, scope=scope)["state"] == ("grant" if scope is None else "placed")


def test_the_vm_of_a_check_or_of_a_measuring_run_is_never_held_back(scene: Moves) -> None:
    """Both ask for their VM on their own device with a start of kind `ci`."""
    asking = checks.linked(scene)
    only(scene, scene.short)
    waiting(scene)
    assert kept(scene) == {scene.short.id: HALF + OF_FOUR}
    body = sized(asking, 1, 2, kind="ci")
    assert scene.fleet.client(scene.short).post(PATH, json=body).json() == {"state": "grant"}
