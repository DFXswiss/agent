"""The images of the VMs: the hub's order of a build, its placement and the registry of images by digest (ADR-2020
D-2020-8, package ML-05; migration `20261223114500_vm_images`; switch `central_images`).

An image of the VMs (`golden`, the image of the session VMs; `work`, the image of the work VMs) is built once and
fetched by every device by its address and SHA-256, so a new program pinned in an image needs a new image and no update
of the devices (rule E-96: nothing new on the macOS of a device; rule E-76: the hub decides, the device carries out).

**Order** (`order`, `POST /v1/platform/image-builds`, the operator with the platform root): a build of one kind of one
commit of this repository, with the fixed task the build VM belongs to and is billed to (as a build rule's task, ADR-538
section 4c point 3), its cores (a size of the package catalogue), its time limit and its size limit. One build of a
kind and commit lives at a time: a repeated order of a build that lives or was published answers that build and
changes nothing. A new order supersedes every build of its kind that still waits (`superseded`, reason
`newer_order`); a placed build is never stopped for a newer one.

**States** (`hub.vm_image_build`, one row per build, every change of state kept in `hub.row_history`):
`waiting` -> `placed` (the job chose the device and the executor) -> `started` -> `built` (the device reported the
image's SHA-256 and size) -> `published` (the executor reported that it keeps exactly that image; the row of
`hub.vm_image`). A device's `failed` ends the build `failed` with its reason, except `refused` (the device refused the
build's VM before it existed): the build waits again, with that device left out of its next placement. A build whose
device or executor is lost, or that is overdue, waits again (`lost`, `executor_lost`); its fourth placement that ends so
ends it `failed`. The executor's `refused` (the archive does not match what the device reported, or is too large) ends
it `failed`.

**The job** (`images.loop`, `agent_hub.images.jobs`), one pass at a time (`LOCK`, taken only when free): the losses and
the overdue builds, then the placement of the waiting builds - the executor is the online, valid central executor with
the smallest device ID that announced `EXECUTOR_FEATURE` and reported its archive channel, the device the first of
`agent_hub.centralbuilds.store.ranked_device` for the task's workgroup, the cores and `DEVICE_FEATURE` - then the
retirement: every published image of a kind but the `KEPT` newest is retired, and while the switch `vm_launcher` is
on, a device whose launcher reports a retired image it still holds gets the launcher's order to delete it
(`agent_hub.launcher.orders.enqueue`). The placement takes the placement's lock only when it is free
(`pg_try_advisory_xact_lock`); a pass that finds it held places nothing and the next pass places. No statement of the
pass waits for a lock, and every build it changes it locks with `SKIP LOCKED`, so a report is never held by it.

**Reports** (`report`, `POST /v1/device/image-builds/{id}/report`): only from the build's device (`started`, `built`,
`failed`) or its executor (`stored`, `refused`); a report that does not fit the build's state changes nothing and
answers the state.

**Reads**: `device_view` (`GET /v1/device/images`) - the images a device may fetch with their address, the retired ones
it deletes, the builds placed on it and the builds whose image it keeps; `listing` (`GET /v1/platform/images`) - the
newest builds and images for the operator. Each is a handful of index probes with a fixed bound.

The image itself never enters the hub's database: the executor keeps it and serves it on its archive channel
(`ADDRESS`, ADR-538 section 4b point 3); the hub keeps its digest, size, commit, executor and states.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]

KINDS = ("golden", "work")
WAITING, PLACED, STARTED, BUILT = "waiting", "placed", "started", "built"
PUBLISHED, FAILED, SUPERSEDED = "published", "failed", "superseded"
LIVE = (PLACED, STARTED, BUILT)
DEVICE_REASONS = ("exit", "timeout", "oversized", "refused")
"""The closed reasons of a device's `failed`: the build's own exit, its time limit, its size limit, or the device
refused the build's VM before it existed (ADR-1774 section 1.4)."""
EXECUTOR_REASONS = ("image_mismatch", "image_incomplete", "oversized")
"""The closed reasons of an executor's `refused` (the archive channel's refusals of an upload, ADR-538 section 4b)."""
NEWER_ORDER, LOST, EXECUTOR_LOST, REFUSED = "newer_order", "lost", "executor_lost", "refused"
DEVICE_FEATURE = "vm.image_build"
"""Announced by a runner device that carries out the builds of `GET /v1/device/images` (ML-05, second part)."""
EXECUTOR_FEATURE = "central.images"
"""Announced by a central executor that keeps images and serves them on its archive channel (ML-05, second part)."""
MAX_PLACEMENTS = 4
"""Placements of one build at most, as a central build's (ADR-538 section 4c point 3)."""
KEPT = 2
"""The published images of a kind that are not retired: the current one and the one before (the golden clean-up of
today's runner keeps the same two, `agent_runner.vm.golden_cleanup`)."""
DEFAULT_CPUS, DEFAULT_TIMEOUT_S, DEFAULT_MAX_BYTES = 4, 3600, 16 * 1024**3
TIMEOUT_BOUNDS, MAX_BYTES_BOUNDS = (60, 21600), (1024**2, 64 * 1024**3)
UPLOAD_S = 3600
"""How long the upload of a built image to the executor may take before the build counts as lost."""
GRACE_S = 900
"""After a build's time limit (and, once built, `UPLOAD_S`), how long the hub still waits for its report."""
OPEN_LIMIT = 64
"""Open builds one pass reads at most; the rest wait for the next pass."""
LIST_LIMIT = 50
"""Builds and images of the operator's list (`listing`), newest first."""
RETIRED_LISTED = 16
"""Retired images a device is told to delete (`device_view`) and the job looks for in the launcher's reports, newest
first: a device that missed older ones deletes them by the launcher's report of what it holds."""
DEVICE_BUILDS = 8
"""Builds placed on one device, or kept by one executor, that `device_view` names at most."""
LOCK = 2020_0005
"""The transaction lock of the job's passes: one pass at a time, taken only when free."""
ADDRESS = "{channel}/archive/v1/images/{sha256}"
"""Where a device fetches an image: the archive channel of the executor that keeps it (ADR-538 section 4b point 3),
with a request the device signs; the device checks the SHA-256 before it uses the image (D-2020-8)."""

