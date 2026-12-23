"""U-HUB-images, the job and the reads against the scheduler's real scene (ADR-2020 D-2020-8, ML-05;
`agent_hub.images.store`, `tests/platform/hub/images/support.py` `Placing`): two eligible build devices of a
workgroup and a certified, online central executor that serves images; doubles only at the outer boundary (the clock).

- `place_pass` ranks, claims and writes a build; it leaves out a device that refused the build, ends a build whose task
  is gone, places nothing without a ranked device, leaves a build a report holds to the next pass, and ends at once
  while another pass holds the pass lock (None) or the placement lock is held (0).
- Its admission: what the live builds hold counts in every pass, also without a new heartbeat; a device whose class
  offers no VM of the build's size, or whose RAM by the class table is short, takes none; no device and no executor
  gets more than `store.DEVICE_BUILDS` live builds, and the executors are taken by their fewest live builds. A device
  without measured disk figures (none, or only the legacy room) takes none; the disk promised to a build counts whole
  until it started, also over several measured heartbeats, and then until a measurement after its start holds it.
- Its fairness: a build behind two that cannot be placed is placed in the next pass.
- `run_pass` sends back a build whose executor ended (`executor_lost`) or that is overdue - a built one only after the
  time of its upload too -, ends a live build whose task is gone, leaves a build a report holds to the next pass, and
  queues the launcher's delete of a retired image a launcher still reports - also one older than the newest retired
  ones -, except on a device whose queue is busy or full or that is no platform device, whose turn comes round again;
  an unchanged report gives one delete, done or expired, and only a report measured later another; a page of reports
  without a retired image moves the cursor. A build not started on a device below the minimum runner version or
  without `vm.image_build` is in no read of it and placed anew; a started one runs on.
- The executors: more than `store.EXECUTORS_MAX` are cut with a warning; one serves until its verification is older
  than `store.FRESH_S`, in the reads, the placement and a `stored` report alike.
- The job logs a pass whose placement found the pass lock held by another transaction.
- A start order names the current image with its address only while its executor serves images; a decertified
  executor's image has no address in the reads either, and an address beyond the contracts' bound counts as none.
- A build whose task is gone is in no device's read.
- While the switch is on, a live build counts as a work unit on its device in the scheduler's occupancy (ADR-1452),
  by its own statement over the partial index whose predicate names exactly the live states; off, nothing of it runs.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import agent_hub.db
from agent_hub.capacity import disk
from agent_hub.central import buildrule
from agent_hub.central import store as central_store
from agent_hub.crypto.ids import uuid7
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.features import LOCAL, Switches
from agent_hub.images import states, store
from agent_hub.launcher.models import ADDRESS_MAX
from agent_hub.scheduler import diskroom, occupancy
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.images.support import (
    CHANNEL,
    CHANNEL_ROW,
    COMMIT,
    IMAGES,
    LISTING,
    MEASURED,
    OTHER_COMMIT,
    OTHER_SHA,
    SHA,
    SIZE,
    TASK,
    ZERO,
    Placing,
    verify,
)
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import CAPACITY

MIGRATION = Path(agent_hub.db.__file__).parent / "migrations" / "20261223114500_vm_images.sql"
LAUNCHER_REPORT = (
    "INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances, images,"
    " capacity, health, running) VALUES (%s, %s, %s, '1.0.0', 60, '[]'::jsonb, %s::jsonb, '{}'::jsonb, '{}'::jsonb,"
    " '[]'::jsonb) ON CONFLICT (device_id) DO UPDATE SET received_at = EXCLUDED.received_at,"
    " measured_at = EXCLUDED.measured_at, images = EXCLUDED.images RETURNING device_id"
)
BUILD_ROW = (
    "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
    " device_id, executor_id, placements, created_at, placed_at, ordinal) VALUES (%s, 'golden', %s, %s, %s, 3600,"
    " 17179869184, %s, %s, %s, %s, %s, %s,"
    " (SELECT coalesce(max(ordinal), 0) + 1 FROM hub.vm_image_build WHERE kind = 'golden')) RETURNING id"
)


@pytest.fixture(autouse=True)
def _rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test's look for retired images begins at the first device (`store._ROTATION`, kept in the process)."""
    monkeypatch.setitem(store._ROTATION, "after", ZERO)


def _placed(placing: Placing, commit: str = COMMIT) -> str:
    build_id = str(placing.order(commit=commit)["build"]["id"])
    assert placing.place() == 1
    return build_id


def _row(
    placing: Placing,
    state: str,
    *,
    task: object = None,
    cpus: int = 4,
    device: str | None = None,
    executor: str | None = None,
    created: Any = None,
) -> str:
    """A build row of `state` as the store writes it (a live one placed on `device` with `executor`); its ID."""
    build_id, now = uuid7(), placing.hub.clock()
    live = state in states.LIVE
    placing.world.rows(
        BUILD_ROW,
        build_id,
        (uuid.uuid4().hex + uuid.uuid4().hex)[:40],
        str(task or placing.task),
        cpus,
        state,
        device,
        executor,
        1 if live else 0,
        created or now,
        now if live else None,
    )
    return build_id


def _held(placing: Placing, sql: str, *params: Any) -> Any:
    """A context of another transaction that holds what `sql` locks until it ends."""

    class Held:
        def __enter__(self) -> None:
            self.connection = placing.hub.pool.getconn()
            self.connection.execute(sql, params)

        def __exit__(self, *_: object) -> None:
            self.connection.rollback()
            placing.hub.pool.putconn(self.connection)

    return Held()


def _retired(placing: Placing) -> str:
    """Three images of a kind published one after the other: the oldest is retired; its SHA-256."""
    shas = ["1" * 64, "2" * 64, "3" * 64]
    for index, sha256 in enumerate(shas):
        placing.publish(commit=str(index + 4) * 40, sha256=sha256)
        placing.hub.clock.advance(1)
    assert placing.world.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(shas[0],)]
    return shas[0]


