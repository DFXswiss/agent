"""U-HUB-images, the job and the reads against the scheduler's real scene (ADR-2020 D-2020-8, ML-05;
`agent_hub.images.store`, `tests/platform/hub/images/support.py` `Placing`): two eligible build devices of a
workgroup and a certified, online central executor that serves images; doubles only at the outer boundary (the clock).

- The placement (`jobs.place`, one transaction of `store.place_pass` per build) ranks, claims and writes a build; it
  leaves out a device that refused the build only within the hold of a
  refusal - at once to another eligible device, to the refusing one again once the hold ended -, ends a build whose task
  is gone, places nothing without a ranked device, leaves a build a report holds to the next pass, and ends at once
  while another pass holds the pass lock (None) or the placement lock is held (0); while no executor serves or the
  placement lock is held, it neither waits for nor marks a build another transaction holds.
- Its admission: what the live builds hold counts in every pass, also without a new heartbeat; a device whose class
  offers no VM of the build's size, or whose RAM by the class table is short, takes none; a build's RAM counts for
  every admission of RAM until a heartbeat after its start, and a start granted since the last heartbeat keeps a build
  off its device, both without a heartbeat between and with the build going to the other device; a build's cores count
  on its device's free CPU for the same time as its RAM; the number of a device's live builds decides nothing, no
  more than `store.LISTED_BUILDS` live in the whole hub, and the executors are taken by their fewest live builds. A
  device without measured disk figures (none, or only the legacy room) takes none, and the build shows the reason
  `unmeasured_disk` and is logged - written once, kept behind a refusal, cleared by a measured pass while the build
  waits -; the disk promised to a build counts whole until it started, also over several measured heartbeats, and then
  until a measurement after its start holds it, also when only unchanged heartbeats come beyond `diskroom.WINDOW`, and
  always while the device's figures name no time of measurement, whatever else its heartbeats change; a heartbeat
  committed between the reads of a device's figures and of its reservations admits nothing in that pass, also one that
  changes only the clone base; a build records a disk beyond a four-byte integer.
- Its plan: the pass reads each build's candidates before the placement's lock and judges them after it, so what
  another transaction commits between the two counts - a work start granted on a device keeps the build off it (to
  the next device, or none), a promise of disk is never overbooked, work placed on a device ranks the devices by
  their counts after the lock; a plan none of whose candidates fits any more marks the build tried without a second
  read of the candidates, and the next pass places it; while the candidates are read the pass holds no audit lock,
  and a call that waits for that lock gets it between two builds of a pass; no build is tried twice in one pass.
- Its fairness: a build behind two that cannot be placed is placed in the next pass.
- `run_pass` sends back a build whose executor ended (`executor_lost`) or that is overdue - a built one only after the
  time of its upload too -, ends a live build whose task is gone, leaves a build a report holds to the next pass, and
  queues the launcher's delete of a retired image a launcher still reports - also one older than the newest retired
  ones -, except on a device whose queue is busy or full or that is no platform device, whose turn comes round again;
  an unchanged report gives one delete, done or expired, and only a report measured later another, also from a
  launcher whose clock runs ahead; no delete names an image a queued start, a start ended since the report or a live
  build of the device needs, also a start queued, or queued and ended, after the look for holders, and the device's
  read lists such an image again only after a later report, and reads at most `store.RETIRED_LISTED` retired images
  however many recent ones it leaves out; a device's `built` report between the look under the queue lock and the
  delete is answered `503`, and so is one while the delete is queued; within a device the images never tried
  come first; a page of reports without a retired image moves the cursor. A build not started on a device below the
  minimum runner version or without `vm.image_build` is in no read of it and placed anew; a started one runs on.
- The executors: more than `store.EXECUTORS_MAX` are cut with a warning (enrolled in batches below the anonymous rate
  limit); one serves until its verification is older than `store.FRESH_S`, in the reads, the placement and a `stored`
  report alike. One whose channel cannot carry an image (a query or a fragment) serves none: as the only executor it
  takes no build and consumes no attempt, beside it a healthy executor that keeps more builds is chosen, the channel is
  reported before any image is published, and a channel that becomes unusable during a build loses the executor.
- The job logs a pass whose placement found the pass lock held by another transaction.
- A start order names the current image with its address only while its executor serves images; a decertified
  executor's image has no address in the reads either, and an address beyond the contracts' bound counts as none, as
  does a channel with a query or a fragment.
- A build whose task is gone is in no device's read.
- While the switch is on, a live build counts as a work unit on its device in the scheduler's occupancy (ADR-1452),
  by its own statement over the partial index whose predicate names exactly the live states; off, nothing of it runs.
  A count runs that statement exactly once, and so does a move's read of the image RAM its own; nothing else in the hub
  runs either.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

import agent_hub.db
from agent_hub import vm_size
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import disk, room
from agent_hub.central import buildrule
from agent_hub.central import store as central_store
from agent_hub.centralbuilds.store import ranked_device, refusal_hold
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.features import LOCAL, VM_LAUNCHER, Switches
from agent_hub.http import limits, timing
from agent_hub.images import jobs, states, store
from agent_hub.launcher import orders
from agent_hub.launcher.models import ADDRESS_MAX
from agent_hub.scheduler import diskroom, load, occupancy, settings
from agent_hub.scheduler.core import Placement
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.images.support import (
    CHANNEL,
    CHANNEL_ROW,
    COMMIT,
    HOST_FREE,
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
from tests.platform.hub.lock_waits import look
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
START_ORDER = (
    "INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at)"
    " VALUES (%s, %s, 'start', %s::jsonb, 'queued', %s, %s) RETURNING id"
)
REFUSAL = (
    "UPDATE hub.vm_image_build SET reason = 'refused', device_id = r.device, placements = 1,"
    " refused = refused || r.device, refused_at = refused_at || r.at"
    " FROM (SELECT %s::uuid AS device, %s::timestamptz AS at) r WHERE id = %s RETURNING id"
)
"""A waiting build a device refused at a given time, as `store._again` writes it (the device, appended with the time of
the refusal to `refused` and `refused_at`)."""
REFUSED_AT = "SELECT refused::text[], refused_at FROM hub.vm_image_build WHERE id = %s"
"""Every device that refused the build and the time of each refusal (`store._again`)."""
GRANT = (
    "INSERT INTO hub.work_start (session_id, caller, ticket, kind, cpus, memory_mib, created_at, expires_at, retry_at,"
    " target) VALUES (%s, %s, %s, 'work', 4, %s, %s, %s, %s, %s) RETURNING session_id"
)
"""An open grant of a work start on its device (a VM of 4 cores, its RAM), as the hub writes one when it grants the
start; no grant time, so it promises no disk (`diskroom.RESERVED_SQL`)."""
HEARTBEAT = "UPDATE hub.device SET capacity = capacity || %s::jsonb, updated_at = %s WHERE id = %s RETURNING id"
"""A heartbeat with a changed capacity as the hub stores it (`agent_hub.stream.presence.heartbeat`)."""
PROMISED_DISK = "UPDATE hub.vm_image_build SET disk_mib = %s WHERE id = %s RETURNING id"
"""The disk a placement admitted on the build's device (`disk_mib`, its reservation there)."""
ENDED = (
    "UPDATE hub.vm_image_build SET state = 'failed', reason = 'exit', ended_at = %s WHERE id = ANY(%s::uuid[])"
    " RETURNING id"
)
"""The builds end, as a device's `failed` report ends them: they hold nothing on their device any more."""
HELD_AUDIT = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
    " AND classid = 0 AND objid = %s AND objsubid = 1"
)
"""Whether the calling backend holds the global audit lock (a one-key advisory lock: `classid` the high and `objid` the
low 32 bits of the key)."""
RETIRED_HISTORY = """
WITH b AS (
  INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, device_id,
    executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at, ordinal)
  SELECT gen_random_uuid(), 'work', lpad(to_hex(n), 40, 'e'), %(task)s::uuid, 4, 3600, 17179869184, 'published',
    %(device)s::uuid, %(executor)s::uuid, 1, lpad(to_hex(n), 64, 'e'), %(size)s, %(now)s, %(now)s, %(now)s, 1000 + n
  FROM generate_series(1, %(count)s) n RETURNING id, sha256, source_commit, ordinal
)
INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal, published_at,
  retired_at)
SELECT sha256, 'work', %(size)s, id, source_commit, %(executor)s::uuid, ordinal, %(now)s,
  %(now)s + ordinal * interval '1 second'
FROM b
"""
"""`count` published images of the kind `work`, each with its build, all retired (the history of a long use, E-66)."""
ENDED_STARTS = """
INSERT INTO hub.launcher_order (id, device_id, kind, spec, state, created_at, expires_at, ended_at)
SELECT gen_random_uuid(), %(device)s::uuid, 'start', jsonb_build_object('vm_id', 'vm-0a1b2c3d', 'image',
  jsonb_build_object('sha256', sha256, 'size_bytes', size_bytes)), 'done', %(now)s, %(now)s + interval '5 minutes',
  %(now)s
FROM hub.vm_image WHERE retired_at IS NOT NULL
"""
"""A start of every retired image on the device, each ended: the device's read may list none of them."""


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


def _report(placing: Placing, device: str, *sha256: str, measured: datetime | None = None) -> None:
    """A launcher report of `device` that names the images `sha256`, received at the hub's clock and measured then or
    at `measured` (the launcher's own clock)."""
    images = ", ".join(f'{{"sha256": "{digest}", "size_bytes": {SIZE}}}' for digest in sha256)
    now = placing.hub.clock()
    placing.world.rows(LAUNCHER_REPORT, device, now, measured or now, f"[{images}]")


def _deletes(placing: Placing, device: str) -> list[tuple[Any, ...]]:
    return placing.world.rows(
        "SELECT spec ->> 'image_sha256' FROM hub.launcher_order WHERE device_id = %s AND kind = 'delete'", device
    )


def _start(placing: Placing, device: str, sha256: str) -> str:
    """A start order queued for `device` that names the image `sha256` as `store.start_image` gives it - begun by the
    launcher or not, its result not reported -; its ID."""
    now = placing.hub.clock()
    spec = json.dumps({"vm_id": "vm-0a1b2c3d", "image": {"sha256": sha256, "size_bytes": SIZE}})
    return str(placing.world.rows(START_ORDER, uuid7(), device, spec, now, now + timedelta(minutes=5))[0][0])


def _end(placing: Placing, order_id: str) -> None:
    """The launcher's result of the order: done at the hub's clock."""
    placing.world.rows(
        "UPDATE hub.launcher_order SET state = 'done', ended_at = %s WHERE id = %s RETURNING id",
        placing.hub.clock(),
        order_id,
    )


def _listed_retired(placing: Placing, device: Actor) -> list[str]:
    """The retired images the device's read (`GET /v1/device/images`) tells it to delete."""
    seen = placing.client(device).get(IMAGES).json()["images"]
    return [image["sha256"] for image in seen if image["state"] == "retired"]


def _other_executor(placing: Placing, channel: str | None = CHANNEL) -> Actor:
    """A second certified central executor, online, that announced images and serves them on `channel` (None: it
    reported no channel, so it serves none)."""
    executor: Actor = placing.central.fleet.platform_device()[0]
    post(placing.central, certificate(placing.central, executor))
    features(placing.central, executor, store.EXECUTOR_FEATURE)
    online(placing.central, executor)
    if channel is not None:
        placing.world.rows(CHANNEL_ROW, executor.id, channel, placing.hub.clock())
    return executor