COLUMNS = (
    "id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason, device_id, executor_id,"
    " placements, sha256, size_bytes, created_at, placed_at, ended_at"
)
_ONE = f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE id = %s"
_ONE_LOCKED = _ONE + " FOR UPDATE"
_SAME = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE kind = %s AND source_commit = %s"
    " AND state NOT IN ('failed', 'superseded')"
)
_INSERT = (
    "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
    " placements, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'waiting', 0, %s)"
    " ON CONFLICT (kind, source_commit) WHERE state NOT IN ('failed', 'superseded') DO NOTHING RETURNING id"
)
_SUPERSEDE = (
    "UPDATE hub.vm_image_build SET state = 'superseded', reason = 'newer_order', ended_at = %s"
    " WHERE kind = %s AND state = 'waiting' AND ended_at IS NULL AND id <> %s RETURNING id"
)
_OPEN = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE ended_at IS NULL ORDER BY created_at, id LIMIT %s"
    " FOR UPDATE SKIP LOCKED"
)
_TASK = "SELECT id, org_id, wg_id FROM hub.task WHERE id = %s"
_TASKS = "SELECT id, org_id, wg_id FROM hub.task WHERE id = ANY(%s::uuid[])"
_UPDATE = (
    "UPDATE hub.vm_image_build SET state = %(state)s, reason = %(reason)s, device_id = %(device)s,"
    " executor_id = %(executor)s, placements = %(placements)s, sha256 = %(sha256)s, size_bytes = %(size)s,"
    " placed_at = %(placed_at)s, ended_at = %(ended_at)s WHERE id = %(id)s"
)
_PUBLISH = (
    "INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, published_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING RETURNING sha256"
)
_ON_DEVICE = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE device_id = %s AND state IN ('placed', 'started', 'built')"
    " ORDER BY created_at, id LIMIT %s"
)
_ON_EXECUTOR = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE executor_id = %s AND state IN ('placed', 'started', 'built')"
    " ORDER BY created_at, id LIMIT %s"
)
_NEWEST_BUILDS = f"SELECT {COLUMNS} FROM hub.vm_image_build ORDER BY created_at DESC, id DESC LIMIT %s"
IMAGE_COLUMNS = "sha256, kind, size_bytes, build_id, source_commit, executor_id, published_at, retired_at"
_CURRENT = (
    f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL"
    " ORDER BY published_at DESC, sha256 DESC LIMIT %s"
)
_RETIRED = (
    f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE retired_at IS NOT NULL ORDER BY retired_at DESC, sha256 DESC"
    " LIMIT %s"
)
_NEWEST_IMAGES = f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image ORDER BY published_at DESC, sha256 DESC LIMIT %s"
_TO_RETIRE = (
    "SELECT sha256 FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL"
    " ORDER BY published_at DESC, sha256 DESC OFFSET %s LIMIT %s"
)
_RETIRE = "UPDATE hub.vm_image SET retired_at = %s WHERE sha256 = ANY(%s::text[]) AND retired_at IS NULL"
_HOLDERS = (
    "SELECT r.device_id, i.sha256 FROM hub.launcher_report r"
    " CROSS JOIN LATERAL (SELECT value ->> 'sha256' AS sha256 FROM jsonb_array_elements(r.images)) i"
    " WHERE i.sha256 = ANY(%s::text[]) ORDER BY r.device_id, i.sha256 LIMIT %s"
)
"""The devices whose launcher's newest report names one of the retired images (one row per device in
`hub.launcher_report`, at most 16 images each, ML-03)."""
_DELETE_QUEUED = (
    "SELECT 1 FROM hub.launcher_order WHERE device_id = %s AND state = 'queued' AND kind = 'delete'"
    " AND spec ->> 'image_sha256' = %s LIMIT 1"
)
"""A queued delete of that image for that device (the index `launcher_order_queued`, at most 32 queued orders)."""
DELETES_PER_PASS = 64
"""Launcher deletes one pass queues at most."""