def _report(placing: Placing, device: str, *sha256: str) -> None:
    images = ", ".join(f'{{"sha256": "{digest}", "size_bytes": {SIZE}}}' for digest in sha256)
    now = placing.hub.clock()
    placing.world.rows(LAUNCHER_REPORT, device, now, now, f"[{images}]")


def _deletes(placing: Placing, device: str) -> list[tuple[Any, ...]]:
    return placing.world.rows(
        "SELECT spec ->> 'image_sha256' FROM hub.launcher_order WHERE device_id = %s AND kind = 'delete'", device
    )


def _other_executor(placing: Placing, channel: str = CHANNEL) -> Actor:
    """A second certified central executor that serves images on `channel`."""
    executor: Actor = placing.central.fleet.platform_device()[0]
    post(placing.central, certificate(placing.central, executor))
    features(placing.central, executor, store.EXECUTOR_FEATURE)
    online(placing.central, executor)
    placing.world.rows(CHANNEL_ROW, executor.id, channel, placing.hub.clock())
    return executor


def _other_task(placing: Placing) -> uuid.UUID:
    """A task of a workgroup that has no device: its builds cannot be placed."""
    task, org, now = uuid.UUID(uuid7()), uuid7(), placing.hub.clock()
    placing.world.rows(TASK + " RETURNING id", task, org, org, org, now, now, now)
    return task


def _checked(placing: Placing, build_id: str) -> bool:
    found = placing.world.rows("SELECT checked_at IS NOT NULL FROM hub.vm_image_build WHERE id = %s", build_id)
    return bool(found[0][0])


# --- place_pass ----------------------------------------------------------------------------------------------------


def test_the_placement_ranks_claims_and_writes_a_build(placing: Placing) -> None:
    build_id = placing.order()["build"]["id"]
    assert placing.place() == 1
    state, reason, device, executor, placements = placing.row(build_id)
    assert (state, reason, executor, placements) == ("placed", None, placing.executor.id, 1)
    assert device in {actor.id for actor in placing.devices}
    assert placing.place() == 0  # nothing waits any more


def test_the_placement_leaves_out_a_device_that_refused_the_build(placing: Placing) -> None:
    build_id = placing.order()["build"]["id"]
    first, second = placing.devices
    placing.world.rows(
        "UPDATE hub.vm_image_build SET reason = 'refused', device_id = %s, placements = 1 WHERE id = %s RETURNING id",
        first.id,
        build_id,
    )
    assert placing.place() == 1
    assert placing.row(build_id)[2] == second.id
    assert placing.row(build_id)[4] == 2


def test_a_waiting_build_whose_task_is_gone_ends(placing: Placing) -> None:
    build_id = _row(placing, store.WAITING, task=uuid7())
    assert placing.place() == 0
    assert placing.row(build_id)[:2] == ("failed", store.NO_TASK)


def test_a_waiting_build_whose_task_is_gone_ends_also_while_no_executor_serves(placing: Placing) -> None:
    features(placing.central, placing.executor)  # it announces no images: no executor serves
    build_id = _row(placing, store.WAITING, task=uuid7())
    assert placing.place() == 0
    assert placing.row(build_id)[:2] == ("failed", store.NO_TASK)


def test_without_a_ranked_device_nothing_is_placed(placing: Placing) -> None:
    placing.world.rows(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = ANY(%s::uuid[]) RETURNING id",
        store.DEVICE_FEATURE,
        [actor.id for actor in placing.devices],
    )
    build_id = placing.order()["build"]["id"]
    assert placing.place() == 0
    assert placing.row(build_id)[0] == "waiting"
    assert _checked(placing, build_id)


def test_without_a_serving_executor_nothing_is_placed(placing: Placing) -> None:
    features(placing.central, placing.executor)  # it announces no images: no executor serves
    build_id = placing.order()["build"]["id"]
    assert placing.place() == 0
    assert placing.row(build_id)[0] == "waiting"


def test_a_build_a_report_holds_is_left_to_the_next_placement(placing: Placing) -> None:
    build_id = placing.order()["build"]["id"]
    with _held(placing, "SELECT 1 FROM hub.vm_image_build WHERE id = %s FOR UPDATE", build_id):
        assert placing.place() == 0
    assert placing.place() == 1
    assert placing.row(build_id)[0] == "placed"


def test_a_held_lock_ends_a_pass_at_once(placing: Placing) -> None:
    placing.order()
    with _held(placing, "SELECT pg_advisory_xact_lock(%s)", store.LOCK):
        assert placing.place() is None
        assert placing.run() is None
        assert placing.job() is None
    with _held(placing, "SELECT pg_advisory_xact_lock(%s)", occupancy.LOCK):
        assert placing.place() == 0
    assert placing.place() == 1


# --- the admission -------------------------------------------------------------------------------------------------


def test_what_the_live_builds_hold_counts_in_the_next_pass_without_a_new_heartbeat(placing: Placing) -> None:
    """Each device has one free slot: the first pass places one build on each, and the next pass - no heartbeat between
    them, so the reported capacity still names the slot free - places none, as the live builds hold both slots."""
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "vm_slots_free": 1})
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=3 - n)) for n in range(3)]
    assert placing.place() == 2
    assert {placing.row(build)[2] for build in builds[:2]} == {actor.id for actor in placing.devices}
    assert placing.place() == 0
    assert placing.row(builds[2])[0] == "waiting"
    assert _checked(placing, builds[2])