def _executors(placing: Placing, count: int) -> list[Actor]:
    """`count` more serving executors (`_other_executor`), enrolled in batches below the anonymous rate limit of one
    source, which an enrollment takes (`limits.ANONYMOUS_PER_MINUTE`, `agent_hub.http.pipeline`): the hub's clock
    moves a minute before each batch, which refills the limiter's bucket; then every executor and build device reports
    again at the hub's clock, so none has aged out of the online window."""
    found: list[Actor] = []
    while len(found) < count:
        placing.hub.clock.advance(60)
        batch = min(limits.ANONYMOUS_PER_MINUTE // 2, count - len(found))
        found.extend(_other_executor(placing) for _ in range(batch))
    for executor in found:
        online(placing.central, executor)
    _awake(placing)
    return found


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
    placing.world.rows(REFUSAL, first.id, placing.hub.clock(), build_id)
    assert placing.place() == 1  # at once, on the eligible device that did not refuse it
    assert placing.row(build_id)[2] == second.id
    assert placing.row(build_id)[4] == 2


def test_a_refused_build_goes_at_once_to_an_eligible_device_that_did_not_refuse_it(placing: Placing) -> None:
    """A device's `refused` through its report (`store._again`): the build waits with that device, appended with the
    time of the refusal to the build's refusals, and the next pass places it on the other eligible device at once,
    without waiting for the hold; the placement keeps the refusal, which no later placement moves."""
    build_id = _placed(placing)
    refusing = placing.device_of(build_id)
    other = next(actor for actor in placing.devices if actor.id != refusing.id)
    assert placing.report(refusing, build_id, "failed", reason="refused").json() == {"state": "waiting"}
    assert placing.row(build_id)[:3] == ("waiting", store.REFUSED, refusing.id)
    refusals = [([refusing.id], [placing.hub.clock()])]
    assert placing.world.rows(REFUSED_AT, build_id) == refusals
    assert placing.place() == 1
    assert placing.row(build_id)[2:] == (other.id, placing.executor.id, 2)
    assert placing.world.rows(REFUSED_AT, build_id) == refusals


def test_a_refusal_holds_back_the_only_eligible_device_only_for_the_hold(placing: Placing) -> None:
    """ADR-1774 section 1 point 4, as the central builds hold a refusal (`centralbuilds.store.refusal_hold`): the only
    eligible device refused the build, so it stays out of the build's placements while the refusal lies within the
    hold - whatever tries of the placement came between, which move `checked_at`, never the time of the refusal - and
    once the hold ended it takes the same waiting build: a refusal never keeps a build from its device for good."""
    first, second = placing.devices
    placing.world.rows(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s RETURNING id",
        store.DEVICE_FEATURE,
        second.id,
    )
    build_id = _placed(placing)
    assert placing.row(build_id)[2] == first.id
    assert placing.report(first, build_id, "failed", reason="refused").json() == {"state": "waiting"}
    refused_at = ([first.id], [placing.hub.clock()])
    assert placing.world.rows(REFUSED_AT, build_id) == [refused_at]
    assert placing.place() == 0  # right after the refusal
    placing.hub.clock.advance(refusal_hold() - 1)
    placing.renew()
    assert placing.place() == 0  # the last second of the hold, after a try that moved `checked_at`
    assert _checked(placing, build_id)
    assert placing.row(build_id)[:3] == ("waiting", store.REFUSED, first.id)
    assert placing.world.rows(REFUSED_AT, build_id) == [refused_at]
    placing.hub.clock.advance(1)
    placing.renew()
    assert placing.place() == 1  # the hold ended: the same build goes to its only eligible device again
    assert placing.row(build_id)[:3] == ("placed", None, first.id)
    assert placing.row(build_id)[4] == 2
    assert placing.world.rows(REFUSED_AT, build_id) == [refused_at]  # kept: the hold counts from the refusal


def test_every_device_that_refused_the_build_stays_out_for_its_own_hold(placing: Placing) -> None:
    """Review 2 at 023541ff, as the central builds leave out every device that refused within the hold
    (`centralbuilds.store.refusing`): the first device refuses, the build goes to the second at once, and the second
    refuses a second later. Both stay out of the build's placements while their refusals lie within the hold - the
    first one too, although the row now names the second -, so the build waits and no placement is used up; once the
    first device's hold ended, it takes the build again while the second's still runs."""
    build_id = _placed(placing)
    first = placing.device_of(build_id)
    second = next(actor for actor in placing.devices if actor.id != first.id)
    refused = placing.hub.clock()
    assert placing.report(first, build_id, "failed", reason="refused").json() == {"state": "waiting"}
    assert placing.place() == 1  # at once, on the device that did not refuse it
    assert placing.row(build_id)[2] == second.id
    placing.hub.clock.advance(1)
    placing.renew()
    assert placing.report(second, build_id, "failed", reason="refused").json() == {"state": "waiting"}
    assert placing.world.rows(REFUSED_AT, build_id) == [
        ([first.id, second.id], [refused, refused + timedelta(seconds=1)])
    ]
    assert placing.place() == 0  # both within their holds: the first device is held back as well
    assert placing.row(build_id)[:3] == ("waiting", store.REFUSED, second.id)
    assert placing.row(build_id)[4] == 2
    placing.hub.clock.advance(refusal_hold() - 2)
    placing.renew()
    assert placing.place() == 0  # the last second of the first device's hold
    placing.hub.clock.advance(1)
    placing.renew()
    assert placing.place() == 1  # the first device's hold ended, the second's runs a second longer
    assert placing.row(build_id)[:3] == ("placed", None, first.id)
    assert placing.row(build_id)[4] == 3


def test_the_job_binds_the_hubs_refusal_hold_before_its_placement_reads_it(placing: Placing) -> None:
    """Review 2 at 023541ff, as the central builds' job binds the scheduler settings first
    (`agent_hub.centralbuilds.jobs`): a hub whose hold of a refusal is twice the default keeps the only eligible device
    that refused the build out of the job's pass after the default hold ended, although nothing bound the settings
    before the pass; the pass leaves the hub's hold bound."""
    first, second = placing.devices
    placing.world.rows(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s RETURNING id",
        store.DEVICE_FEATURE,
        second.id,
    )
    build_id = _placed(placing)
    assert placing.report(first, build_id, "failed", reason="refused").json() == {"state": "waiting"}
    settings.unbind()  # a fresh worker: nothing bound yet, so the hold read unbound is the default
    try:
        default = refusal_hold()
        config = dataclasses.replace(placing.hub.config, refusal_hold_seconds=2 * default)
        placing.hub.clock.advance(default + 1)
        placing.renew()
        done = jobs.loop(SimpleNamespace(config=config, pool=placing.hub.pool, clock=placing.hub.clock))
        assert done is not None
        assert done.placed == 0  # the hub's hold runs on: the refusing device stays out
        assert placing.row(build_id)[:3] == ("waiting", store.REFUSED, first.id)
        assert settings.refusal_hold_seconds() == 2 * default
    finally:
        settings.unbind()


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
        assert placing.delete() is None
        assert placing.job() is None
    with _held(placing, "SELECT pg_advisory_xact_lock(%s)", occupancy.LOCK):
        assert placing.place() == 0
    assert placing.place() == 1


@pytest.mark.parametrize("cause", ["no_executor", "placement_lock_held"])
def test_a_waiting_build_another_transaction_holds_is_neither_waited_for_nor_marked_tried(
    placing: Placing, cause: str
) -> None:
    """While no executor serves, or the placement's lock is held, a pass marks the waiting builds it read as tried -
    each only after its claim, which never waits (`_claim`): a build another transaction holds is left as it is, not
    marked, and the pass ends at once; a later pass marks it, or places it once it can."""
    build_id = placing.order()["build"]["id"]
    if cause == "no_executor":
        features(placing.central, placing.executor)  # it announces no images: no executor serves
        held = _held(placing, "SELECT 1 FROM hub.vm_image_build WHERE id = %s FOR UPDATE", build_id)
    else:
        sql = "SELECT pg_advisory_xact_lock(%s) FROM hub.vm_image_build WHERE id = %s FOR UPDATE"
        held = _held(placing, sql, occupancy.LOCK, build_id)
    with held:
        assert placing.place() == 0
        assert not _checked(placing, build_id)
    if cause == "no_executor":
        assert placing.place() == 0
        assert _checked(placing, build_id)
        features(placing.central, placing.executor, store.EXECUTOR_FEATURE)
    assert placing.place() == 1
    assert placing.row(build_id)[0] == "placed"


# --- the admission -------------------------------------------------------------------------------------------------


def test_what_the_live_builds_hold_counts_in_the_next_pass_without_a_new_heartbeat(placing: Placing) -> None:
    """Each device has the RAM of one build of four cores: the first pass places one on each, and the next pass - no
    heartbeat between them, so the reported capacity still names the RAM free - places none, as the live builds hold
    both."""
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "vm_memory_used_mib": CAPACITY["vm_memory_budget_mib"] - 12000})
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=3 - n)) for n in range(3)]
    assert placing.place() == 2
    assert {placing.row(build)[2] for build in builds[:2]} == {actor.id for actor in placing.devices}
    assert placing.place() == 0
    assert placing.row(builds[2])[0] == "waiting"
    assert _checked(placing, builds[2])


def test_the_cpu_decides_a_build_and_a_number_of_vms_never(placing: Placing) -> None:
    """ADR-2928: a device whose free CPU holds fewer than the build's four cores takes none; with the CPU free it takes
    the build although its report counts no free VM."""
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "cpus": 8}, load=(60, 10))  # 3.2 cores free
    build = _row(placing, store.WAITING)
    assert placing.place() == 0
    assert placing.row(build)[0] == "waiting"
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "cpus": 8}, load=(10, 10))
    assert placing.place() == 1
    assert placing.row(build)[0] == "placed"


def test_the_cores_of_a_placed_build_count_until_a_heartbeat_after_its_start(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both devices have exactly the free cores of one build. Of three builds one pass places one on each and the next
    pass, with new heartbeats that still show the cores free, none: the VM does not run yet. Once a heartbeat came
    after a build's start, the reported use holds its cores."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)

    def report() -> None:
        for device in placing.devices:
            placing.desk.online(device, {**MEASURED, "cpus": 8}, load=(50, 10))  # four of eight cores free

    report()
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=3 - n)) for n in range(3)]
    assert placing.place() == 2
    assert {placing.row(build)[2] for build in builds[:2]} == {actor.id for actor in placing.devices}
    placing.hub.clock.advance(1)
    report()
    assert placing.place() == 0
    assert placing.row(builds[2])[0] == "waiting"
    holder = placing.device_of(builds[0])
    assert placing.report(holder, builds[0], "started").json() == {"state": "started"}
    assert placing.place() == 0  # started, but no heartbeat since
    placing.hub.clock.advance(1)
    report()
    assert placing.place() == 1
    assert placing.row(builds[2])[2] == holder.id


def test_a_device_whose_class_offers_no_such_vm_or_whose_ram_is_short_takes_none(placing: Placing) -> None:
    """The size of the build counts against the class table of each device (`vm_size`): the class sold offers no VM of
    16 cores, and a device whose free RAM is below the size's RAM takes no build of it."""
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


def _ram_for_one(placing: Placing) -> int:
    """Heartbeats of both build devices whose free RAM holds one VM of 4 cores of their class and not two
    (`memory_free_mib`, `Capacity.host_free_mib`), every other figure as `MEASURED`; the RAM of that VM."""
    need = vm_size.memory_mib(4, "M6", CAPACITY["vm_memory_budget_mib"])
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "memory_free_mib": need + need // 2})
    return need


def _ram_admits(placing: Placing, device: Actor, need: int) -> bool:
    """Whether the hub's admission of RAM lets a VM of `need` MiB onto `device` now, as a work start, a placed run or a
    placed work VM judges its target (`room.has_room` with everything booked there, `room.booked_mib`, on the
    workgroup's candidate with its reservations read at the hub's clock, `load.candidates`)."""
    now = placing.hub.clock()
    with placing.hub.pool.connection() as connection:
        found = load.candidates(connection, placing.desk.wg, now, placing.hub.config.device_online_seconds, run=True)
        item = next(candidate for candidate in found if candidate.device_id == device.id)
        return room.has_room(item, need, room.booked_mib(connection, device.id, now))


def test_an_image_build_placed_since_the_last_heartbeat_holds_its_ram_for_every_admission(placing: Placing) -> None:
    """ADR-1774 section 1 point 3 (REVIEW.md, "A choice that ignores starts in flight"): both devices hold the disk of
    many builds but the RAM of one VM. The first build's RAM (`memory_mib`) counts on its device without a heartbeat
    (`Reserved.image_memory_mib` in `room.has_room`), so the second build of the pass goes to the other device, a third
    finds room on neither, and a work start's admission of RAM finds none on the build's device either; once the device
    reported the build VM started and a heartbeat after that shows it, its report holds the VM's RAM."""
    need = _ram_for_one(placing)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=3 - n)) for n in range(3)]
    assert placing.place() == 2  # one on each device
    holder, other = placing.device_of(builds[0]), placing.device_of(builds[1])
    assert holder.id != other.id
    assert placing.world.rows("SELECT memory_mib FROM hub.vm_image_build WHERE id = %s", builds[0]) == [(need,)]
    assert not _ram_admits(placing, holder, need)  # a work start beside the build: no room for its VM
    assert placing.place() == 0  # nor for the third build, on either device
    assert placing.row(builds[2])[0] == "waiting"
    assert placing.report(holder, builds[0], "started").json() == {"state": "started"}
    assert not _ram_admits(placing, holder, need)  # started, but no heartbeat since: its report lacks the VM
    placing.hub.clock.advance(1)
    _ram_for_one(placing)  # heartbeats after the start: the reported RAM holds the build VM
    assert _ram_admits(placing, holder, need)
    assert not _ram_admits(placing, other, need)  # the other build has not started there
    assert placing.place() == 1
    assert placing.row(builds[2])[2] == holder.id