@dataclass(frozen=True)
class Build:
    """One row of `hub.vm_image_build`."""

    id: UUID
    kind: str
    source_commit: str
    task_id: UUID
    cpus: int
    timeout_seconds: int
    max_bytes: int
    state: str
    reason: str | None
    device_id: UUID | None
    executor_id: UUID | None
    placements: int
    sha256: str | None
    size_bytes: int | None
    created_at: datetime
    placed_at: datetime | None
    ended_at: datetime | None


@dataclass(frozen=True)
class Image:
    """One row of `hub.vm_image`."""

    sha256: str
    kind: str
    size_bytes: int
    build_id: UUID
    source_commit: str
    executor_id: UUID
    published_at: datetime
    retired_at: datetime | None


def _build(row: Iterable[Any]) -> Build:
    return Build(*row)


def _image(row: Iterable[Any]) -> Image:
    return Image(*row)


def build_json(build: Build) -> dict[str, Any]:
    """A build as the operator's list names it (`api/platform-images.response.json#/$defs/build`)."""
    return {
        "id": str(build.id),
        "kind": build.kind,
        "source_commit": build.source_commit,
        "task_id": str(build.task_id),
        "cpus": build.cpus,
        "timeout_seconds": build.timeout_seconds,
        "max_bytes": build.max_bytes,
        "state": build.state,
        "reason": build.reason,
        "device_id": None if build.device_id is None else str(build.device_id),
        "executor_id": None if build.executor_id is None else str(build.executor_id),
        "placements": build.placements,
        "sha256": build.sha256,
        "size_bytes": build.size_bytes,
        "created_at": format_time(build.created_at),
        "placed_at": None if build.placed_at is None else format_time(build.placed_at),
        "ended_at": None if build.ended_at is None else format_time(build.ended_at),
    }


def image_json(image: Image, state: str, address: str | None) -> dict[str, Any]:
    """An image as both reads name it (`state` `current`, `previous` or `retired`; `address` None for a retired one
    or while its executor reported no archive channel)."""
    return {
        "kind": image.kind,
        "sha256": image.sha256,
        "size_bytes": image.size_bytes,
        "source_commit": image.source_commit,
        "state": state,
        "address": address,
        "published_at": format_time(image.published_at),
    }