def test_a_device_whose_class_offers_no_such_vm_or_whose_ram_is_short_takes_none(placing: Placing) -> None:
    """The size of the build counts against the class table of each device (`vm_size`): the class sold offers no VM of
    16 cores, and a device whose free RAM is below the size's RAM takes no build of it, whatever its free slots."""
    large = _row(placing, store.WAITING, cpus=16)
    assert placing.place() == 0
    assert placing.row(large)[0] == "waiting"
    placing.world.rows(
        "UPDATE hub.vm_image_build SET state = 'superseded', reason = 'newer_order', ended_at = %s WHERE id = %s"
        " RETURNING id",
        placing.hub.clock(),
        large,
    )
    for device in placing.devices:  # 8 GiB free: room for a VM of 4 cores, none of 8 cores (16 GiB)
        placing.desk.online(device, {**MEASURED, "vm_memory_used_mib": CAPACITY["vm_memory_budget_mib"] - 8192})
    eight = _row(placing, store.WAITING, cpus=8)
    assert placing.place() == 0
    assert placing.row(eight)[0] == "waiting"
    four = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1
    assert placing.row(four)[0] == "placed"


def _disk(placing: Placing, device: Actor, free_mib: int) -> None:
    """A heartbeat of `device` that measures `free_mib` free in its container and no growth at the hub's clock, stored
    as the hub stores it (DISK-MEASURED.md): with the time of the measurement (`diskroom.MEASURED_AT`) and the device's
    `updated_at`, which moves with every changed capacity (`agent_hub.stream.presence.heartbeat`)."""
    now = placing.hub.clock()
    measured = {disk.CONTAINER_FREE: free_mib, disk.CONTAINER_GROWTH: 0, diskroom.MEASURED_AT: int(now.timestamp())}
    placing.desk.online(device, {**MEASURED, **measured})
    placing.world.rows("UPDATE hub.device SET updated_at = %s WHERE id = %s RETURNING id", now, device.id)


def _beat(placing: Placing, seconds: int, free_mib: int) -> None:
    """`seconds` later: a measured heartbeat of the first build device with `free_mib` free and of the second with none
    (`_disk`), and a heartbeat of the executor, which the placement's verification of the executors finds online."""
    placing.hub.clock.advance(seconds)
    first, second = placing.devices
    _disk(placing, first, free_mib)
    _disk(placing, second, 0)
    online(placing.central, placing.executor)


def test_a_device_without_measured_disk_figures_takes_no_build(placing: Placing) -> None:
    """A device that reports no disk figure, or only the legacy room (`workvm_disk_room_mib`, which `disk.judge` admits
    without the hub's reservations), takes no build, whatever room it names: no reservation could hold the build's disk
    there, so two builds could be promised the same disk (`ranked_device` with `sized`). Measured figures admit it."""
    first, second = placing.devices
    placing.desk.online(first, CAPACITY)
    placing.desk.online(second, {**CAPACITY, disk.ROOM: 1024 * 1024})
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0
    assert placing.row(build_id)[0] == "waiting"
    _disk(placing, second, disk.need_mib(4, "M6"))
    assert placing.place() == 1
    assert placing.row(build_id)[2] == second.id


def test_a_device_without_the_disk_of_the_build_takes_none(placing: Placing) -> None:
    """The disk of the build VM's clone in the device's class counts against the measured figures, as for a placed test
    run (`capacity.disk.judge`): a device a MiB short takes no build, whatever its slots and RAM; one with exactly the
    disk takes it and the build records that disk (`disk_mib`)."""
    need = disk.need_mib(4, "M6")
    first, second = placing.devices
    _disk(placing, first, need - 1)
    _disk(placing, second, need - 1)
    placing.hub.clock.advance(1)
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0
    assert placing.row(build_id)[0] == "waiting"
    _disk(placing, second, need)
    placing.hub.clock.advance(1)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == second.id
    assert placing.world.rows("SELECT disk_mib FROM hub.vm_image_build WHERE id = %s", build_id) == [(need,)]