def test_a_move_picked_after_a_build_placed_between_plan_and_pick_counts_the_builds_ram(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 at 023541ff, a build placed between plan and pick: a move's plan judges its candidates before the
    placement lock (`room.plan`, which `room.pick` and `balance.consider` take). The job places an image build on the
    move's target after the plan, so the pick under the lock reads the build's RAM again (`room.with_image_memory`)
    and finds no room for the task beside it; with the switch `central_images` off nothing of it is read (no
    statement), and the pick judges as before."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    first, second = placing.devices
    need = _ram_for_one(placing)
    now, online = placing.hub.clock(), placing.hub.config.device_online_seconds
    with placing.hub.pool.connection() as connection:  # the plan, before the lock and before the build
        found = load.candidates(connection, placing.desk.wg, now, online, run=True)
        [(target, fit)] = room.eligible([item for item in found if item.device_id == second.id], now)
        model = load.task_model(connection, placing.task)
    assert room.has_room(target, need, 0)  # the plan sees room for the task on the target
    placement = Placement(second.id, target.estimate_ms(fit))
    plan = room.Plan(str(placing.task), first.id, need, (placement,), (target,), model)
    placing.world.rows(
        "UPDATE hub.device SET features = array_remove(features, %s) WHERE id = %s RETURNING id",
        store.DEVICE_FEATURE,
        first.id,
    )
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1  # the job places the build on the target between the plan and the pick
    assert placing.row(build_id)[2] == second.id
    with placing.hub.pool.connection() as connection, connection.transaction():
        [read] = room.with_image_memory(connection, [target])
        assert (read.reserved.image_memory_mib, read.reserved.image_cpus) == (need, 4)
        assert room.pick(connection, plan, now) is None  # the build's RAM leaves no room for the task
    monkeypatch.setitem(occupancy._bound, "central_images", False)
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert room.with_image_memory(connection, [target]) == [target]
        assert room.pick(connection, plan, now) == placement  # switched off: the judgement before


def test_a_move_picked_after_a_build_took_the_targets_free_cores_goes_nowhere(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #3196: the target has RAM for the task beside a build placed after the plan, but its four free cores
    are the build's; the pick finds no room by the CPU alone, and with the switch `central_images` off it picks as
    before."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    first, second = placing.devices
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "cpus": 8}, load=(50, 10))  # four of eight cores free
    now, online = placing.hub.clock(), placing.hub.config.device_online_seconds
    with placing.hub.pool.connection() as connection:  # the plan, before the lock and before the build
        found = load.candidates(connection, placing.desk.wg, now, online, run=True)
        [(target, fit)] = room.eligible([item for item in found if item.device_id == second.id], now)
        model = load.task_model(connection, placing.task)
    placement = Placement(second.id, target.estimate_ms(fit))
    plan = room.Plan(str(placing.task), first.id, 1024, (placement,), (target,), model)
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert room.pick(connection, plan, now) == placement
    _row(placing, states.PLACED, cpus=4, device=second.id, executor=placing.executor.id)
    with placing.hub.pool.connection() as connection, connection.transaction():
        [read] = room.with_image_memory(connection, [target])
        assert read.reserved.image_cpus == 4
        assert room.has_room(read, 1024, 0)  # by its RAM the target still holds the task
        assert room.pick(connection, plan, now) is None
    monkeypatch.setitem(occupancy._bound, "central_images", False)
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert room.pick(connection, plan, now) == placement


def test_an_image_build_is_not_placed_beside_a_start_granted_since_the_last_heartbeat(placing: Placing) -> None:
    """ADR-1774 section 1 point 3: a work start granted on a device since its last heartbeat (an open grant) holds its
    RAM (`store._booking`: `starts._offering`, `room.booked_many`) - here all the RAM the device reports free, so a
    build fits beside it by no figure. A build device reports its measured disk and its free RAM, so it may hold several
    starts at once (`starts.several`, ML-15) and only the grant's RAM keeps the build off it: the build goes to the
    other eligible device; while that one is held back after a refusal, the next build waits, and once the grant closed
    it goes to the first device."""
    first, second = placing.devices
    _task, session = placing.desk.started()
    now = placing.hub.clock()
    expires = now + timedelta(minutes=2)
    placing.world.rows(GRANT, session, first.id, f"{1:016x}", HOST_FREE, now, expires, now, first.id)
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == second.id
    later = _row(placing, store.WAITING, cpus=4)
    placing.world.rows(REFUSAL, second.id, placing.hub.clock(), later)
    assert placing.place() == 0  # the first device holds the grant, the second refused the build
    assert placing.row(later)[0] == "waiting"
    closing = "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE session_id = %s RETURNING seq"
    placing.world.rows(closing, now, session)  # as the hub closes a grant (`starts._close`, `work_start_check`)
    assert placing.place() == 1
    assert placing.row(later)[2] == first.id


@pytest.mark.parametrize(("over_mib", "placed"), [(0, 1), (1, 0)], ids=["room_for_both", "one_mib_short"])
def test_an_image_build_is_placed_beside_an_open_grant_where_the_room_holds_both(
    placing: Placing, over_mib: int, placed: int
) -> None:
    """ML-15 beside ADR-1774 section 1 point 3: a build device reports its measured disk and its free RAM, so it may
    hold several starts at once (`starts.several`, `starts._offering`) and an open grant on it keeps a build off only by
    its RAM. The grant leaves exactly the build VM's RAM free (`room.has_room` with `room.booked_many`): the build is
    placed beside it; one MiB more and it is not. The other device refused the build a moment ago, so only the device
    with the grant can take it."""
    first, second = placing.devices
    need = vm_size.memory_mib(4, "M6", CAPACITY["vm_memory_budget_mib"])
    _task, session = placing.desk.started()
    now = placing.hub.clock()
    # the session waits longer for its VM than its reservation holds, so only the grant counts
    waited = now - diskroom.PENDING - timedelta(seconds=1)
    placing.world.rows("UPDATE hub.session SET placed_at = %s WHERE id = %s RETURNING id", waited, session)
    granted = HOST_FREE - need + over_mib
    placing.world.rows(GRANT, session, first.id, f"{1:016x}", granted, now, now + timedelta(minutes=2), now, first.id)
    build_id = _row(placing, store.WAITING, cpus=4)
    placing.world.rows(REFUSAL, second.id, placing.hub.clock(), build_id)
    assert placing.place() == placed
    if placed:
        assert placing.row(build_id)[2] == first.id
        assert placing.world.rows("SELECT memory_mib FROM hub.vm_image_build WHERE id = %s", build_id) == [(need,)]
    else:
        assert placing.row(build_id)[0] == "waiting"


def _figures(placing: Placing, free_mib: int) -> dict[str, Any]:
    """The capacity of a heartbeat that measures `free_mib` free in the container above its reserve
    (`diskroom.reserve_mib`, DISK-FREE.md) at the hub's clock, with the time of the measurement
    (`diskroom.MEASURED_AT`)."""
    now = placing.hub.clock()
    free_mib += diskroom.reserve_mib()
    measured = {disk.CONTAINER_FREE: free_mib, disk.CONTAINER_GROWTH: 0, diskroom.MEASURED_AT: int(now.timestamp())}
    return {**MEASURED, **measured}


def _disk(placing: Placing, device: Actor, free_mib: int) -> dict[str, Any]:
    """A heartbeat of `device` that measures `free_mib` (`_figures`), stored as the hub stores it: with the device's
    `updated_at`, which moves with every changed capacity (`agent_hub.stream.presence.heartbeat`); its capacity."""
    figures, now = _figures(placing, free_mib), placing.hub.clock()
    placing.desk.online(device, figures)
    placing.world.rows("UPDATE hub.device SET updated_at = %s WHERE id = %s RETURNING id", now, device.id)
    return figures


def _beat(placing: Placing, seconds: int, free_mib: int) -> list[dict[str, Any]]:
    """`seconds` later: a measured heartbeat of the first build device with `free_mib` free and of the second with none
    (`_disk`), and a heartbeat of the executor, which the placement's verification of the executors finds online; the
    two capacities."""
    placing.hub.clock.advance(seconds)
    first, second = placing.devices
    found = [_disk(placing, first, free_mib), _disk(placing, second, 0)]
    online(placing.central, placing.executor)
    return found


def _same(placing: Placing, seconds: int, figures: list[dict[str, Any]]) -> None:
    """`seconds` later: heartbeats of the build devices that report the capacities `figures` unchanged - so neither the
    stored capacity nor `updated_at` moves - and of the executor."""
    placing.hub.clock.advance(seconds)
    for device, capacity in zip(placing.devices, figures, strict=True):
        placing.desk.online(device, capacity)
    online(placing.central, placing.executor)


# --- the plan before the placement's lock -------------------------------------------------------------------------


def _between_plan_and_lock(monkeypatch: pytest.MonkeyPatch, write: Callable[[], object]) -> list[bool]:
    """Run `write` - a write of another connection, committed - once, after the placement pass read its plans and
    right before it tries the placement's lock (`occupancy.try_lock`); the list it returns names
    that it ran."""
    real = occupancy.try_lock
    ran: list[bool] = []

    def hooked(connection: Any) -> bool:
        if not ran:
            ran.append(True)
            write()
        return real(connection)

    monkeypatch.setattr(occupancy, "try_lock", hooked)
    return ran


def _grant(placing: Placing, session: str, device: Actor, number: int) -> None:
    """An open grant of a work start of `session` on `device` (`GRANT`), as the hub writes one when it grants it, that
    books all the RAM the device reports free (`HOST_FREE`): a build device may hold several starts at once
    (`starts.several`, ML-15), so only the grant's RAM keeps a build off it."""
    now = placing.hub.clock()
    later = now + timedelta(minutes=2)
    placing.world.rows(GRANT, session, device.id, f"{number:016x}", HOST_FREE, now, later, now, device.id)


def _live(placing: Placing, device: Actor, disk_mib: int | None = None) -> str:
    """A live build placed on `device` with the serving executor that has not started, with the disk its placement
    promised there (`disk_mib`, none by default); its ID."""
    build_id = _row(placing, "placed", device=device.id, executor=placing.executor.id)
    if disk_mib is not None:
        placing.world.rows(PROMISED_DISK, disk_mib, build_id)
    return build_id