def _channel(connection: Connection, executor: UUID, cache: dict[UUID, str | None]) -> str | None:
    from agent_hub.central import channel  # noqa: PLC0415 - the central area imports the scheduler, which is late

    if executor not in cache:
        cache[executor] = channel.newest(connection, executor)
    return cache[executor]


def address(channel: str | None, sha256: str) -> str | None:
    """The address of an image at its executor's archive channel (`ADDRESS`), None without a channel."""
    return None if channel is None else ADDRESS.format(channel=channel.rstrip("/"), sha256=sha256)


# -- the order ------------------------------------------------------------------------------------------------------


def order(
    connection: Connection,
    *,
    kind: str,
    source_commit: str,
    task_id: UUID,
    cpus: int | None,
    timeout_seconds: int | None,
    max_bytes: int | None,
    now: datetime,
) -> dict[str, Any]:
    """`POST /v1/platform/image-builds` (module docstring, **Order**): `{result, build}` with `result` `ordered` for a
    new build and `exists` for the build of this kind and commit that lives or was published (nothing changes then).
    `request_invalid` for cores outside the catalogue or bounds outside their range, `not_found` for an unknown task."""
    cores = DEFAULT_CPUS if cpus is None else cpus
    limit = DEFAULT_TIMEOUT_S if timeout_seconds is None else timeout_seconds
    size = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    if kind not in KINDS or cores not in vm_size.ALL_SIZES:
        raise HubError("request_invalid")
    if not TIMEOUT_BOUNDS[0] <= limit <= TIMEOUT_BOUNDS[1] or not MAX_BYTES_BOUNDS[0] <= size <= MAX_BYTES_BOUNDS[1]:
        raise HubError("request_invalid")
    if connection.execute(_TASK, (task_id,)).fetchone() is None:
        raise HubError("not_found")
    build_id = UUID(uuid7())
    inserted = connection.execute(_INSERT, (build_id, kind, source_commit, task_id, cores, limit, size, now)).fetchone()
    if inserted is None:
        found = connection.execute(_SAME, (kind, source_commit)).fetchone()
        if found is None:  # the build that held the place ended between the insert and this read: order again
            raise HubError("conflict")
        unchanged()
        return {"result": "exists", "build": build_json(_build(found))}
    connection.execute(_SUPERSEDE, (now, kind, build_id))
    stored = cast(tuple[Any, ...], connection.execute(_ONE, (build_id,)).fetchone())
    return {"result": "ordered", "build": build_json(_build(stored))}


# -- the reports ----------------------------------------------------------------------------------------------------


def _write(connection: Connection, build: Build, **changed: Any) -> Build:
    values = {
        "id": build.id,
        "state": build.state,
        "reason": build.reason,
        "device": build.device_id,
        "executor": build.executor_id,
        "placements": build.placements,
        "sha256": build.sha256,
        "size": build.size_bytes,
        "placed_at": build.placed_at,
        "ended_at": build.ended_at,
    }
    values.update(changed)
    connection.execute(_UPDATE, values)
    return _build(cast(tuple[Any, ...], connection.execute(_ONE, (build.id,)).fetchone()))


def _again(connection: Connection, build: Build, reason: str, now: datetime) -> Build:
    """A build whose placement ran nothing to its end waits again (module docstring, **States**), or, after its
    `MAX_PLACEMENTS`th placement, ends `failed` with the same reason. A `refused` one keeps the refusing device in its
    row, so its next placement leaves that device out."""
    if build.placements >= MAX_PLACEMENTS:
        return _write(connection, build, state=FAILED, reason=reason, ended_at=now)
    keep = build.device_id if reason == REFUSED else None
    return _write(
        connection,
        build,
        state=WAITING,
        reason=reason,
        device=keep,
        executor=None,
        sha256=None,
        size=None,
        placed_at=None,
    )


def _publish(connection: Connection, build: Build, now: datetime) -> Build:
    assert build.sha256 is not None and build.size_bytes is not None and build.executor_id is not None
    connection.execute(
        _PUBLISH, (build.sha256, build.kind, build.size_bytes, build.id, build.source_commit, build.executor_id, now)
    )
    # an image of the same bytes published by an earlier build stays that build's row: the image is the same
    return _write(connection, build, state=PUBLISHED, reason=None, ended_at=now)