def test_the_disk_promised_to_a_build_counts_until_a_measurement_after_its_start(placing: Placing) -> None:
    """Two builds compete for the disk of one device that holds one and a half of them: the first of the pass takes it
    and the second finds that promise (`diskroom.IMAGE_RESERVED_SQL`, the pass's own row); so does the next pass
    without a new heartbeat, and so does every measured heartbeat while the first build has not started, also beyond
    the floor of the reservations (`diskroom.WINDOW`): its VM does not exist, so no measurement holds its disk. A
    measurement within `diskroom.SKEW` of its start still leaves it promised; one later holds it. That one reports
    exactly the second build's disk free, so only the released promise lets the second build in: a promise kept
    forever, or released too early, fails here."""
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    _beat(placing, 1, need + need // 2)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    assert placing.place() == 1
    assert placing.row(builds[0])[2] == first.id
    assert placing.row(builds[1])[0] == "waiting"
    assert placing.place() == 0  # no heartbeat since: the promise still counts
    for _ in range(3):  # its start is delayed over several measured heartbeats, 15 minutes in all
        _beat(placing, int(diskroom.WINDOW.total_seconds()) // 2, need + need // 2)
        assert placing.place() == 0
        assert placing.row(builds[1])[0] == "waiting"
    assert placing.report(first, builds[0], "started").json() == {"state": "started"}
    _beat(placing, 1, need + need // 2)  # measured right after the start: not yet holding the VM's disk
    assert placing.place() == 0
    assert placing.row(builds[1])[0] == "waiting"
    _beat(placing, int(diskroom.SKEW.total_seconds()) + 1, need)  # the first build's disk is in this measurement
    assert placing.place() == 1
    assert placing.row(builds[1])[2] == first.id


def test_the_build_is_judged_by_its_own_size_beside_its_workgroups_pending_session_vm(placing: Placing) -> None:
    """The workgroup's session VM has 12 cores, the build 4: the build is judged by its own disk, and the disk promised
    to the workgroup's own placed session whose VM does not exist yet - a VM of the session size - stays promised, as
    for a placed test run (`load.candidates` with `run`, whose reservations stay whole); a session placement would
    count that VM itself and leave it out (`Reserved.without`)."""
    placing.world.rows("UPDATE hub.wg SET session_vm_cpus = 12 WHERE id = %s RETURNING id", placing.desk.wg)
    _task, session = placing.desk.started()
    found = placing.world.rows("SELECT device_id::text FROM hub.session WHERE id = %s AND vm_id IS NULL", session)
    holder = next(actor for actor in placing.devices if actor.id == found[0][0])
    other = next(actor for actor in placing.devices if actor.id != holder.id)
    build, pending = disk.need_mib(4, "M6"), disk.need_mib(12, "M6")
    _disk(placing, holder, build + pending - 1)
    _disk(placing, other, 0)
    placing.hub.clock.advance(1)
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0  # the session VM of 12 cores keeps its disk: a MiB short for the build
    assert placing.row(build_id)[0] == "waiting"
    _disk(placing, holder, build + pending)
    placing.hub.clock.advance(1)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == holder.id


def test_no_device_gets_more_than_its_visible_builds(placing: Placing) -> None:
    """A device that carries out `DEVICE_BUILDS` live builds takes no further one, though its slots and RAM would: the
    build's only other device refused it, so it waits."""
    first, second = placing.devices
    roomy = {**MEASURED, "vm_slots_total": 32, "vm_slots_free": 32, "vm_memory_used_mib": 0}
    for device in placing.devices:
        placing.desk.online(device, roomy)
    other = str(uuid.UUID(uuid7()))  # an executor that ended: its builds still hold the device
    for _ in range(store.DEVICE_BUILDS - 1):
        _row(placing, states.PLACED, cpus=1, device=first.id, executor=other)
    build_id = _row(placing, store.WAITING, cpus=1)
    placing.world.rows(
        "UPDATE hub.vm_image_build SET reason = 'refused', device_id = %s, placements = 1 WHERE id = %s RETURNING id",
        second.id,
        build_id,
    )
    assert placing.place() == 1  # one below the bound: the device takes it
    assert placing.row(build_id)[2] == first.id
    later = _row(placing, store.WAITING, cpus=1)
    placing.world.rows(
        "UPDATE hub.vm_image_build SET reason = 'refused', device_id = %s, placements = 1 WHERE id = %s RETURNING id",
        second.id,
        later,
    )
    assert placing.place() == 0  # at the bound: no more
    assert placing.row(later)[0] == "waiting"
    assert len(placing.client(first).get(IMAGES).json()["builds"]) == store.DEVICE_BUILDS


def test_no_executor_keeps_more_than_its_visible_builds_and_the_one_with_the_fewest_is_taken(placing: Placing) -> None:
    roomy = {**MEASURED, "vm_slots_total": 32, "vm_slots_free": 32, "vm_memory_used_mib": 0}
    for device in placing.devices:
        placing.desk.online(device, roomy)
    gone = str(uuid.UUID(uuid7()))  # a device elsewhere: its builds count only for their executor
    for _ in range(store.DEVICE_BUILDS):
        _row(placing, states.PLACED, cpus=1, device=gone, executor=placing.executor.id)
    build_id = _row(placing, store.WAITING, cpus=1)
    assert placing.place() == 0  # the only serving executor keeps its visible builds already
    assert placing.row(build_id)[0] == "waiting"
    other = _other_executor(placing)
    assert placing.place() == 1
    assert placing.row(build_id)[3] == other.id
    assert len(placing.client(other).get(IMAGES).json()["stores"]) == 1
    assert len(placing.client(placing.executor).get(IMAGES).json()["stores"]) == store.DEVICE_BUILDS


def test_builds_spread_over_the_serving_executors(placing: Placing) -> None:
    other = _other_executor(placing)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    assert placing.place() == 2
    assert {placing.row(build)[3] for build in builds} == {placing.executor.id, other.id}


def test_a_build_behind_two_that_cannot_be_placed_is_placed_in_the_next_pass(placing: Placing) -> None:
    blocked = _other_task(placing)
    older = placing.hub.clock() - timedelta(hours=1)
    stuck = [_row(placing, store.WAITING, task=blocked, created=older + timedelta(seconds=n)) for n in range(2)]
    build_id = _row(placing, store.WAITING)
    assert placing.place() == 0  # the two oldest are tried, and marked so
    assert all(_checked(placing, build) for build in stuck)
    assert placing.place() == 1
    assert placing.row(build_id)[0] == "placed"


def test_without_a_serving_executor_the_scan_moves_on_to_an_orphan_behind_the_bound(placing: Placing) -> None:
    """More than `PLACE_LIMIT` builds wait and no executor serves: each pass marks the builds it read as tried, so the
    next pass reaches the ones behind them, and a build whose task is gone ends there (`no_task`)."""
    features(placing.central, placing.executor)  # it announces no images: no executor serves after the verification
    older = placing.hub.clock() - timedelta(hours=1)
    ahead = [_row(placing, store.WAITING, created=older + timedelta(seconds=n)) for n in range(store.PLACE_LIMIT)]
    orphan = _row(placing, store.WAITING, task=uuid7())
    assert placing.place() == 0
    assert all(_checked(placing, build) for build in ahead)
    assert placing.row(orphan)[0] == "waiting"  # behind the bound in this pass
    assert placing.place() == 0
    assert placing.row(orphan)[:2] == ("failed", store.NO_TASK)
    assert all(placing.row(build)[0] == "waiting" for build in ahead)


def test_an_order_whose_waiting_build_a_placement_pass_holds_is_refused_whole_without_a_wait(placing: Placing) -> None:
    """Module docstring of `agent_hub.images.store`, **Order**: a placement pass holds the waiting builds it claimed -
    the one it places and an orphan it ends - to its commit; an order of the kind meanwhile is answered `503
    unavailable` with `Retry-After` at once and writes nothing, and ordered again after the pass it is ordered."""
    waiting = str(placing.order()["build"]["id"])
    orphan = _row(placing, store.WAITING, task=uuid7())
    with placing.hub.pool.connection() as other, other.transaction():
        online_seconds = placing.hub.config.device_online_seconds
        assert store.place_pass(other, now=placing.hub.clock(), online_seconds=online_seconds) == 1
        with pytest.raises(HubError) as raised:
            placing.order(commit=OTHER_COMMIT)
        assert raised.value.code == "unavailable"
        assert raised.value.headers == {"Retry-After": "1"}
        assert placing.world.rows("SELECT count(*) FROM hub.vm_image_build") == [(2,)]
    assert placing.row(waiting)[0] == "placed"
    assert placing.row(orphan)[:2] == ("failed", store.NO_TASK)
    assert placing.order(commit=OTHER_COMMIT)["result"] == "ordered"


# --- run_pass ------------------------------------------------------------------------------------------------------


def test_a_build_whose_executor_ended_waits_again(placing: Placing) -> None:
    build_id = _placed(placing)
    features(placing.central, placing.executor)  # it announces no images any more: it serves none
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(build_id) == ("waiting", store.EXECUTOR_LOST, None, None, 1)


@pytest.mark.parametrize(
    "change",
    [
        f"UPDATE hub.device SET runner_version = {runner_version.MINIMUM - 1:d} WHERE id = %s RETURNING id",
        "UPDATE hub.device SET features = array_remove(features, 'vm.image_build') WHERE id = %s RETURNING id",
    ],
    ids=["below_minimum_version", "feature_gone"],
)
def test_a_build_not_started_on_a_device_that_no_longer_takes_builds_is_placed_anew(
    placing: Placing, change: str
) -> None:
    """A device whose runner fell below the minimum runner version, or that no longer announces `vm.image_build`, is
    handed no build that has not started: its read leaves that build out, and the job's next pass sends it back to
    waiting (`lost`) for a device that may take it. A started build on that device runs on: it stays in the read and
    the pass leaves it as it is (`_judged`)."""
    device = placing.devices[0]
    placed = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    started = _row(placing, states.STARTED, device=device.id, executor=placing.executor.id)
    verify(placing.hub)
    assert {build["id"] for build in placing.client(device).get(IMAGES).json()["builds"]} == {placed, started}
    placing.world.rows(change, device.id)
    assert [build["id"] for build in placing.client(device).get(IMAGES).json()["builds"]] == [started]
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(placed)[:2] == ("waiting", store.LOST)
    assert placing.row(started)[:2] == ("started", None)


def test_an_overdue_build_waits_again_and_a_built_one_only_after_its_upload(placing: Placing) -> None:
    overdue = buildrule.TIMEOUT_DEFAULT + store.GRACE_S
    first = _placed(placing)
    placing.hub.clock.advance(overdue + 1)
    placing.renew()
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(first)[:2] == ("waiting", store.LOST)
    placing.world.rows(
        "UPDATE hub.vm_image_build SET state = 'superseded', reason = 'newer_order', ended_at = %s WHERE id = %s"
        " RETURNING id",
        placing.hub.clock(),
        first,
    )
    second = _placed(placing, OTHER_COMMIT)
    device = placing.device_of(second)
    assert placing.report(device, second, "built", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    placing.hub.clock.advance(overdue + 1)
    placing.renew()
    done = placing.run()
    assert done is not None
    assert done.lost == 0  # its upload may still run
    assert placing.row(second)[0] == "built"
    placing.hub.clock.advance(store.UPLOAD_S)
    placing.renew()
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(second)[:2] == ("waiting", store.LOST)


def test_a_live_build_whose_task_is_gone_ends_and_is_in_no_read(placing: Placing) -> None:
    device = placing.devices[0]
    orphan = _row(placing, states.PLACED, task=uuid7(), device=device.id, executor=placing.executor.id)
    valid = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    seen = placing.client(device).get(IMAGES).json()
    assert [build["id"] for build in seen["builds"]] == [valid]
    kept = placing.client(placing.executor).get(IMAGES).json()
    assert [item["id"] for item in kept["stores"]] == [valid]
    done = placing.run()
    assert done is not None
    assert placing.row(orphan)[:2] == ("failed", store.NO_TASK)
    assert placing.row(valid)[0] == "placed"


def test_a_built_build_whose_task_is_gone_is_never_published(placing: Placing) -> None:
    """Before the job runs, the executor's `stored` report of an orphan ends it `failed` `no_task` under its row's
    lock, and no image is published."""
    device = placing.devices[0]
    orphan = _row(placing, states.PLACED, task=uuid7(), device=device.id, executor=placing.executor.id)
    placing.world.rows(
        "UPDATE hub.vm_image_build SET state = 'built', sha256 = %s, size_bytes = %s WHERE id = %s RETURNING id",
        SHA,
        SIZE,
        orphan,
    )
    answer = placing.report(placing.executor, orphan, "stored", sha256=SHA, size_bytes=SIZE)
    assert answer.json() == {"state": "failed"}
    assert placing.row(orphan)[:2] == ("failed", store.NO_TASK)
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]


def test_a_live_build_a_report_holds_is_left_to_the_next_pass(placing: Placing) -> None:
    build_id = _placed(placing)
    features(placing.central, placing.executor)
    with _held(placing, "SELECT 1 FROM hub.vm_image_build WHERE id = %s FOR UPDATE", build_id):
        done = placing.run()
    assert done is not None
    assert done.lost == 0
    assert placing.row(build_id)[0] == "placed"
    done = placing.run()
    assert done is not None
    assert done.lost == 1


def test_the_retirement_leaves_a_kind_whose_publications_another_transaction_holds(placing: Placing) -> None:
    """`run_pass` retires a kind only while its lock (`store.PUBLISH_LOCK`) is free, never waiting for it."""
    _retired(placing)
    # three images of the kind not retired, as a publication between two of its statements would see them
    again = "UPDATE hub.vm_image SET retired_at = NULL WHERE retired_at IS NOT NULL RETURNING sha256"
    assert len(placing.world.rows(again)) == 1
    lock = "SELECT pg_advisory_xact_lock(%s::int4, hashtext(%s))"
    with _held(placing, lock, store.PUBLISH_LOCK, "golden"):
        done = placing.run()
    assert done is not None
    assert done.retired == 0
    done = placing.run()
    assert done is not None
    assert done.retired == 1
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image WHERE retired_at IS NULL") == [(store.KEPT,)]


def test_the_launcher_of_a_device_that_holds_a_retired_image_gets_its_delete(placing: Placing) -> None:
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(sha256,)]
    done = placing.run()
    assert done is not None
    assert done.deletes == 0  # the queued delete is left out
    assert placing.run(launcher=False) is not None


def test_an_image_retired_long_ago_gets_its_delete_too(placing: Placing) -> None:
    """The registry is asked for every image a launcher reports, not only the newest retired ones a device reads."""
    oldest = _retired(placing)
    for index in range(store.RETIRED_LISTED + 2):  # more retired images, all newer than the oldest
        placing.hub.clock.advance(1)
        placing.publish(commit=f"{index + 10:040x}", sha256=f"{index + 10:064x}")
    retired = placing.world.rows(
        "SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL ORDER BY retired_at DESC, sha256 DESC LIMIT %s",
        store.RETIRED_LISTED,
    )
    assert (oldest,) not in retired
    device = placing.devices[0].id
    _report(placing, device, oldest)
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(oldest,)]


def test_a_busy_or_full_queue_or_no_platform_device_gets_no_delete_now(placing: Placing) -> None:
    sha256 = _retired(placing)
    busy, full = (actor.id for actor in placing.devices)
    _report(placing, busy, sha256)
    _report(placing, full, sha256)
    org = placing.world.device("org")
    _report(placing, org.id, sha256)
    now = placing.hub.clock()
    for _ in range(32):  # the launcher queue's bound (`agent_hub.launcher.orders.QUEUE_MAX`)
        placing.world.rows(
            "INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)"
            " VALUES (%s, %s, 'stop', '{\"vm_id\": \"vm-0a1b2c3d\"}'::jsonb, 'queued', %s, %s) RETURNING id",
            uuid7(),
            full,
            now,
            now + timedelta(minutes=5),
        )
    with _held(placing, "SELECT pg_advisory_xact_lock(hashtextextended('launcher_order:' || %s::text, 0))", busy):
        done = placing.run()
    assert done is not None
    assert done.deletes == 0
    assert _deletes(placing, busy) == _deletes(placing, full) == _deletes(placing, org.id) == []
    done = placing.run()
    assert done is not None
    assert done.deletes == 1  # the queue that was busy takes it now
    assert _deletes(placing, busy) == [(sha256,)]


@pytest.mark.parametrize("ended", ["done", "expired"])
def test_an_ended_delete_is_ordered_again_only_after_a_report_measured_later(placing: Placing, ended: str) -> None:
    """An unchanged launcher report gives one delete and no more: once that delete ended - carried out, or expired
    unanswered - the same report gives none in the next passes; only a report measured after the end, fresh evidence
    that the device still holds the image, gives another (`_HOLDERS`, `launcher_order_image_delete`)."""
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    placing.hub.clock.advance(1)
    placing.world.rows(
        "UPDATE hub.launcher_order SET state = %s, ended_at = %s WHERE device_id = %s AND kind = 'delete' RETURNING id",
        ended,
        placing.hub.clock(),
        device,
    )
    for _ in range(2):
        done = placing.run()
        assert done is not None
        assert done.deletes == 0
    assert _deletes(placing, device) == [(sha256,)]
    placing.hub.clock.advance(1)
    _report(placing, device, sha256)  # measured after the delete ended: the device still holds the image
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(sha256,), (sha256,)]