def test_a_start_granted_between_plan_and_lock_keeps_the_build_off_its_device(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass plans before the placement's lock (`load.candidates`) and judges the plan after it: a work start granted
    on the first device between the two - another connection, committed - books its RAM (`_grant`; `store._booking`,
    read after the lock), so the build goes to the second device; a start granted on the second one as well leaves the
    next build without a device, marked tried."""
    first, second = placing.devices
    _task, session = placing.desk.started()
    build_id = _row(placing, store.WAITING, cpus=4)
    ran = _between_plan_and_lock(monkeypatch, lambda: _grant(placing, session, first, 1))
    assert placing.place() == 1
    assert ran
    assert placing.row(build_id)[2] == second.id
    _task, other = placing.desk.started()
    later = _row(placing, store.WAITING, cpus=4)
    ran = _between_plan_and_lock(monkeypatch, lambda: _grant(placing, other, second, 2))
    assert placing.place() == 0
    assert ran
    assert placing.row(later)[0] == "waiting"
    assert _checked(placing, later)


PAUSED = (
    "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_pause_reason = 'maintenance'"
    " WHERE id = %s RETURNING id"
)
"""Close a device for new sessions, as a platform operator does (`PUT /v1/platform/devices/{id}/pause`)."""
DECERTIFIED = "UPDATE hub.device SET state = 'decertified' WHERE id = %s RETURNING id"
"""A device that is no longer active (`load.ASSIGNED`: `d.state = 'active'`)."""
UNASSIGNED = (
    "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE wg_id = %s AND device_id = %s RETURNING device_id"
)
"""A device unassigned from the workgroup (`load.current_sql`: `a.unassigned_seq IS NULL`)."""
DISCONNECTED = "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s RETURNING device_id"
"""A device whose connection ended (`load.current_sql`: `p.disconnected_at IS NULL`)."""


def _closed(placing: Placing, device: Actor, how: str) -> None:
    """Take `device` out of the workgroup's online candidates by `how`: `paused`, `decertified`, `unassigned` or
    `disconnected`."""
    if how == "paused":
        placing.world.rows(PAUSED, placing.hub.clock(), str(uuid7()), device.id)
    elif how == "decertified":
        placing.world.rows(DECERTIFIED, device.id)
    elif how == "unassigned":
        placing.world.rows(UNASSIGNED, placing.desk.wg, device.id)
    else:
        placing.world.rows(DISCONNECTED, placing.hub.clock(), device.id)


@pytest.mark.parametrize("how", ["paused", "decertified", "unassigned", "disconnected"])
def test_a_device_closed_between_plan_and_lock_takes_no_build(
    placing: Placing, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The plan names both devices; a device paused by an operator, no longer active, unassigned from the workgroup or
    disconnected between the plan and the lock - another connection, committed - is left out after the lock
    (`load.current` in `ranked_device` with `found`), as a read of the candidates now would leave it out: the build
    goes to the other device, and once both are closed the next build waits, marked tried."""
    first, second = placing.devices
    build_id = _row(placing, store.WAITING, cpus=4)
    ran = _between_plan_and_lock(monkeypatch, lambda: _closed(placing, first, how))
    assert placing.place() == 1
    assert ran
    assert placing.row(build_id)[2] == second.id
    later = _row(placing, store.WAITING, cpus=4)
    ran = _between_plan_and_lock(monkeypatch, lambda: _closed(placing, second, how))
    assert placing.place() == 0
    assert ran
    assert placing.row(later)[:2] == ("waiting", None)
    assert _checked(placing, later)


def test_a_disk_promise_committed_between_plan_and_lock_is_never_overbooked(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first device holds the disk of one and a half builds, the second none. Between the plan and the lock another
    transaction commits a promise of the disk of one build on the first device (a live build placed there that has not
    started, `diskroom.IMAGE_RESERVED_SQL`): the reservations are read after the lock by the pass's `diskroom.Reads`
    (`ranked_device` with `found` and `reads`), so the build is not placed and marked tried; once that promise ended,
    the next pass places it there."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    _beat(placing, 1, need + need // 2)
    build_id = _row(placing, store.WAITING, cpus=4)
    promised: list[str] = []
    ran = _between_plan_and_lock(monkeypatch, lambda: promised.append(_live(placing, first, need)))
    assert placing.place() == 0
    assert ran
    assert placing.row(build_id)[:2] == ("waiting", None)
    assert _checked(placing, build_id)
    placing.world.rows(ENDED, placing.hub.clock(), promised)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == first.id


def test_the_second_build_of_a_pass_counts_the_disk_of_the_first(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first device holds the disk of one and a half builds, the second none, and the first has the CPU and the
    RAM of both. The first build of the pass is placed on the first device; the second one is ranked in the next
    transaction, whose reservations, read after the placement's lock, count the first one's disk there
    (`diskroom.IMAGE_RESERVED_SQL`), so it waits, marked tried."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    _beat(placing, 1, need + need // 2)
    older = placing.hub.clock() - timedelta(seconds=2)
    builds = [_row(placing, store.WAITING, cpus=4, created=older + timedelta(seconds=n)) for n in range(2)]
    assert placing.place() == 1
    assert placing.row(builds[0])[:3] == ("placed", None, first.id)
    assert placing.row(builds[1])[:2] == ("waiting", None)
    assert _checked(placing, builds[1])


def test_a_call_that_waits_for_the_audit_lock_gets_it_between_two_builds_of_a_pass(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard of ADR-1191 section 3 for the span under the lock: a pass that places two builds holds the audit lock
    for one build at a time. A transaction that waits for the lock behind the first build (`pg_blocking_pids`) has it
    once that build is committed - it finds the first build placed and the second one still waiting -, never only after
    the whole pass; the pass, which never waits for the lock, is held before its second transaction until then."""
    older = placing.hub.clock() - timedelta(seconds=2)
    builds = [_row(placing, store.WAITING, cpus=4, created=older + timedelta(seconds=n)) for n in range(2)]
    real_lock, real_pass = occupancy.try_lock, store.place_pass
    seen: list[list[str]] = []

    def waits() -> None:
        with placing.hub.pool.connection() as other, other.transaction():
            other.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            found = "SELECT state FROM hub.vm_image_build WHERE id = ANY(%s::uuid[]) ORDER BY created_at"
            seen.append([str(row[0]) for row in other.execute(found, (builds,)).fetchall()])

    waiting = threading.Thread(target=waits, daemon=True)

    def hooked(connection: Any) -> bool:
        taken = real_lock(connection)
        if waiting.ident is None:
            assert taken
            waiting.start()
            deadline = time.monotonic() + 20
            blocked = "SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))"
            with placing.hub.pool.connection() as probe:
                while look(probe, blocked, (connection.info.backend_pid,)) == 0:
                    assert time.monotonic() < deadline, "the other transaction never waited for the pass"
                    time.sleep(0.001)
        return taken

    def step(connection: Any, **values: Any) -> int | None:
        if waiting.ident is not None:  # the pass's second transaction: the waiting one had its turn before it
            waiting.join(20)
        return real_pass(connection, **values)

    monkeypatch.setattr(occupancy, "try_lock", hooked)
    monkeypatch.setattr(store, "place_pass", step)
    assert placing.place() == 2
    assert seen == [["placed", "waiting"]]


def test_a_pass_that_loses_the_pass_lock_between_two_builds_keeps_the_first(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another pass takes the pass lock between the two transactions of the placement (the real lock, held in another
    connection during the second one): the pass ends with the first build placed and counted, and the second one stays
    untouched for the next pass."""
    older = placing.hub.clock() - timedelta(seconds=2)
    builds = [_row(placing, store.WAITING, cpus=4, created=older + timedelta(seconds=n)) for n in range(2)]
    real = store.place_pass
    counts: list[int | None] = []

    def step(connection: Any, **values: Any) -> int | None:
        if not counts:
            counts.append(real(connection, **values))
        else:
            with _held(placing, "SELECT pg_advisory_xact_lock(%s)", store.LOCK):
                counts.append(real(connection, **values))
        return counts[-1]

    monkeypatch.setattr(store, "place_pass", step)
    assert placing.place() == 1
    assert counts == [1, None]
    assert [placing.row(build)[0] for build in builds] == ["placed", "waiting"]
    assert not _checked(placing, builds[1])
    monkeypatch.undo()
    assert placing.place() == 1


def test_a_pass_tries_each_waiting_build_once(placing: Placing, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass that finds one build it cannot place ends after it: the build is not ranked a second time in the same
    pass, although the bound `PLACE_LIMIT` leaves room for another one."""
    for device in placing.devices:
        placing.desk.online(device, {**MEASURED, "cpus": 8}, load=(60, 10))  # 3.2 cores free
    build = _row(placing, store.WAITING, cpus=4)
    real, plans = load.candidates, []

    def counted(*args: Any, **kwargs: Any) -> Any:
        plans.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(load, "candidates", counted)
    assert placing.place() == 0
    assert len(plans) == 1
    assert _checked(placing, build)


def test_a_ranking_sized_by_the_held_builds_needs_the_reads_of_its_lock(placing: Placing) -> None:
    """`ranked_device` with `sized` (the images' placement) and without `reads` is refused with a ValueError before it
    reads anything: the disk reservations of the caller's hold of the placement lock are never read anew per call."""
    with placing.hub.pool.connection() as connection, pytest.raises(ValueError, match="sized goes only with the reads"):
        ranked_device(
            connection,
            placing.desk.wg,
            4,
            store.DEVICE_FEATURE,
            now=placing.hub.clock(),
            online_seconds=placing.hub.config.device_online_seconds,
            sized={},
        )


def test_work_placed_between_plan_and_lock_ranks_the_devices_by_their_counts_after_the_lock(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1452: the second device carries one work unit, the first none, so a build goes to the first. Between the
    plan and the lock of the next pass another transaction places two units on the first device (live builds, which
    the occupancy counts while the switch is on): the occupancy is read after the lock (`load.refreshed`), so the build
    goes to the second device, which now carries fewer."""
    monkeypatch.setitem(occupancy._bound, "central_images", True)
    first, second = placing.devices
    _live(placing, second)
    control = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1
    assert placing.row(control)[2] == first.id  # nothing between plan and lock: the device that carries fewer
    placing.world.rows(ENDED, placing.hub.clock(), [control])
    build_id = _row(placing, store.WAITING, cpus=4)
    ran = _between_plan_and_lock(monkeypatch, lambda: [_live(placing, first) for _ in range(2)])
    assert placing.place() == 1
    assert ran
    assert placing.row(build_id)[2] == second.id


def test_a_plan_none_of_whose_candidates_fits_any_more_waits_for_the_next_pass(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A work start granted on each device between the plan and the lock leaves no planned candidate that fits: both
    builds are marked tried and not ranked again - the workgroup's candidates are read once per build and pass, never a
    second time under the lock - and once the grants closed the next pass places both."""
    sessions = [placing.desk.started()[1] for _ in placing.devices]
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    real, reads = load.candidates, []

    def counted(*args: Any, **kwargs: Any) -> Any:
        reads.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(load, "candidates", counted)
    pairs = list(zip(sessions, placing.devices, strict=True))

    def granted() -> None:
        for number, (session, device) in enumerate(pairs, 1):
            _grant(placing, session, device, number)

    ran = _between_plan_and_lock(monkeypatch, granted)
    assert placing.place() == 0
    assert ran
    assert len(reads) == 2
    assert [placing.row(build)[0] for build in builds] == ["waiting", "waiting"]
    assert [_checked(placing, build) for build in builds] == [True, True]
    closing = "UPDATE hub.work_start SET closed_at = %s, target = NULL WHERE session_id = ANY(%s::uuid[]) RETURNING seq"
    placing.world.rows(closing, placing.hub.clock(), sessions)
    assert placing.place() == 2
    assert len(reads) == 4


def test_the_pass_holds_no_audit_lock_while_it_reads_the_candidates(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard of ADR-1191 section 3: while the pass reads its workgroup's candidates (`load.candidates`) its own
    backend holds no global audit lock (`pg_locks` of `pg_backend_pid()`), so no call that appends an audit row waits
    for that read; it holds the lock when it judges the plan (`load.refreshed`)."""
    real_candidates, real_refreshed = load.candidates, load.refreshed
    while_reading: list[int] = []
    while_judging: list[int] = []

    def held(connection: Any) -> int:
        row = connection.execute(HELD_AUDIT, (AUDIT_LOCK,)).fetchone()
        assert row is not None
        return int(row[0])

    def candidates(connection: Any, *args: Any, **kwargs: Any) -> Any:
        while_reading.append(held(connection))
        return real_candidates(connection, *args, **kwargs)

    def refreshed(connection: Any, *args: Any, **kwargs: Any) -> Any:
        while_judging.append(held(connection))
        return real_refreshed(connection, *args, **kwargs)

    monkeypatch.setattr(load, "candidates", candidates)
    monkeypatch.setattr(load, "refreshed", refreshed)
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1
    assert while_reading == [0]
    assert while_judging
    assert set(while_judging) == {1}
    assert placing.row(build_id)[0] == "placed"


def test_a_device_without_measured_disk_figures_takes_no_build(
    placing: Placing, caplog: pytest.LogCaptureFixture
) -> None:
    """A device that reports no disk figure, or only the legacy room (`workvm_disk_room_mib`, which `disk.judge` admits
    without the hub's reservations), takes no build, whatever room it names: no reservation could hold the build's disk
    there, so two builds could be promised the same disk (`ranked_device` with `sized`). The build says why it waits:
    the reason `unmeasured_disk` in the operator's read (`GET /v1/platform/images`) and one log line per pass. Measured
    figures admit it, and the reason goes."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    first, second = placing.devices
    placing.desk.online(first, CAPACITY)
    placing.desk.online(second, {**CAPACITY, disk.ROOM: 1024 * 1024})
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0
    assert placing.row(build_id)[:2] == ("waiting", store.UNMEASURED_DISK)
    listed = placing.hub.root.get(LISTING).json()["builds"]
    assert [(build["id"], build["reason"]) for build in listed] == [(build_id, store.UNMEASURED_DISK)]
    assert f"images.placement unmeasured build={build_id} devices=2" in caplog.text
    _disk(placing, second, disk.need_mib(4, "M6"))
    assert placing.place() == 1
    assert placing.row(build_id)[:3] == ("placed", None, second.id)


def test_a_device_without_the_disk_of_the_build_takes_none(placing: Placing) -> None:
    """The disk of the build VM's clone in the device's class counts against the measured figures, as for a placed test
    run (`capacity.disk.judge`): a device a MiB short takes no build, whatever its CPU and RAM; one with exactly the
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


def test_a_started_build_keeps_its_promise_while_no_measurement_covers_its_start(placing: Placing) -> None:
    """A started build whose device goes on reporting - fresh heartbeats - but no new measurement keeps its disk
    promised, also beyond the floor of the other reservations (`diskroom.WINDOW`): its build VM exists, and only a
    measurement after its start holds that VM's disk. That measurement reports exactly the second build's disk free,
    so only the released promise lets the second build in."""
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    figures = _beat(placing, 1, need + need // 2)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    assert placing.place() == 1
    assert placing.row(builds[0])[2] == first.id
    placing.hub.clock.advance(1)
    assert placing.report(first, builds[0], "started").json() == {"state": "started"}
    for _ in range(3):  # 15 minutes of heartbeats without a new measurement
        _same(placing, int(diskroom.WINDOW.total_seconds()) // 2, figures)
        assert placing.place() == 0
        assert placing.row(builds[1])[0] == "waiting"
    _beat(placing, 1, need)  # measured after the start: the first build's VM is in it
    assert placing.place() == 1
    assert placing.row(builds[1])[2] == first.id


def test_a_heartbeat_between_the_reads_of_the_figures_and_of_the_reservations_admits_nothing(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement reads a device's figures and then its reservations, two statements: a heartbeat that commits
    between them - another connection, really committed - with a measurement after a build's start drops that build's
    promise from the reservations, while the figures read before still name the free disk before its VM took it. The
    device takes nothing in that pass (`Reserved.image_figures`); the next pass judges the new measurement, and a
    measurement with room for the second build admits it."""
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    figures = _beat(placing, 1, need + need // 2)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    assert placing.place() == 1
    placing.hub.clock.advance(1)
    assert placing.report(first, builds[0], "started").json() == {"state": "started"}
    _same(placing, int(diskroom.SKEW.total_seconds()) + 2, figures)
    real, armed = diskroom.reservations, [True]

    def raced(connection: Any, devices: Any, now: Any, **values: Any) -> Any:
        if armed:  # the device's next heartbeat: half a build free, measured after the start
            armed.clear()
            now_s = int(placing.hub.clock().timestamp())
            changed = json.dumps({disk.CONTAINER_FREE: diskroom.reserve_mib() + need // 2, diskroom.MEASURED_AT: now_s})
            placing.world.rows(HEARTBEAT, changed, placing.hub.clock(), first.id)
        return real(connection, devices, now, **values)

    monkeypatch.setattr(diskroom, "reservations", raced)
    assert placing.place() == 0
    assert not armed
    assert placing.row(builds[1])[0] == "waiting"
    assert placing.place() == 0  # the new measurement holds the started build's VM: half a build is free
    _beat(placing, 1, need)
    assert placing.place() == 1
    assert placing.row(builds[1])[2] == first.id


def test_a_heartbeat_that_changes_only_the_clone_base_between_the_two_reads_admits_nothing(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every disk figure the judgement reads is stamped, not only the measured ones (`diskroom.STAMPED`): a heartbeat
    that commits between the reads of a device's figures and of its reservations - another connection, really
    committed - and changes only the clone base (`workvm_disk_base_mib`) to more than the device's free disk admits
    nothing in that pass, though the figures read before name a clone that fits; the next pass judges the new base,
    whose clone does not fit either, and once the base is gone again the build is placed."""
    need = disk.need_mib(4, "M6")
    first = placing.devices[0]
    _beat(placing, 1, 2 * need)
    build_id = _row(placing, store.WAITING, cpus=4)
    real, armed = diskroom.reservations, [True]

    def raced(connection: Any, devices: Any, now: Any, **values: Any) -> Any:
        if armed:  # the device's next heartbeat: only the clone base changed, beyond the free disk
            armed.clear()
            placing.world.rows(HEARTBEAT, json.dumps({disk.BASE: 2 * need + 1}), placing.hub.clock(), first.id)
        return real(connection, devices, now, **values)

    monkeypatch.setattr(diskroom, "reservations", raced)
    assert placing.place() == 0
    assert not armed
    assert placing.row(build_id)[:2] == ("waiting", None)
    assert placing.place() == 0  # judged by the new base: its clone is larger than the free disk
    _beat(placing, 1, 2 * need)  # a heartbeat without the base: the clone is the class disk again
    assert placing.place() == 1
    assert placing.row(build_id)[2] == first.id


def test_a_heartbeat_without_the_time_of_its_measurement_never_ends_a_started_builds_promise(placing: Placing) -> None:
    """A device whose disk figures name no time of measurement (`diskroom.MEASURED_AT`) keeps a started build's disk
    promised (`diskroom.IMAGE_RESERVED_SQL`): its `updated_at` moves with every changed capacity - here a heartbeat that
    changes only a counter that is no disk figure (`sessions_active`), long after the start - and says nothing about
    what the disk figures hold. A measurement that names its time after the start and reports exactly the second
    build's disk free lets the second build in."""
    need = disk.need_mib(4, "M6")
    first, second = placing.devices
    found = _beat(placing, 1, 0)
    unstamped = {key: value for key, value in found[0].items() if key != diskroom.MEASURED_AT}
    unstamped[disk.CONTAINER_FREE] = diskroom.reserve_mib() + need + need // 2
    placing.desk.online(first, unstamped)
    builds = [_row(placing, store.WAITING, created=placing.hub.clock() - timedelta(seconds=2 - n)) for n in range(2)]
    assert placing.place() == 1
    assert placing.row(builds[0])[2] == first.id
    placing.hub.clock.advance(1)
    assert placing.report(first, builds[0], "started").json() == {"state": "started"}
    placing.hub.clock.advance(int(diskroom.WINDOW.total_seconds()))
    placing.desk.online(first, {**unstamped, "sessions_active": 1})  # a fresh heartbeat with a changed counter
    moved = placing.hub.clock()
    placing.world.rows("UPDATE hub.device SET updated_at = %s WHERE id = %s RETURNING id", moved, first.id)
    placing.desk.online(second, found[1])
    online(placing.central, placing.executor)
    assert placing.place() == 0
    assert placing.row(builds[1])[0] == "waiting"
    _beat(placing, 1, need)  # measured, with its time, after the start: the first build's VM is in it
    assert placing.place() == 1
    assert placing.row(builds[1])[2] == first.id


def test_a_build_records_a_disk_beyond_the_range_of_a_four_byte_integer(placing: Placing) -> None:
    """The clone of a build takes at least the clone base a device reports (`capacity.disk.clone_mib`), which the
    scheduler reads up to the largest `count` (2^53 - 1 MiB, `counters.count`): `disk_mib` is a `bigint`, so a device
    that reports the largest free disk and all of it above its reserve as that base takes the build, and the build
    records exactly that disk."""
    largest = 2**53 - 1 - diskroom.reserve_mib()
    first = placing.devices[0]
    _beat(placing, 1, 0)
    placing.desk.online(first, {**_figures(placing, largest), disk.BASE: largest})
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == first.id
    assert placing.world.rows("SELECT disk_mib FROM hub.vm_image_build WHERE id = %s", build_id) == [(largest,)]


def test_the_reason_of_a_waiting_build_is_written_once_kept_for_a_refusal_and_cleared_by_a_measured_pass(
    placing: Placing, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """`store._waits`, each branch: a second pass that still finds devices without measured disk figures writes the
    reason `unmeasured_disk` the build already carries no second time, and logs it again; a build a device refused
    keeps `refused` - the device that refused it stays out of its placements within the hold of a refusal - while
    another device lacks the figures, and is logged; a pass in which every device reports measured figures but none has
    the build's disk clears the reason, while the build keeps waiting, and leaves the refusal as it is."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    real = store._write
    written: list[tuple[str, dict[str, Any]]] = []

    def spy(connection: Any, build: Any, **changed: Any) -> Any:
        written.append((str(build.id), changed))
        return real(connection, build, **changed)

    monkeypatch.setattr(store, "_write", spy)
    first, second = placing.devices
    placing.desk.online(first, CAPACITY)
    placing.desk.online(second, CAPACITY)
    waiting = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0
    assert placing.row(waiting)[:2] == ("waiting", store.UNMEASURED_DISK)
    assert written == [(waiting, {"reason": store.UNMEASURED_DISK})]
    placing.hub.clock.advance(1)
    assert placing.place() == 0  # already marked: no second write
    assert written == [(waiting, {"reason": store.UNMEASURED_DISK})]
    assert caplog.text.count(f"images.placement unmeasured build={waiting} ") == 2
    refused = _row(placing, store.WAITING, cpus=4)
    placing.world.rows(REFUSAL, second.id, placing.hub.clock(), refused)
    placing.hub.clock.advance(1)
    assert placing.place() == 0
    assert placing.row(refused)[:3] == ("waiting", store.REFUSED, second.id)
    assert f"images.placement unmeasured build={refused} " in caplog.text
    assert written == [(waiting, {"reason": store.UNMEASURED_DISK})]
    _beat(placing, 1, disk.need_mib(4, "M6") - 1)  # measured everywhere, a MiB short on the first device
    assert placing.place() == 0
    assert placing.row(waiting)[:2] == ("waiting", None)
    assert placing.row(refused)[:3] == ("waiting", store.REFUSED, second.id)
    assert written == [(waiting, {"reason": store.UNMEASURED_DISK}), (waiting, {"reason": None})]


def test_the_build_is_judged_by_its_own_size_beside_its_workgroups_pending_session_vm(placing: Placing) -> None:
    """The workgroup's session VM has 8 cores, the build 4: the build is judged by its own disk, and the disk promised
    to the workgroup's own placed session whose VM does not exist yet - a VM of the session size - stays promised with
    what it takes at its start, as for every placement (ADR-2928)."""
    placing.world.rows("UPDATE hub.wg SET session_vm_cpus = 8 WHERE id = %s RETURNING id", placing.desk.wg)
    _task, session = placing.desk.started()
    found = placing.world.rows("SELECT device_id::text FROM hub.session WHERE id = %s AND vm_id IS NULL", session)
    holder = next(actor for actor in placing.devices if actor.id == found[0][0])
    other = next(actor for actor in placing.devices if actor.id != holder.id)
    build, pending = disk.need_mib(4, "M6"), diskroom.start_mib(disk.need_mib(8, "M6"))
    _disk(placing, holder, build + pending - 1)
    _disk(placing, other, 0)
    placing.hub.clock.advance(1)
    build_id = _row(placing, store.WAITING, cpus=4)
    assert placing.place() == 0  # the session VM of 8 cores keeps its start: a MiB short for the build
    assert placing.row(build_id)[0] == "waiting"
    _disk(placing, holder, build + pending)
    placing.hub.clock.advance(1)
    assert placing.place() == 1
    assert placing.row(build_id)[2] == holder.id


def test_the_number_of_live_builds_on_a_device_decides_nothing(placing: Placing) -> None:
    """ADR-2928: a device with room takes a ninth and a tenth build beside eight live ones (the former bound), and its
    read names all of them. The builds' only other device refused them, so they go there or wait."""
    first, second = placing.devices
    roomy = {**MEASURED, "vm_memory_used_mib": 0}
    for device in placing.devices:
        placing.desk.online(device, roomy)
    other = str(uuid.UUID(uuid7()))  # an executor that ended: its builds still hold the device
    for _ in range(8):
        _row(placing, states.PLACED, cpus=1, device=first.id, executor=other)
    for count in (9, 10):
        build_id = _row(placing, store.WAITING, cpus=1)
        placing.world.rows(REFUSAL, second.id, placing.hub.clock(), build_id)
        assert placing.place() == 1
        assert placing.row(build_id)[2] == first.id
        assert len(placing.client(first).get(IMAGES).json()["builds"]) == count


def test_no_more_builds_live_than_one_read_names_whatever_device_and_executor_hold_them(placing: Placing) -> None:
    """Review 2 of #3098: with a bound per executor a device could hold more builds than its read names, and more builds
    than one order supersedes could return to waiting."""
    roomy = {**MEASURED, "vm_memory_used_mib": 0}
    for device in placing.devices:
        placing.desk.online(device, roomy)
    gone = str(uuid.UUID(uuid7()))  # a device elsewhere, which holds all but one of them
    held = [
        _row(placing, states.PLACED, cpus=1, device=gone, executor=placing.executor.id)
        for _ in range(store.LISTED_BUILDS - 1)
    ]
    other = _other_executor(placing)
    last = _row(placing, store.WAITING, cpus=1)
    assert placing.place() == 1
    assert placing.row(last)[3] == other.id  # the executor with the fewest
    waiting = _row(placing, store.WAITING, cpus=1)
    assert placing.place() == 0  # an executor with one build serves and both devices have room, but as many builds live
    assert placing.row(waiting)[0] == "waiting"
    assert len(placing.client(placing.executor).get(IMAGES).json()["stores"]) == store.LISTED_BUILDS - 1
    holder = next(actor for actor in placing.devices if actor.id == placing.row(last)[2])
    moved = "UPDATE hub.vm_image_build SET device_id = %s WHERE id = ANY(%s::uuid[]) RETURNING id"
    placing.world.rows(moved, holder.id, held)
    assert len(placing.client(holder).get(IMAGES).json()["builds"]) == store.LISTED_BUILDS  # one device: all named
    ended = "UPDATE hub.vm_image_build SET state = 'failed', reason = 'exit', ended_at = placed_at WHERE id = %s"
    placing.world.rows(ended + " RETURNING id", held[0])
    assert placing.place() == 1  # one ended: the next lives
    assert placing.row(waiting)[0] == "placed"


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
    """Module docstring of `agent_hub.images.store`, **Order**: a placement pass holds the waiting build it claimed -
    one it places as well as an orphan it ends - to its commit; an order of the kind meanwhile is answered `503
    unavailable` with `Retry-After` at once and writes nothing, and ordered again after the pass it is ordered."""
    waiting = str(placing.order()["build"]["id"])
    later = placing.hub.clock() + timedelta(seconds=1)  # the pass takes the older build first
    orphan = _row(placing, store.WAITING, task=uuid7(), created=later)
    tried: set[uuid.UUID] = set()
    for held, placed in ((waiting, 1), (orphan, 0)):  # the two steps of the pass, each with one build
        with placing.hub.pool.connection() as other, other.transaction():
            online_seconds = placing.hub.config.device_online_seconds
            now = placing.hub.clock()
            assert store.place_pass(other, now=now, online_seconds=online_seconds, tried=tried) == placed
            assert uuid.UUID(held) in tried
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


def test_a_pass_claims_and_checks_only_the_live_builds_that_are_free_and_unchanged(placing: Placing) -> None:
    """The one claim of all judged live builds (`store._CHECK_LIVE`): a build another transaction holds is left as it
    is, unchecked, while the free one beside it is sent back in the same pass; and a build that is no longer the row
    the pass read - another attempt or another state - is not claimed either, nor marked checked."""
    device = placing.devices[0]
    held = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    free = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    features(placing.central, placing.executor)  # it serves no images any more: both builds are lost
    with _held(placing, "SELECT 1 FROM hub.vm_image_build WHERE id = %s FOR UPDATE", held):
        done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert (placing.row(held)[0], _checked(placing, held)) == ("placed", False)
    assert (placing.row(free)[:2], _checked(placing, free)) == (("waiting", store.EXECUTOR_LOST), True)
    read = store._build(placing.world.rows(store._ONE, held)[0])
    now = placing.hub.clock()
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert store._check_live(connection, [], now) == set()
        assert store._check_live(connection, [dataclasses.replace(read, placements=2)], now) == set()
        assert store._check_live(connection, [dataclasses.replace(read, state=states.STARTED)], now) == set()
    assert not _checked(placing, held)
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert store._check_live(connection, [read], now) == {read.id}
    assert _checked(placing, held)


def test_a_pass_checks_the_live_builds_checked_longest_ago_up_to_its_bound(placing: Placing) -> None:
    """With more live builds than `store.LIVE_LIMIT` each pass checks exactly that many, and the next pass begins with
    those the first one left, so every live build is reached; none is lost, for its device and its executor serve."""
    device = placing.devices[0]
    builds = [
        _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
        for _ in range(store.LIVE_LIMIT + 3)
    ]
    for reached in (store.LIVE_LIMIT, len(builds)):
        placing.hub.clock.advance(1)  # each pass marks the builds it checks with a time of its own
        done = placing.run()
        assert done is not None
        assert done.lost == 0
        marked = placing.world.rows("SELECT checked_at FROM hub.vm_image_build WHERE id = ANY(%s::uuid[])", builds)
        assert [at for (at,) in marked].count(placing.hub.clock()) == store.LIVE_LIMIT  # by this pass, no more
        assert sum(at is not None for (at,) in marked) == reached  # by this pass or the one before
    assert {placing.row(build_id)[0] for build_id in builds} == {states.PLACED}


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


def test_the_job_orders_the_launchers_deletes_only_while_the_launcher_is_on(placing: Placing) -> None:
    """`jobs.loop` runs `store.delete_pass` only while the switch `vm_launcher` is on, and counts what it queued."""
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256)
    on = placing.hub.config.features.on
    for switches, deletes in ((on - {VM_LAUNCHER}, []), (on | {VM_LAUNCHER}, [(sha256,)])):
        config = dataclasses.replace(placing.hub.config, features=Switches(LOCAL, switches))
        done = jobs.loop(SimpleNamespace(config=config, pool=placing.hub.pool, clock=placing.hub.clock))
        assert done is not None
        assert done.deletes == len(deletes)
        assert _deletes(placing, device) == deletes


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


def test_a_launcher_clock_ahead_of_the_hub_brings_no_second_delete_without_a_new_report(placing: Placing) -> None:
    """A report counts from the earlier of its measurement and its receipt (`_REPORT_PAGE`): a launcher whose clock
    runs an hour ahead dates its unchanged report after the end of its delete, yet it gives no second delete; a report
    the hub received after that end gives one."""
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256, measured=placing.hub.clock() + timedelta(hours=1))
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    placing.hub.clock.advance(1)
    placing.world.rows(
        "UPDATE hub.launcher_order SET state = 'done', ended_at = %s WHERE device_id = %s AND kind = 'delete'"
        " RETURNING id",
        placing.hub.clock(),
        device,
    )
    for _ in range(2):
        done = placing.run()
        assert done is not None
        assert done.deletes == 0
    placing.hub.clock.advance(1)
    _report(placing, device, sha256, measured=placing.hub.clock() + timedelta(hours=1))
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(sha256,), (sha256,)]


def test_no_delete_names_an_image_a_queued_start_or_one_ended_since_the_report_needs(placing: Placing) -> None:
    """A start queued for the device that names the image - begun by the launcher or not - keeps the image from a
    delete and from the retired list of the device's read; once it ended, the report from before its end still gives
    no delete and the read still does not list it (the VM it started may run on that image), and a report after its end
    gives one and lists it again."""
    sha256 = _retired(placing)
    device = placing.devices[0]
    _report(placing, device.id, sha256)
    start = _start(placing, device.id, sha256)
    assert _listed_retired(placing, device) == []
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    placing.hub.clock.advance(1)
    _end(placing, start)
    assert _listed_retired(placing, device) == []
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    placing.hub.clock.advance(1)
    _report(placing, device.id, sha256)
    assert _listed_retired(placing, device) == [sha256]
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device.id) == [(sha256,)]


def test_no_delete_names_an_image_a_live_build_on_the_device_has_the_digest_of(placing: Placing) -> None:
    """A live build on the device whose image has the digest of a retired one - built, its `stored` report not yet
    resolved as a duplicate - keeps that image from a delete and from the device's read until the build ended."""
    sha256 = _retired(placing)
    device = placing.devices[0]
    build_id = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    placing.world.rows(
        "UPDATE hub.vm_image_build SET state = 'built', sha256 = %s, size_bytes = %s WHERE id = %s RETURNING id",
        sha256,
        SIZE,
        build_id,
    )
    _report(placing, device.id, sha256)
    assert _listed_retired(placing, device) == []
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    placing.world.rows(
        "UPDATE hub.vm_image_build SET state = 'failed', reason = %s, ended_at = %s WHERE id = %s RETURNING id",
        store.DUPLICATE_IMAGE,
        placing.hub.clock(),
        build_id,
    )
    assert _listed_retired(placing, device) == [sha256]
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device.id) == [(sha256,)]


def _image_rows(plan: dict[str, Any]) -> int:
    """The rows the scans of `hub.vm_image` in an executed plan read: those each returned and those its filter removed,
    over all its loops."""
    found = 0
    if plan.get("Relation Name") == "vm_image":
        rows = float(plan["Actual Rows"]) + float(plan.get("Rows Removed by Filter", 0))
        found += round(rows * float(plan.get("Actual Loops", 1)))
    return found + sum(_image_rows(child) for child in plan.get("Plans", []))


def test_the_devices_read_reads_at_most_the_newest_retired_images_whatever_the_device_needs(placing: Placing) -> None:
    """`store._VIEW_IMAGES` bounds the retired images before it leaves out those the device still needs (ADR-1191): a
    device without a launcher report, every retired image of which has a start that ended there - 40 retired images,
    more than `RETIRED_LISTED`, none of which the read may list - gets an empty retired list, and the executed plan of
    the exact statement (`EXPLAIN (ANALYZE, FORMAT JSON)`, in a transaction that is rolled back, with sequential scans
    off, as at the volume of `test_images_timing.py` the planner takes the index) reads at most `RETIRED_LISTED` rows
    of `hub.vm_image`, through `vm_image_retired`: the exclusions are probes of the device's orders and builds per
    image read, never a walk through the history while every recent one is excluded."""
    device = placing.devices[0]
    values = {
        "task": placing.task,
        "device": device.id,
        "executor": placing.executor.id,
        "size": SIZE,
        "now": placing.hub.clock(),
        "count": 40,
    }
    with placing.hub.pool.connection() as connection, connection.transaction():
        connection.execute(RETIRED_HISTORY, values)
        connection.execute(ENDED_STARTS, values)
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image WHERE retired_at IS NOT NULL") == [(40,)]
    assert _listed_retired(placing, device) == []
    with placing.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("SET LOCAL enable_seqscan = off")
        explained = "EXPLAIN (ANALYZE, FORMAT JSON) " + store._VIEW_IMAGES
        row = connection.execute(explained, {"device": uuid.UUID(device.id)}).fetchone()
    assert row is not None
    plan = row[0][0]["Plan"]
    text = json.dumps(plan)
    print(f"plan: {text}")
    assert '"Index Name": "vm_image_retired"' in text, text
    assert _image_rows(plan) <= store.RETIRED_LISTED, text


def test_a_start_queued_after_the_look_for_holders_keeps_its_image(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A producer that queues a start naming the image after the pass looked for the holders (`_HOLDERS`) and before
    it takes the device's queue lock - another connection, really committed - stops that delete: the pass reads the
    queue again under the lock (`_NEEDED`)."""
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256)
    real = orders.lock_queue
    started: list[str] = []

    def producer(connection: Any, queued_for: Any) -> bool:
        if not started:
            started.append(_start(placing, str(queued_for), sha256))
        return real(connection, queued_for)

    monkeypatch.setattr(orders, "lock_queue", producer)
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    assert len(started) == 1
    assert _deletes(placing, device) == []
    placing.hub.clock.advance(1)
    _end(placing, started[0])
    placing.hub.clock.advance(1)
    _report(placing, device, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(sha256,)]


def test_a_start_queued_and_ended_after_the_look_for_holders_keeps_its_image(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A producer that queues a start naming the image after the pass looked for the holders (`_HOLDERS`), and whose
    launcher ends it, both before the pass takes the device's queue lock - another connection, really committed -
    stops that delete as well: the second look under the lock (`_NEEDED`) applies the rule of `_HOLDERS` for an ended
    start against the report's evidence, since the VM that start ran may run on the image. A report after its end
    gives the delete."""
    sha256 = _retired(placing)
    device = placing.devices[0].id
    _report(placing, device, sha256)
    real = orders.lock_queue
    ended: list[str] = []

    def producer(connection: Any, queued_for: Any) -> bool:
        if not ended:
            ended.append(_start(placing, str(queued_for), sha256))
            _end(placing, ended[0])  # at the hub's clock: not before the report's evidence
        return real(connection, queued_for)

    monkeypatch.setattr(orders, "lock_queue", producer)
    done = placing.run()
    assert done is not None
    assert done.deletes == 0
    assert len(ended) == 1
    assert placing.world.rows("SELECT state FROM hub.launcher_order WHERE id = %s", ended[0]) == [("done",)]
    assert _deletes(placing, device) == []
    placing.hub.clock.advance(1)
    _report(placing, device, sha256)
    done = placing.run()
    assert done is not None
    assert done.deletes == 1
    assert _deletes(placing, device) == [(sha256,)]


def test_a_built_report_between_the_look_under_the_lock_and_the_delete_waits_for_that_delete(
    placing: Placing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device's `built` report makes its live build need the image's digest (`_NEEDED`), so it is serialized with the
    job's decision to delete that image (`store._establishes`): a report of the digest of the retired image the job is
    about to delete - another connection, as the route runs it - that comes right after the look under the device's
    queue lock found nothing that needs the image (`store._needed`) and before the delete is queued finds the lock
    held and is answered `503` at once, nothing changed. Once the delete is queued, the report is answered `503` while
    that delete is queued; after the delete ended it establishes the digest (`built`). A live build that needs the
    digest and a queued delete of it never exist together."""
    sha256 = _retired(placing)
    device = placing.devices[0]
    build_id = _row(placing, states.PLACED, device=device.id, executor=placing.executor.id)
    _report(placing, device.id, sha256)
    real = store._needed
    answers: list[int] = []

    def raced(connection: Any, needed_on: Any, digest: str, seen: Any) -> bool:
        found = real(connection, needed_on, digest, seen)
        if not answers:  # the device's report, right after the look under the lock found nothing that needs the image
            answers.append(placing.report(device, build_id, "built", sha256=sha256, size_bytes=SIZE).status_code)
        return found

    monkeypatch.setattr(store, "_needed", raced)
    with placing.hub.pool.connection() as connection, connection.transaction():
        assert store._deletes(connection, placing.hub.clock()) == 1
    assert answers == [503]
    assert placing.row(build_id)[0] == "placed"
    assert _deletes(placing, device.id) == [(sha256,)]
    assert placing.report(device, build_id, "built", sha256=sha256, size_bytes=SIZE).status_code == 503
    assert placing.row(build_id)[0] == "placed"
    placing.hub.clock.advance(1)
    placing.world.rows(
        "UPDATE hub.launcher_order SET state = 'done', ended_at = %s WHERE device_id = %s AND kind = 'delete'"
        " RETURNING id",
        placing.hub.clock(),
        device.id,
    )
    answer = placing.report(device, build_id, "built", sha256=sha256, size_bytes=SIZE)
    assert answer.json() == {"state": "built"}
    assert placing.row(build_id)[0] == "built"


def test_deletes_that_keep_failing_never_hold_back_the_other_images_of_a_device(placing: Placing) -> None:
    """One device reports more retired images than one pass deletes: the first pass orders `DELETES_PER_PASS` of them,
    which fail; after a new report the images never tried come first (`_HOLDERS`), so the failing ones do not take
    every pass's deletes."""
    _retired(placing)
    for index in range(store.DELETES_PER_PASS + 1):  # ten retired images in all
        placing.hub.clock.advance(1)
        placing.publish(commit=f"{index + 10:040x}", sha256=f"{index + 10:064x}")
    retired = [row[0] for row in placing.world.rows("SELECT sha256 FROM hub.vm_image WHERE retired_at IS NOT NULL")]
    assert len(retired) == store.DELETES_PER_PASS + 2
    device = placing.devices[0].id
    _report(placing, device, *retired)
    done = placing.run()
    assert done is not None
    assert done.deletes == store.DELETES_PER_PASS
    tried = {row[0] for row in _deletes(placing, device)}
    assert tried == set(sorted(retired)[: store.DELETES_PER_PASS])
    placing.hub.clock.advance(1)
    placing.world.rows(
        "UPDATE hub.launcher_order SET state = 'failed', fault = 'not_found', ended_at = %s WHERE device_id = %s"
        " AND kind = 'delete' RETURNING id",
        placing.hub.clock(),
        device,
    )
    placing.hub.clock.advance(1)
    _report(placing, device, *retired)
    done = placing.run()  # the cursor stands after the device: no report after it, so it goes back to the start
    assert done is not None
    assert done.deletes == 0
    done = placing.run()
    assert done is not None
    assert done.deletes == store.DELETES_PER_PASS
    queued = placing.world.rows(
        "SELECT spec ->> 'image_sha256' FROM hub.launcher_order WHERE device_id = %s AND kind = 'delete'"
        " AND state = 'queued'",
        device,
    )
    assert set(retired) - tried <= {row[0] for row in queued}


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
    """Another transaction takes the pass lock between the job's first transaction and its placement (the real lock,
    held in another connection while the placement runs)."""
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
    monkeypatch.setattr(store, "verify_executors", never)
    monkeypatch.setattr(store, "certified_seqs", never)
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


def test_the_job_verifies_exactly_the_executors_of_the_central_area_that_announced_images(placing: Placing) -> None:
    """`store.verify_executors` reads the newest certificate of each device that announced `central.images`
    (`store._CANDIDATES`) and decides as the central area does (`agent_hub.central.store.executors`): an executor with
    an older certificate beside its valid one counts; one whose newest certificate is older than its certification, one
    without a certificate, one that announced no images and a decertified one do not."""
    newer, unannounced, gone = (_other_executor(placing) for _ in range(3))
    post(placing.central, certificate(placing.central, newer))  # a newer head: two certificates of one device
    features(placing.central, unannounced)
    placing.central.fleet.platform.post({"type": "device_decertify", "device": gone.id})
    outdated, certified = placing.central.fleet.platform_device()
    bare, _seq = placing.central.fleet.platform_device()
    for device in (outdated, bare):
        features(placing.central, device, store.EXECUTOR_FEATURE)
    stored = (
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, %s, %s, %s)"
        " RETURNING device_id"
    )
    placing.world.rows(stored, outdated.id, certified - 1, bytes(64), placing.hub.clock())
    kept = "SELECT count(*) FROM hub.central_certificate WHERE device_id = %s"
    assert placing.world.rows(kept, newer.id) == [(2,)]
    found = verify(placing.hub)
    assert [str(device) for device in found] == sorted([placing.executor.id, newer.id])
    with placing.hub.pool.connection() as connection:
        named = central_store.executors(connection, placing.hub.config.platform_root_key)
        assert found == central_store._announced(connection, named, store.EXECUTOR_FEATURE)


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


ROOM = ADDRESS_MAX - len(store.ADDRESS.format(channel="", sha256=SHA))
"""The length of the longest channel with room for the complete address of an image (`store.usable_channel`)."""
AT_ROOM = "https://archive.example/" + "a" * (ROOM - len("https://archive.example/"))
"""A channel of exactly `ROOM` characters: its images' addresses have exactly `ADDRESS_MAX` characters."""
BEYOND = AT_ROOM + "a"
"""One character beyond `ROOM`: a channel within the bound of an address that gives no image an address."""
UNUSABLE = [
    "https://archive.example/base?region=ch",
    "https://archive.example/base?",
    "https://archive.example/base#part",
    "https:///base",
    "https:////",
    "https://archive.example:port/base",
    "https://archive.example:65536/base",
    "https://archive.example:0/base",
    "https://[archive.example/base",
    "https://mirror@archive.example/base",
    "https://@archive.example/base",
    "https://mirror:secret@archive.example/base",
    BEYOND,
]
"""Channels that cannot carry an image, one per condition of `store.usable_channel` a channel the check of
`hub.central_channel` stores can break: a query, also an empty one; a fragment; no host; only slashes; a port that is
no number, out of range or 0; an unclosed `[` host; user information, also empty or with a password; no room for the
address. (The form of the contracts, `store.bounded`, is tested at
`test_an_address_beyond_the_bound_counts_as_none`.)"""
UNUSABLE_IDS = [
    "query",
    "empty-query",
    "fragment",
    "no-host",
    "slashes",
    "port-name",
    "port-range",
    "port-zero",
    "bracket",
    "user",
    "empty-user",
    "password",
    "beyond",
]


@pytest.mark.parametrize("channel", [AT_ROOM, AT_ROOM + "/"], ids=["room", "slash"])
def test_a_channel_with_exactly_the_room_of_an_address_carries_the_image(
    placing: Placing, caplog: pytest.LogCaptureFixture, channel: str
) -> None:
    """Review 2 of #2231 at e1f064b: a channel with exactly the room for the complete address of an image (`ROOM`, a
    trailing `/` aside, which the address drops) is usable: the placement takes its executor, its `stored` report
    publishes, the image's address has exactly `ADDRESS_MAX` characters, and the channel is not reported."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    placing.world.rows(CHANNEL_ROW, placing.executor.id, channel, placing.hub.clock())
    assert store.usable_channel(channel) == channel
    build_id = placing.publish()  # placed by the job's placement, published by the executor's `stored` report
    assert placing.row(build_id)[3:] == (placing.executor.id, 1)
    found = placing.start_image()
    assert found is not None
    assert found["address"] == f"{AT_ROOM}/archive/v1/images/{SHA}"
    assert len(found["address"]) == ADDRESS_MAX
    assert not [record for record in caplog.records if record.getMessage().startswith("images.address unusable")]


def test_an_address_beyond_the_bound_counts_as_none(placing: Placing, caplog: pytest.LogCaptureFixture) -> None:
    """The image of a channel that gives no address within the bound is named nowhere, and the hub reports that once
    per change of the channel as a warning, never in silence. Since Review 2 of #2231 at e1f064b such a channel is no
    usable channel (`store.usable_channel`), so a build placed with its executor before the change names no channel and
    that executor serves no images meanwhile (the placement and the job's loss check: `BEYOND` below)."""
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
    assert [build["channel"] for build in seen["builds"]] == [None]
    reported = [record.getMessage() for record in caplog.records if record.name == "agent_hub.images"]
    assert reported == [
        f"images.address unusable executor={placing.executor.id} channel_length={len(long)} bound={ADDRESS_MAX}"
    ]
    assert placing.world.rows("SELECT build_id::text FROM hub.vm_image") == [(build_id,)]
    # a longer channel cannot be stored (the check of `hub.central_channel`), so the bound is tested on its own
    assert store.bounded(long + "a") is None
    assert store.bounded("http://archive.example/x") is None


@pytest.mark.parametrize("channel", UNUSABLE, ids=UNUSABLE_IDS)
def test_a_channel_that_is_not_usable_gives_no_address(
    placing: Placing, caplog: pytest.LogCaptureFixture, channel: str
) -> None:
    """A channel that breaks a condition of `store.usable_channel` gives no fetchable address - a query or a fragment
    would carry the path of the address inside them
    (`https://archive.example/base?region=ch/archive/v1/images/<sha256>`), a channel without a host, with a malformed
    port or with user information names no host to fetch from (Review 2 of #2231 at a18dc549): its image is named in
    no start order, both reads answer its address null, a build placed with its executor before the change gets no
    channel, and the hub reports it once as a warning; a usable channel gives
    the address again. (That executor serves no images meanwhile: the placement and the job's loss check are tested
    below.)"""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    placing.publish()
    other = _placed(placing, OTHER_COMMIT)
    device = placing.device_of(other)
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, channel, placing.hub.clock())
    assert placing.start_image() is None
    seen = placing.client(device).get(IMAGES).json()
    assert [image["address"] for image in seen["images"]] == [None]
    assert [build["channel"] for build in seen["builds"]] == [None]
    assert [image["address"] for image in placing.hub.root.get(LISTING).json()["images"]] == [None]
    reported = [record.getMessage() for record in caplog.records if record.name == "agent_hub.images"]
    assert reported == [
        f"images.address unusable executor={placing.executor.id} channel_length={len(channel)} bound={ADDRESS_MAX}"
    ]
    base = "https://archive.example/base"
    placing.hub.clock.advance(1)
    placing.renew()
    placing.world.rows(CHANNEL_ROW, placing.executor.id, base, placing.hub.clock())
    address = f"{base}/archive/v1/images/{SHA}"
    assert placing.start_image() == {"sha256": SHA, "size_bytes": SIZE, "address": address}
    assert [build["channel"] for build in placing.client(device).get(IMAGES).json()["builds"]] == [base]


@pytest.mark.parametrize("channel", UNUSABLE, ids=UNUSABLE_IDS)
def test_an_executor_whose_channel_cannot_carry_an_image_takes_no_build(
    placing: Placing, caplog: pytest.LogCaptureFixture, channel: str
) -> None:
    """The placement takes an executor only while its channel can carry the image (`store.serving`, `_carries`): as
    the only executor, one whose channel breaks a condition of `store.usable_channel` (`UNUSABLE`: Review 2 of #2231 at
    e1f064b added `BEYOND`, at a18dc549 the channels without a host to fetch from), takes no build - the build waits,
    no attempt is consumed - and the hub reports the channel once, although no image is published yet; beside it, a
    healthy executor that already keeps a build is chosen, although the other keeps none."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    placing.world.rows(CHANNEL_ROW, placing.executor.id, channel, placing.hub.clock())
    build_id = placing.order()["build"]["id"]
    assert placing.place() == 0
    assert placing.row(build_id) == ("waiting", None, None, None, 0)
    assert placing.place() == 0  # tried again: still no attempt
    assert placing.row(build_id)[4] == 0
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]
    reported = [record.getMessage() for record in caplog.records if record.name == "agent_hub.images"]
    assert reported == [
        f"images.address unusable executor={placing.executor.id} channel_length={len(channel)} bound={ADDRESS_MAX}"
    ]
    healthy = _other_executor(placing)
    _row(placing, states.PLACED, cpus=1, device=str(uuid.UUID(uuid7())), executor=healthy.id)
    assert placing.place() == 1
    assert placing.row(build_id)[3:] == (healthy.id, 1)


@pytest.mark.parametrize("channel", UNUSABLE, ids=UNUSABLE_IDS)
def test_a_build_whose_executor_channel_becomes_unusable_waits_again_as_its_executor_is_lost(
    placing: Placing, channel: str
) -> None:
    """An executor whose newest channel can no longer carry the image during a build (any channel of `UNUSABLE`, among
    them one grown one character beyond the room of an address, `BEYOND`) serves no images from then on
    (`store.serves`, `store.serving`): its `stored` report publishes nothing, the job's next pass sends the build back
    by the rule of a lost executor (`executor_lost`), and the next placement places it on no executor and consumes no
    attempt while that is the only executor."""
    build_id = _placed(placing)
    device = placing.device_of(build_id)
    assert placing.report(device, build_id, "built", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    placing.world.rows(CHANNEL_ROW, placing.executor.id, channel, placing.hub.clock())
    stored = placing.report(placing.executor, build_id, "stored", sha256=SHA, size_bytes=SIZE)
    assert stored.json() == {"state": "built"}
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]
    done = placing.run()
    assert done is not None
    assert done.lost == 1
    assert placing.row(build_id) == ("waiting", store.EXECUTOR_LOST, None, None, 1)
    assert placing.place() == 0
    assert placing.row(build_id) == ("waiting", store.EXECUTOR_LOST, None, None, 1)


def test_an_executor_that_reported_no_channel_takes_no_build_until_it_reports_one(
    placing: Placing, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2231 at 0c4c085: a certified, announced and online executor that never reported its archive channel
    (no row of `hub.central_channel`; `store._carries` with no channel) is no serving executor: as the only one it
    takes no build - the build waits, no attempt is consumed - and its `stored` report of a build placed with it before
    publishes nothing, without a warning, since no channel was reported to judge. Once it reports a usable channel, the
    placement takes it and its report publishes."""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    features(placing.central, placing.executor)  # it announces no images: the bare executor is the only candidate
    bare = _other_executor(placing, None)
    device = placing.devices[0]
    earlier = _row(placing, states.PLACED, device=device.id, executor=bare.id)
    build_id = placing.order()["build"]["id"]
    assert placing.place() == 0
    assert placing.row(build_id) == ("waiting", None, None, None, 0)
    assert placing.place() == 0  # tried again: still no attempt
    assert placing.row(build_id)[4] == 0
    assert placing.report(device, earlier, "built", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    assert placing.report(bare, earlier, "stored", sha256=SHA, size_bytes=SIZE).json() == {"state": "built"}
    assert placing.world.rows("SELECT count(*) FROM hub.vm_image") == [(0,)]
    assert [record.getMessage() for record in caplog.records if record.name == "agent_hub.images"] == []
    placing.world.rows(CHANNEL_ROW, bare.id, CHANNEL, placing.hub.clock())
    assert placing.place() == 1
    assert placing.row(build_id)[3:] == (bare.id, 1)
    stored = placing.report(bare, earlier, "stored", sha256=SHA, size_bytes=SIZE)
    assert stored.json() == {"state": "published"}


def test_each_change_to_an_unusable_channel_is_reported_once_without_a_published_image(
    placing: Placing, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #2231 at 006a7b1: the memory of the warning `images.address unusable` (`store._unusable`) ends
    whenever the placement or the job's loss check observes a usable channel, not only when an image is read, so with
    no image published the sequence unusable A, usable B, unusable A is reported twice, a change from A to another
    unusable channel C once more, and no warning repeats while the same unusable channel continues. Review 1 of #2231
    at 7835ba7: the end of the executor's verification (it announces no images any more, so the job's verification no
    longer records it) ends the memory too (`store.verify_executors`), so once it is verified again its unchanged
    channel C is reported anew, once. (A channel row is never removed: `hub.central_channel` is append-only.)"""
    caplog.set_level(logging.WARNING, logger="agent_hub.images")
    first, other = "https:///base", "https://archive.example/base?region=ch"
    executor = uuid.UUID(placing.executor.id)

    def channel(url: str) -> None:
        placing.hub.clock.advance(1)
        placing.renew()
        placing.world.rows(CHANNEL_ROW, placing.executor.id, url, placing.hub.clock())

    def reported() -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.name == "agent_hub.images" and record.getMessage().startswith("images.address unusable")
        ]

    def warning(url: str) -> str:
        return f"images.address unusable executor={placing.executor.id} channel_length={len(url)} bound={ADDRESS_MAX}"

    build_id = placing.order()["build"]["id"]
    channel(first)
    assert placing.place() == 0
    assert placing.place() == 0  # the same unusable channel continues: no second warning
    assert reported() == [warning(first)]
    channel(CHANNEL)
    assert placing.place() == 1  # usable: the placement takes the executor and ends the memory
    assert placing.row(build_id)[3:] == (placing.executor.id, 1)
    channel(first)
    done = placing.run()  # the job's loss check observes A again: a change, reported anew
    assert done is not None
    assert done.lost == 1
    assert placing.row(build_id)[:2] == ("waiting", store.EXECUTOR_LOST)
    assert placing.place() == 0  # A continues: no duplicate
    assert reported() == [warning(first), warning(first)]
    channel(other)
    assert placing.place() == 0  # A to C: one warning more
    assert placing.place() == 0
    assert reported() == [warning(first), warning(first), warning(other)]
    assert store._UNUSABLE.get(executor) == other
    features(placing.central, placing.executor)  # it announces no images any more
    assert executor not in verify(placing.hub)  # no longer recorded: its memory ends, without a warning
    assert executor not in store._UNUSABLE
    assert reported() == [warning(first), warning(first), warning(other)]
    features(placing.central, placing.executor, store.EXECUTOR_FEATURE)
    assert placing.place() == 0  # verified again, C unchanged: reported anew
    assert placing.place() == 0  # C continues: no duplicate
    assert reported() == [warning(first), warning(first), warning(other), warning(other)]
    assert store._UNUSABLE.get(executor) == other
    assert placing.row(build_id)[4] == 1  # no attempt consumed while no usable channel was reported


def _awake(placing: Placing) -> None:
    """Fresh heartbeats of the build devices and of the executor at the hub's clock, without the job's verification of
    the executors (`verify`)."""
    for device in placing.devices:
        placing.desk.online(device, MEASURED)
    online(placing.central, placing.executor)


def _pass(placing: Placing) -> int | None:
    """The placement of a pass without the job's verification of the executors before it (`Placing.place` verifies)."""
    return jobs.place(placing.hub.pool, placing.hub.clock, placing.hub.config.device_online_seconds)


def test_more_executors_than_the_bound_are_cut_with_a_warning(
    placing: Placing, caplog: pytest.LogCaptureFixture
) -> None:
    """With more than `EXECUTORS_MAX` valid executors that keep images, the job's verification records the first
    `EXECUTORS_MAX` by ID and logs the cut (`images.executors cut`), never in silence; the placement takes its executor
    among those it recorded (`_SERVING`). The executors are enrolled in batches below the anonymous rate limit
    (`_executors`)."""
    others = _executors(placing, store.EXECUTORS_MAX)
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


@pytest.mark.parametrize("on", [False, True], ids=["central_images-off", "central_images-on"])
def test_each_count_reads_the_live_builds_by_one_statement_while_the_switch_is_on_and_by_none_while_it_is_off(
    hub_pool: ConnectionPool[Any], monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    """Every call of `occupancy.counts` runs `COUNTS` and, only while the switch `central_images` is on, exactly one
    `IMAGE_BUILDS`; every call of `diskroom.image_memory` - the move's read of the image RAM under the placement lock -
    exactly one `IMAGE_MEMORY_SQL`, again only while it is on. Neither runs anything for no device. Counted from the
    hub's own statement figures (`timing.TIMINGS`), as the scenes marked `timing` count them
    (`tests/platform/hub/images/occupancy_switch.py`, `Switched.check`), which no test run executes (ADR-3753)."""
    monkeypatch.setitem(occupancy._bound, "central_images", on)
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    ids = [uuid7(), uuid7()]

    def ran(connection: Any, call: Callable[[Any], object]) -> dict[str, int]:
        """What two calls of `call` ran, per statement (every statement of the hub is in the figures)."""

        def runs() -> Counter[str]:
            found: Counter[str] = Counter()
            for item in timing.TIMINGS.snapshot().statements:
                found[item.shape.digest] += item.count
            return found

        before = runs()
        call(connection)
        call(connection)
        return dict(runs() - before)

    def twice(*statements: str) -> dict[str, int]:
        return {timing.shape_of(statement).digest: 2 for statement in statements}

    builds = (occupancy.IMAGE_BUILDS,) if on else ()
    memory = (diskroom.IMAGE_MEMORY_SQL,) if on else ()
    cases: list[tuple[Callable[[Any], object], tuple[str, ...]]] = [
        (lambda db: occupancy.counts(db, ids), (occupancy._BOTH_LOCKS, occupancy.COUNTS, *builds)),
        (lambda db: occupancy.counts(db, ids, locked=False), (occupancy.COUNTS, *builds)),
        (lambda db: occupancy.counts(db, []), ()),
        (lambda db: diskroom.image_memory(db, ids), memory),
        (lambda db: diskroom.image_memory(db, []), ()),
    ]
    with transaction(hub_pool) as connection:
        for call, statements in cases:
            assert ran(connection, call) == twice(*statements)


def test_the_hub_runs_the_two_reads_of_the_live_builds_at_one_place_each() -> None:
    """The code of the hub reads `IMAGE_BUILDS` and `IMAGE_MEMORY_SQL` once each, in their own modules (`counts` and
    `image_memory`, which the test above holds to one run per call): a caller that ran one itself beside its count would
    ask twice, which the statements of one count do not show."""
    root = Path(agent_hub.__file__).parent
    names = {"IMAGE_BUILDS", "IMAGE_MEMORY_SQL"}
    uses: list[tuple[str, str]] = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if not any(name in text for name in names):
            continue
        for node in ast.walk(ast.parse(text)):
            found: list[str] = []
            if isinstance(node, ast.ImportFrom):  # an import can hide a use behind another name
                found = [alias.name for alias in node.names]
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                found = [node.id]
            elif isinstance(node, ast.Attribute):
                found = [node.attr]
            uses += [(path.relative_to(root).as_posix(), name) for name in found if name in names]
    assert uses == [("scheduler/diskroom.py", "IMAGE_MEMORY_SQL"), ("scheduler/occupancy.py", "IMAGE_BUILDS")]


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
    assert f"IN ({states.LIVE_SQL})" in diskroom.IMAGE_MEMORY_SQL
    assert "vm_image_build" not in occupancy.COUNTS
    assert "vm_image_build" not in diskroom.RESERVED_SQL