def report(
    connection: Connection,
    device: UUID,
    build_id: UUID,
    *,
    event: str,
    reason: str | None,
    sha256: str | None,
    size_bytes: int | None,
    now: datetime,
) -> dict[str, Any]:
    """`POST /v1/device/image-builds/{id}/report` (module docstring, **Reports**): `{state}`; `not_found` for a build
    that is neither placed on `device` nor kept by it."""
    found = connection.execute(_ONE_LOCKED, (build_id,)).fetchone()
    if found is None:
        raise HubError("not_found")
    build = _build(found)
    own = build.state in LIVE and build.device_id == device
    keeps = build.state in LIVE and build.executor_id == device
    if not own and not keeps:
        if build.device_id == device or build.executor_id == device:
            unchanged()  # a late or repeated report of a build that moved on: its state, nothing changes
            return {"state": build.state}
        raise HubError("not_found")
    changed = _on_report(
        connection,
        build,
        own=own,
        keeps=keeps,
        event=event,
        reason=reason,
        sha256=sha256,
        size_bytes=size_bytes,
        now=now,
    )
    if changed is None:
        unchanged()
        return {"state": build.state}
    return {"state": changed.state}


def _on_report(
    connection: Connection,
    build: Build,
    *,
    own: bool,
    keeps: bool,
    event: str,
    reason: str | None,
    sha256: str | None,
    size_bytes: int | None,
    now: datetime,
) -> Build | None:
    """The build's next row for a report, or None when the report does not fit its state."""
    if own and event == "started" and build.state == PLACED:
        return _write(connection, build, state=STARTED, reason=None)
    if own and event == "built" and build.state in (PLACED, STARTED) and sha256 is not None and size_bytes:
        if size_bytes > build.max_bytes:
            return _write(connection, build, state=FAILED, reason="oversized", ended_at=now)
        return _write(connection, build, state=BUILT, reason=None, sha256=sha256, size=size_bytes)
    if own and event == "failed" and reason in DEVICE_REASONS:
        if reason == REFUSED and build.state == PLACED:
            return _again(connection, build, REFUSED, now)
        return _write(connection, build, state=FAILED, reason=reason, ended_at=now)
    if keeps and event == "stored" and build.state == BUILT:
        if (sha256, size_bytes) != (build.sha256, build.size_bytes):
            return _write(connection, build, state=FAILED, reason="image_mismatch", ended_at=now)
        return _publish(connection, build, now)
    if keeps and event == "refused" and build.state == BUILT and reason in EXECUTOR_REASONS:
        return _write(connection, build, state=FAILED, reason=reason, ended_at=now)
    return None


# -- the job --------------------------------------------------------------------------------------------------------


@dataclass
class Pass:
    """What one pass of the job changed, by kind of change (logged by the job)."""

    lost: int = 0
    placed: int = 0
    retired: int = 0
    deletes: int = 0


def _try_lock(connection: Connection, key: int) -> bool:
    """The transaction lock `key` when it is free, never waiting for it; False while another transaction holds it."""
    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s)", (key,)).fetchone()
    return bool(cast(tuple[Any, ...], row)[0])


def lock(connection: Connection) -> bool:
    """The lock of the passes when it is free (`LOCK`); False while another pass holds it."""
    return _try_lock(connection, LOCK)


def serving(connection: Connection, root_key: bytes, now: datetime, online_seconds: int) -> list[UUID]:
    """The executors that keep images now, by ID (module docstring, **The job**)."""
    from agent_hub.central import store as central  # noqa: PLC0415 - the central area imports the scheduler

    valid = central._announced(connection, central.executors(connection, root_key), EXECUTOR_FEATURE)
    found = central.online(connection, valid, now=now, online_seconds=online_seconds)
    cache: dict[UUID, str | None] = {}
    return [executor for executor in found if _channel(connection, executor, cache) is not None]


def _overdue(build: Build, now: datetime) -> bool:
    if build.placed_at is None:
        return False
    limit = build.timeout_seconds + GRACE_S + (UPLOAD_S if build.state == BUILT else 0)
    return now - build.placed_at > timedelta(seconds=limit)