def test_a_page_of_reports_without_a_retired_image_moves_the_cursor(placing: Placing) -> None:
    """The look for retired images reads one page of `REPORTS_PER_PASS` reports after the cursor (`_REPORT_PAGE`), never
    every report: a page whose reports name no retired image moves the cursor all the same, so the device after it gets
    its delete in the next pass."""
    sha256 = _retired(placing)
    *plain, holder = sorted(placing.world.device("platform").id for _ in range(store.REPORTS_PER_PASS + 1))
    for device in plain:
        _report(placing, device)  # it names no image
    _report(placing, holder, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    assert store._ROTATION["after"] == plain[-1]
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, holder) == [(sha256,)]


def test_devices_that_cannot_take_a_delete_never_hold_back_a_later_one(placing: Placing) -> None:
    """`DELETES_PER_PASS` devices that are no platform devices come first: the next pass goes on after them."""
    sha256 = _retired(placing)
    # the IDs are sorted first, and the last one becomes the platform device: it comes after the others whatever the
    # order of their creation (IDs of one millisecond do not sort by it)
    *blocking, later = sorted(placing.world.device("org").id for _ in range(store.DELETES_PER_PASS + 1))
    placing.world.rows("UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s RETURNING id", later)
    for device in (*blocking, later):
        _report(placing, device, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, later) == [(sha256,)]


