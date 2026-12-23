"""U-HUB-images, the job and the reads against the scheduler's real scene (ADR-2020 D-2020-8, ML-05;
`agent_hub.images.store`, `tests/platform/hub/images/support.py` `Placing`): two eligible build devices of a
workgroup and a certified, online central executor that serves images; doubles only at the outer boundary (the clock).

- `place_pass` ranks, claims and writes a build; it leaves out a device that refused the build, leaves a build of an
  unknown task waiting, places nothing without a ranked device, leaves a build a report holds to the next pass, and
  ends at once while another pass holds the pass lock (None) or the placement lock is held (0).
- `run_pass` sends back a build whose executor ended (`executor_lost`) or that is overdue - a built one only after the
  time of its upload too -, leaves a build a report holds to the next pass, and queues the launcher's delete of a
  retired image a launcher still reports, except on a device whose queue is busy or full or that is no platform device.
- The job logs a pass whose placement found the pass lock held.
- A start order names the current image with its address only while its executor serves images; a decertified
  executor's image has no address in the reads either, and an address beyond the contracts' bound counts as none.
- A live build counts as a work unit on its device in the scheduler's occupancy (ADR-1452), through the partial index
  whose predicate names exactly the live states.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import agent_hub.db
from agent_hub.crypto.ids import uuid7
from agent_hub.images import store
from agent_hub.scheduler import occupancy
from tests.platform.hub.central.test_central import features
from tests.platform.hub.images.support import (
    CHANNEL,
    COMMIT,
    IMAGES,
    LISTING,
    OTHER_COMMIT,
    SHA,
    SIZE,
    Placing,
    report_path,
)

MIGRATION = Path(agent_hub.db.__file__).parent / "migrations" / "20261223114500_vm_images.sql"
CHANNEL_ROW = (
    "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, %s) RETURNING executor_id"
)
LAUNCHER_REPORT = (
    "INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances, images,"
    " capacity, health, running) VALUES (%s, %s, %s, '1.0.0', 60, '[]'::jsonb, %s::jsonb, '{}'::jsonb, '{}'::jsonb,"
    " '[]'::jsonb) RETURNING device_id"
)


def _placed(placing: Placing, commit: str = COMMIT) -> str:
    build_id = str(placing.order(commit=commit)["build"]["id"])
    assert placing.place() == 1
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


def _report(placing: Placing, device: str, sha256: str) -> None:
    images = f'[{{"sha256": "{sha256}", "size_bytes": {SIZE}}}]'
    now = placing.hub.clock()
    placing.world.rows(LAUNCHER_REPORT, device, now, now, images)


def _deletes(placing: Placing, device: str) -> list[tuple[Any, ...]]:
    return placing.world.rows(
        "SELECT spec ->> 'image_sha256' FROM hub.launcher_order WHERE device_id = %s AND kind = 'delete'", device
    )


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


def test_a_build_of_an_unknown_task_waits(placing: Placing) -> None:
    build_id = uuid7()
    now = placing.hub.clock()
    placing.world.rows(
        "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
        " placements, created_at) VALUES (%s, 'golden', %s, %s, 4, 3600, 17179869184, 'waiting', 0, %s) RETURNING id",
        build_id,
        COMMIT,
        uuid7(),
        now,
    )
    assert placing.place() == 0
    assert placing.row(build_id)[0] == "waiting"


def test_without_a_ranked_device_nothing_is_placed(placing: Placing) -> None:
    placing.world.rows(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = ANY(%s::uuid[]) RETURNING id",
        store.DEVICE_FEATURE,
        [actor.id for actor in placing.devices],
    )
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


# --- run_pass ------------------------------------------------------------------------------------------------------


def test_a_build_whose_executor_ended_waits_again(placing: Placing) -> None:
    build_id = _placed(placing)
    features(placing.central, placing.executor)  # it announces no images any more: it serves none
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(build_id) == ("waiting", store.EXECUTOR_LOST, None, None, 1)


def test_an_overdue_build_waits_again_and_a_built_one_only_after_its_upload(placing: Placing) -> None:
    overdue = store.DEFAULT_TIMEOUT_S + store.GRACE_S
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
    device = next(actor for actor in placing.devices if actor.id == placing.row(second)[2])
    body = {"event": "built", "sha256": SHA, "size_bytes": SIZE}
    assert placing.client(device).post(report_path(second), json=body).json() == {"state": "built"}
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


def test_the_job_logs_a_pass_whose_placement_finds_the_pass_lock_held(
    placing: Placing, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    build_id = _placed(placing)
    features(placing.central, placing.executor)
    real, taken = store.lock, []

    def once(connection: Any) -> bool:
        """The pass lock as another pass takes it between the job's two transactions."""
        taken.append(connection)
        return real(connection) if len(taken) == 1 else False

    monkeypatch.setattr(store, "lock", once)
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


def test_an_address_beyond_the_bound_counts_as_none(placing: Placing) -> None:
    build_id = placing.publish()
    other = _placed(placing, OTHER_COMMIT)  # golden again: the published one stays current until this one publishes
    device = next(actor for actor in placing.devices if actor.id == placing.row(other)[2])
    prefix = "https://archive.example/"
    fits = prefix + "a" * (store.ADDRESS_MAX - len(prefix) - len("/archive/v1/images/") - 64)
    long = prefix + "a" * (store.ADDRESS_MAX - len(prefix))
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, fits, placing.hub.clock())
    found = placing.start_image()
    assert found is not None
    assert len(found["address"]) == store.ADDRESS_MAX
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, long, placing.hub.clock())
    assert placing.start_image() is None
    seen = placing.client(device).get(IMAGES).json()
    assert [image["address"] for image in seen["images"]] == [None]
    assert [build["channel"] for build in seen["builds"]] == [long]
    assert placing.world.rows("SELECT build_id::text FROM hub.vm_image") == [(build_id,)]
    assert store.bounded(long + "a") is None
    assert store.bounded("http://archive.example/x") is None


# --- the occupancy -------------------------------------------------------------------------------------------------


def test_a_live_build_counts_as_a_work_unit_on_its_device(placing: Placing) -> None:
    ids = [actor.id for actor in placing.devices]

    def counts() -> dict[str, int]:
        with placing.hub.pool.connection() as connection:
            return occupancy.counts(connection, ids, locked=False)

    before = counts()
    build_id = _placed(placing)
    device = placing.row(build_id)[2]
    assert counts() == {**before, device: before[device] + 1}
    actor = next(actor for actor in placing.devices if actor.id == device)
    assert placing.client(actor).post(report_path(build_id), json={"event": "failed", "reason": "exit"}).json() == {
        "state": "failed"
    }
    assert counts() == before


def test_the_occupancy_reads_the_live_builds_by_the_index_of_exactly_their_states() -> None:
    """The states of the branch of `occupancy.COUNTS` and the predicate of `vm_image_build_device` are the same (a
    drift would drop the index silently, rule E-87), and they are the live states of the builds."""
    assert occupancy.IMAGE_BUILD_STATES == store.LIVE
    text = MIGRATION.read_text(encoding="utf-8")
    predicate = text.split("CREATE INDEX vm_image_build_device", 1)[1].split(";", 1)[0]
    named = predicate.split("IN (", 1)[1].rsplit(")", 1)[0]
    assert [part.strip().strip("'") for part in named.split(",")] == list(store.LIVE)
    assert f"IN ({', '.join(repr(state) for state in store.LIVE)})" in occupancy.COUNTS