def run_pass(
    connection: Connection,
    *,
    root_key: bytes,
    now: datetime,
    online_seconds: int,
    launcher: bool,
) -> Pass | None:
    """One pass of the job (module docstring, **The job**) in the caller's transaction; None while another pass runs.
    `launcher`: the switch `vm_launcher` is on, so retired images are deleted by the launcher's orders too."""
    from agent_hub.stream import presence  # noqa: PLC0415 - the stream area imports the device areas

    if not lock(connection):
        return None
    done = Pass()
    builds = [_build(row) for row in connection.execute(_OPEN, (OPEN_LIMIT,)).fetchall()]
    live = [build for build in builds if build.state in LIVE]
    executors = serving(connection, root_key, now, online_seconds)
    present = presence.online_devices(
        connection, [build.device_id for build in live if build.device_id], now, online_seconds
    )
    current: list[Build] = []
    for build in builds:
        if build.state not in LIVE:
            current.append(build)
        elif build.device_id not in present or _overdue(build, now):
            current.append(_again(connection, build, LOST, now))
            done.lost += 1
        elif build.executor_id not in executors:
            current.append(_again(connection, build, EXECUTOR_LOST, now))
            done.lost += 1
        else:
            current.append(build)
    done.placed = _place(connection, current, executors, now=now, online_seconds=online_seconds)
    done.retired, retired = _retire(connection, now)
    if launcher:
        done.deletes = _deletes(connection, retired, now)
    return done


def _place(
    connection: Connection, builds: list[Build], executors: list[UUID], *, now: datetime, online_seconds: int
) -> int:
    """The waiting builds to a device with room and an executor (module docstring, **The job**); the number placed.
    Only while the placement's lock is free (`agent_hub.scheduler.occupancy.LOCK`, the audit lock): the pass never
    waits for it."""
    from agent_hub.centralbuilds.store import ranked_device  # noqa: PLC0415 - the build loop imports the scheduler
    from agent_hub.scheduler import occupancy  # noqa: PLC0415 - the scheduler imports the central area

    waiting = [build for build in builds if build.state == WAITING]
    if not waiting or not executors:
        return 0
    if not _try_lock(connection, occupancy.LOCK):
        return 0
    taken: dict[str, tuple[int, int]] = {}
    for build in builds:
        if build.state in LIVE and build.device_id is not None:
            count, cores = taken.get(str(build.device_id), (0, 0))
            taken[str(build.device_id)] = (count + 1, cores + build.cpus)
    tasks = {
        cast(UUID, row[0]): cast(UUID, row[2])
        for row in connection.execute(_TASKS, (sorted({str(build.task_id) for build in waiting}),)).fetchall()
    }
    placed = 0
    for build in waiting:
        refused = frozenset({str(build.device_id)}) if build.reason == REFUSED and build.device_id else frozenset()
        wg = tasks.get(build.task_id)
        if wg is None:
            continue
        device = ranked_device(connection, wg, build.cpus, DEVICE_FEATURE, now, online_seconds, taken, refused=refused)
        if device is None:
            continue
        _write(
            connection,
            build,
            state=PLACED,
            reason=None,
            device=UUID(device),
            executor=executors[0],
            placements=build.placements + 1,
            placed_at=now,
        )
        count, cores = taken.get(device, (0, 0))
        taken[device] = (count + 1, cores + build.cpus)
        placed += 1
    return placed


def _retire(connection: Connection, now: datetime) -> tuple[int, list[str]]:
    """Retire every published image of a kind but the `KEPT` newest (module docstring); the number retired now and
    the newest retired images (`RETIRED_LISTED`)."""
    count = 0
    for kind in KINDS:
        rows = connection.execute(_TO_RETIRE, (kind, KEPT, OPEN_LIMIT)).fetchall()
        if rows:
            connection.execute(_RETIRE, (now, [str(row[0]) for row in rows]))
            count += len(rows)
    retired = [str(row[0]) for row in connection.execute(_RETIRED, (RETIRED_LISTED,)).fetchall()]
    return count, retired