def test_the_job_logs_a_pass_whose_placement_finds_the_pass_lock_held(
    placing: Placing, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Another transaction takes the pass lock between the job's two transactions (the real lock, held in another
    connection while the placement runs)."""
    build_id = _placed(placing)
    features(placing.central, placing.executor)
    real = store.place_pass

    def contended(connection: Any, **values: Any) -> int | None:
        with _held(placing, "SELECT pg_advisory_xact_lock(%s)", store.LOCK):
            return real(connection, **values)

    monkeypatch.setattr(store, "place_pass", contended)
    with caplog.at_level(logging.INFO, logger="agent_hub.images"):
        done = placing.job()
    assert done is not None
    assert (done.lost, done.placed) == (1, 0)
    assert "images.loop lost=1 placed=0 retired=0 deletes=0" in caplog.text
    assert placing.row(build_id)[0] == "waiting"


# --- the reads -----------------------------------------------------------------------------------------------------


def test_an_image_has_an_address_only_while_its_executor_serves_images(placing: Placing) -> None:
    assert placing.start_image() is None  # no image yet
    placing.publish()
    address = f"{CHANNEL}/archive/v1/images/{SHA}"
    assert placing.start_image() == {"sha256": SHA, "size_bytes": SIZE, "address": address}
    reader = placing.client(placing.devices[0])
    assert [image["address"] for image in reader.get(IMAGES).json()["images"]] == [address]
    assert [image["address"] for image in placing.hub.root.get(LISTING).json()["images"]] == [address]
    placing.central.fleet.platform.post({"type": "device_decertify", "device": placing.executor.id})
    assert placing.start_image() is None  # no start order names an image its executor no longer serves
    assert [image["address"] for image in reader.get(IMAGES).json()["images"]] == [None]
    assert [image["address"] for image in placing.hub.root.get(LISTING).json()["images"]] == [None]
    with pytest.raises(ValueError, match="unknown image kind"):
        placing.start_image("browser")


def test_no_request_verifies_an_executor_itself(placing: Placing, monkeypatch: pytest.MonkeyPatch) -> None:
    """Module docstring of `agent_hub.images.store`, **Executors**: the reports and both reads take the executors from
    the job's record (`hub.vm_image_executor`) and never call the central area's verification, which reads every
    stored certificate and, on a cold cache, the whole platform log; the job's pass does, and an executor it no longer
    verifies serves nothing from then on."""
    placing.publish()
    second = _placed(placing, OTHER_COMMIT)
    device = placing.device_of(second)

    def never(*_args: Any, **_values: Any) -> Any:
        raise AssertionError("a request verified the executors itself")

    monkeypatch.setattr(central_store, "executors", never)
    monkeypatch.setattr(central_store, "is_executor", never)
    assert placing.report(device, second, "built", sha256=OTHER_SHA, size_bytes=SIZE).json() == {"state": "built"}
    stored = placing.report(placing.executor, second, "stored", sha256=OTHER_SHA, size_bytes=SIZE)
    assert stored.json() == {"state": "published"}
    seen = placing.client(device).get(IMAGES)
    assert seen.status_code == 200, seen.text
    assert [image["address"] for image in seen.json()["images"]] == [
        f"{CHANNEL}/archive/v1/images/{OTHER_SHA}",
        f"{CHANNEL}/archive/v1/images/{SHA}",
    ]
    assert placing.hub.root.get(LISTING).status_code == 200
    monkeypatch.undo()
    features(placing.central, placing.executor)  # it announces no images any more
    assert placing.run() is not None  # the job's next pass verifies it no more
    assert [image["address"] for image in placing.client(device).get(IMAGES).json()["images"]] == [None, None]


def test_the_images_of_several_serving_executors_have_their_own_addresses(placing: Placing) -> None:
    """One read of the serving executors gives each image the channel of its own executor (`store.serving`)."""
    first = placing.publish()
    placing.hub.clock.advance(1)
    placing.publish(OTHER_COMMIT, OTHER_SHA)
    other = _other_executor(placing, "https://other.test:8443")
    placing.world.rows("UPDATE hub.vm_image SET executor_id = %s WHERE build_id = %s RETURNING sha256", other.id, first)
    placing.renew()
    online(placing.central, other)
    seen = placing.client(placing.devices[0]).get(IMAGES).json()["images"]
    assert [(image["state"], image["address"]) for image in seen] == [
        ("current", f"{CHANNEL}/archive/v1/images/{OTHER_SHA}"),
        ("previous", f"https://other.test:8443/archive/v1/images/{SHA}"),
    ]
    listed = {image["sha256"]: image["address"] for image in placing.hub.root.get(LISTING).json()["images"]}
    assert listed == {OTHER_SHA: f"{CHANNEL}/archive/v1/images/{OTHER_SHA}", SHA: seen[1]["address"]}


def test_an_address_beyond_the_bound_counts_as_none(placing: Placing, caplog: pytest.LogCaptureFixture) -> None:
    """The image of a channel that gives no address within the bound is named nowhere, and the hub reports that once
    per change of the channel as a warning, never in silence."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    build_id = placing.publish()
    other = _placed(placing, OTHER_COMMIT)  # golden again: the published one stays current until this one publishes
    device = placing.device_of(other)
    prefix = "https://archive.example/"
    fits = prefix + "a" * (ADDRESS_MAX - len(prefix) - len("/archive/v1/images/") - 64)
    long = prefix + "a" * (ADDRESS_MAX - len(prefix))
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, fits, placing.hub.clock())
    found = placing.start_image()
    assert found is not None
    assert len(found["address"]) == ADDRESS_MAX
    assert not [record for record in caplog.records if record.getMessage().startswith("images.address unusable")]
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, long, placing.hub.clock())
    assert placing.start_image() is None
    seen = placing.client(device).get(IMAGES).json()
    assert [image["address"] for image in seen["images"]] == [None]
    assert [build["channel"] for build in seen["builds"]] == [long]
    reported = [record.getMessage() for record in caplog.records if record.name == "agent_hub.images"]
    assert reported == [
        f"images.address unusable executor={placing.executor.id} channel_length={len(long)} bound={ADDRESS_MAX}"
    ]
    assert placing.world.rows("SELECT build_id::text FROM hub.vm_image") == [(build_id,)]
    # a longer channel cannot be stored (the check of `hub.central_channel`), so the bound is tested on its own
    assert store.bounded(long + "a") is None
    assert store.bounded("http://archive.example/x") is None


def _awake(placing: Placing) -> None:
    """Fresh heartbeats of the build devices and of the executor at the hub's clock, without the job's verification of
    the executors (`verify`)."""
    for device in placing.devices:
        placing.desk.online(device, MEASURED)
    online(placing.central, placing.executor)


def _pass(placing: Placing) -> int | None:
    """The placement of a pass without the job's verification of the executors before it (`Placing.place` verifies)."""
    with placing.hub.pool.connection() as connection, connection.transaction():
        return store.place_pass(
            connection, now=placing.hub.clock(), online_seconds=placing.hub.config.device_online_seconds
        )


def test_more_executors_than_the_bound_are_cut_with_a_warning(
    placing: Placing, caplog: pytest.LogCaptureFixture
) -> None:
    """With more than `EXECUTORS_MAX` valid executors that keep images, the job's verification records the first
    `EXECUTORS_MAX` by ID and logs the cut (`images.executors cut`), never in silence; the placement takes its executor
    among those it recorded (`_SERVING`)."""
    others = [_other_executor(placing) for _ in range(store.EXECUTORS_MAX)]
    first = sorted([placing.executor.id, *(actor.id for actor in others)])[: store.EXECUTORS_MAX]
    with caplog.at_level(logging.WARNING, logger="agent_hub.images"):
        kept = verify(placing.hub)
    assert [str(executor) for executor in kept] == first
    assert f"images.executors cut found={store.EXECUTORS_MAX + 1} bound={store.EXECUTORS_MAX}" in caplog.text
    recorded = placing.world.rows("SELECT executor_id::text FROM hub.vm_image_executor ORDER BY executor_id")
    assert [row[0] for row in recorded] == first
    build_id = placing.order()["build"]["id"]
    assert _pass(placing) == 1
    assert placing.row(build_id)[3] in first