def _deletes(connection: Connection, retired: list[str], now: datetime) -> int:
    """Queue the launcher's delete of every retired image a device's launcher still reports (module docstring); the
    number queued. A device whose queue is busy or full now gets its order in a later pass."""
    from agent_hub.launcher import orders  # noqa: PLC0415 - optional: only while the switch vm_launcher is on

    if not retired:
        return 0
    queued = 0
    for device, sha256 in connection.execute(_HOLDERS, (retired, DELETES_PER_PASS)).fetchall():
        if connection.execute(_DELETE_QUEUED, (device, sha256)).fetchone() is not None:
            continue
        try:
            orders.enqueue(connection, device, "delete", {"image_sha256": sha256}, now=now, order_id=UUID(uuid7()))
        except (orders.QueueBusy, orders.QueueFull, orders.NotPlatform):
            continue
        queued += 1
    return queued


# -- the reads ------------------------------------------------------------------------------------------------------


def _images(connection: Connection) -> list[dict[str, Any]]:
    """The current and previous image of each kind with their address, then the newest retired ones without."""
    cache: dict[UUID, str | None] = {}
    found: list[dict[str, Any]] = []
    for kind in KINDS:
        for index, row in enumerate(connection.execute(_CURRENT, (kind, KEPT)).fetchall()):
            image = _image(row)
            channel = _channel(connection, image.executor_id, cache)
            found.append(image_json(image, "current" if index == 0 else "previous", address(channel, image.sha256)))
    found.extend(
        image_json(_image(row), "retired", None) for row in connection.execute(_RETIRED, (RETIRED_LISTED,)).fetchall()
    )
    return found


def _owners(connection: Connection, builds: list[Build]) -> dict[UUID, tuple[UUID, UUID]]:
    if not builds:
        return {}
    rows = connection.execute(_TASKS, (sorted({str(build.task_id) for build in builds}),)).fetchall()
    return {cast(UUID, row[0]): (cast(UUID, row[1]), cast(UUID, row[2])) for row in rows}


def device_view(connection: Connection, device: UUID) -> dict[str, Any]:
    """`GET /v1/device/images` (module docstring, **Reads**)."""
    placed = [_build(row) for row in connection.execute(_ON_DEVICE, (device, DEVICE_BUILDS)).fetchall()]
    kept = [_build(row) for row in connection.execute(_ON_EXECUTOR, (device, DEVICE_BUILDS)).fetchall()]
    owners = _owners(connection, placed)
    cache: dict[UUID, str | None] = {}
    builds = []
    for build in placed:
        assert build.executor_id is not None
        org, wg = owners[build.task_id]
        builds.append(
            {
                "id": str(build.id),
                "kind": build.kind,
                "source_commit": build.source_commit,
                "task_id": str(build.task_id),
                "org_id": str(org),
                "wg_id": str(wg),
                "cpus": build.cpus,
                "timeout_seconds": build.timeout_seconds,
                "max_bytes": build.max_bytes,
                "state": build.state,
                "executor_id": str(build.executor_id),
                "channel": _channel(connection, build.executor_id, cache),
                "placements": build.placements,
            }
        )
    stores = [
        {
            "id": str(build.id),
            "kind": build.kind,
            "device_id": str(build.device_id),
            "max_bytes": build.max_bytes,
            "state": build.state,
            "sha256": build.sha256,
            "size_bytes": build.size_bytes,
        }
        for build in kept
    ]
    return {"images": _images(connection), "builds": builds, "stores": stores}


def listing(connection: Connection) -> dict[str, Any]:
    """`GET /v1/platform/images` (module docstring, **Reads**): the newest builds and images, each newest first."""
    images = [_image(row) for row in connection.execute(_NEWEST_IMAGES, (LIST_LIMIT,)).fetchall()]
    current = {kind: [str(row[0]) for row in connection.execute(_CURRENT, (kind, KEPT)).fetchall()] for kind in KINDS}
    cache: dict[UUID, str | None] = {}

    def state(image: Image) -> str:
        if image.retired_at is not None:
            return "retired"
        named = current.get(image.kind, [])
        return "current" if named[:1] == [image.sha256] else "previous"

    return {
        "builds": [build_json(_build(row)) for row in connection.execute(_NEWEST_BUILDS, (LIST_LIMIT,)).fetchall()],
        "images": [
            image_json(
                image,
                state(image),
                None
                if image.retired_at is not None
                else address(_channel(connection, image.executor_id, cache), image.sha256),
            )
            for image in images
        ],
    }