def test_an_executor_serves_until_its_verification_is_older_than_fresh_s(placing: Placing) -> None:
    """The reads, the placement and a `stored` report take an online executor as serving while the job's last
    verification of it lies within `FRESH_S`, and not after (`_SERVING`, `_SERVES`), with no verification in between:
    a second before the bound it serves; a second after it its channel is in no read, the placement places nothing and
    its `stored` changes nothing, until the job's next verification."""
    verify(placing.hub)
    build_id = placing.order()["build"]["id"]
    placing.hub.clock.advance(store.FRESH_S - 1)
    _awake(placing)
    assert _pass(placing) == 1
    device = placing.device_of(build_id)
    assert placing.report(device, build_id, "built", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    assert [build["channel"] for build in placing.client(device).get(IMAGES).json()["builds"]] == [CHANNEL]
    placing.hub.clock.advance(2)
    _awake(placing)
    assert [build["channel"] for build in placing.client(device).get(IMAGES).json()["builds"]] == [None]
    other = placing.order(commit=OTHER_COMMIT)["build"]["id"]
    assert _pass(placing) == 0
    assert placing.row(other)[0] == "waiting"
    answer = placing.report(placing.executor, build_id, "stored", sha256=SHA, size_bytes=SIZE).json()
    assert answer == {"state": "built"}
    verify(placing.hub)  # the job's next pass verifies it again
    answer = placing.report(placing.executor, build_id, "stored", sha256=SHA, size_bytes=SIZE).json()
    assert answer == {"state": "published"}


# --- the occupancy -------------------------------------------------------------------------------------------------


def test_a_live_build_counts_as_a_work_unit_on_its_device_while_the_switch_is_on(placing: Placing) -> None:
    """A session placement counts the device's live image builds (`occupancy.counts`, ADR-1452) while the hub serves
    the images (the test hub binds the switch on); a hub with the switch off counts none and runs no statement of it."""
    ids = [actor.id for actor in placing.devices]

    def counts() -> dict[str, int]:
        with placing.hub.pool.connection() as connection:
            return occupancy.counts(connection, ids, locked=False)

    before = counts()
    build_id = _placed(placing)
    device = placing.row(build_id)[2]
    assert counts() == {**before, device: before[device] + 1}
    occupancy.bind(Switches(LOCAL))
    try:
        assert counts() == before
    finally:
        occupancy.bind(placing.hub.config.features)
    actor = placing.device_of(build_id)
    assert placing.report(actor, build_id, "failed", reason="exit").json() == {"state": "failed"}
    assert counts() == before


def test_the_occupancy_reads_the_live_builds_by_the_index_of_exactly_their_states() -> None:
    """The states of `occupancy.IMAGE_BUILDS`, of the disk reservations and of the store's statements are the one
    definition `agent_hub.images.states.LIVE`, and the predicates of the partial indexes of the live builds name exactly
    them (a drift would drop an index silently, rule E-87); `occupancy.COUNTS` names no image build."""
    assert vars(store)["LIVE"] is states.LIVE
    text = MIGRATION.read_text(encoding="utf-8")
    for index in ("vm_image_build_device", "vm_image_build_executor", "vm_image_build_live"):
        predicate = text.split(f"CREATE INDEX {index} ", 1)[1].split(";", 1)[0]
        named = predicate.split("IN (", 1)[1].rsplit(")", 1)[0]
        assert [part.strip().strip("'") for part in named.split(",")] == list(states.LIVE)
        assert f"IN ({states.LIVE_SQL})" in predicate
    assert f"IN ({states.LIVE_SQL})" in occupancy.IMAGE_BUILDS
    assert f"IN ({states.LIVE_SQL})" in diskroom.IMAGE_RESERVED_SQL
    assert "vm_image_build" not in occupancy.COUNTS
    assert "vm_image_build" not in diskroom.RESERVED_SQL
