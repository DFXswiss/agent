"""The images of the VMs: the hub's order of a build, its placement and the registry of images by digest (ADR-2020
D-2020-8, package ML-05; migration `20261223114500_vm_images`; switch `central_images`).

An image of the VMs (`golden`, the image of the session VMs; `work`, the image of the work VMs) is built once and
fetched by every device by its address and SHA-256, so a new program pinned in an image needs a new image and no update
of the devices (rule E-96: nothing new on the macOS of a device; rule E-76: the hub decides, the device carries out).

**Order** (`order`, `POST /v1/platform/image-builds`, the operator with the platform root): a build of one kind of one
commit of this repository, with the fixed task the build VM belongs to and is billed to (as a build rule's task, ADR-538
section 4c point 3), its cores (a size of the package catalogue), its time limit and its size limit. The orders of a
kind are serialized: an order takes the kind's transaction lock (`ORDER_LOCK`) only when it is free and is refused
`409 conflict` while another order of the kind holds it (the operator orders again), so no order waits and two orders
never both stay waiting. One build of a kind and commit lives at a time: a repeated order of a build that lives or was
published answers that build and changes nothing. A new order supersedes every build of its kind that still waits
(`superseded`, reason `newer_order`); a placed build is never stopped for a newer one.

**States** (`hub.vm_image_build`, one row per build, every change of state kept in `hub.row_history`):
`waiting` -> `placed` (the job chose the device and the executor) -> `started` -> `built` (the device reported the
image's SHA-256 and size) -> `published` (the executor reported that it keeps exactly that image; the row of
`hub.vm_image`). A device's `failed` ends the build `failed` with its reason, except `refused` (the device refused the
build's VM before it existed): the build waits again, with that device left out of its next placement. A build whose
device or executor is lost, or that is overdue, waits again (`lost`, `executor_lost`); its fourth placement that ends so
ends it `failed`. The executor's `refused` (the archive does not match what the device reported, or is too large) ends
it `failed`.

**Ranking**: the images of a kind rank by the order of their builds (`ordered_at`, the build's `created_at`, then the
build's ID), never by when they were published: the newest order's image is current whatever finished first. A
publication retires at once every image of its kind beyond the `KEPT` newest, so an older build that publishes after a
newer one goes straight to previous or retired.

**The job** (`images.loop`, `agent_hub.images.jobs`), one pass at a time (`LOCK`, taken only when free), in two
transactions; each reads its builds without a lock, by their own bounded selection, decides in memory and claims at its
end only the builds it changes, each only while it is free and still the row it read (`_claim`, `FOR UPDATE SKIP
LOCKED` with the state and placements read; a build a report holds or changed meanwhile is left to the next pass):

1. `run_pass`: the `LIVE_LIMIT` live builds checked longest ago (`checked_at`, so every live build is reached in turn):
   a lost or overdue one goes back to waiting (or ends), every other is marked checked; before those claims the
   retirement - every published image of a kind but the `KEPT` newest - and, while the switch `vm_launcher` is on, the
   launcher's order to delete a retired image a device's launcher still reports (`agent_hub.launcher.orders.enqueue`,
   which never waits for the audit lock).
2. `place_pass`, last: the `PLACE_LIMIT` oldest waiting builds - the executor is the first executor of `serving`, the
   device the first of `agent_hub.centralbuilds.store.ranked_device` for the task's workgroup, the cores and
   `DEVICE_FEATURE` - in a transaction of its own that does nothing else. It takes the placement's lock
   (`agent_hub.scheduler.occupancy.LOCK`, the audit lock) only when free, right before it ranks its first build, and
   holds it through the ranking, the claim and the write of each of its at most `PLACE_LIMIT` builds to its commit,
   as the central builds rank under that lock; `PLACE_LIMIT` keeps that span short. A pass that finds the lock held
   places nothing; the next pass places. Every live build counts as a work unit on its device in the scheduler's
   occupancy (`agent_hub.scheduler.occupancy.COUNTS`, ADR-1452).

So a report's lock of its build (`_ONE_LOCKED`) and an order's `_SUPERSEDE` wait for a pass only from the pass's claim
of that very build to its commit - in `place_pass` that span includes the ranking of the pass's later builds, at most
`PLACE_LIMIT` in all -, never for the pass's reads, and no statement of a pass waits for a lock.

**Duplicate digests**: a build whose stored image has the SHA-256 of an image another build published already (the
same bytes built twice) ends `failed` with the reason `duplicate_image`; the image stays the earlier build's, with its
own place among the newest of its kind, and the operator orders another commit when a new image is wanted.

**Reports** (`report`, `POST /v1/device/image-builds/{id}/report`): only from the build's device (`started`, `built`,
`failed`) or its executor (`stored`, `refused`); a report that does not fit the build's state changes nothing and
answers the state.

**Reads**: `device_view` (`GET /v1/device/images`) - the images a device may fetch with their address, the retired ones
it deletes, the builds placed on it and the builds whose image it keeps; `listing` (`GET /v1/platform/images`) - the
newest builds and images for the operator. Each is a handful of index probes with a fixed bound. An image has an
address, and `start_image` names it, only while its executor is one of `serving`: the image of an executor that ended
(no valid certificate, offline, the feature or its channel gone) is served nowhere and named in no start order; moving
an image to another executor is part 2 of ML-05.

The image itself never enters the hub's database: the executor keeps it and serves it on its archive channel
(`ADDRESS`, ADR-538 section 4b point 3); the hub keeps its digest, size, commit, executor and states.
"""

from __future__ import annotations

import re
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
DUPLICATE_IMAGE = "duplicate_image"
"""The reason a build ends `failed` whose stored image another build published already (module docstring)."""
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
LIVE_LIMIT = 16
"""Live builds one pass checks at most, those checked longest ago first (`checked_at`); the rest come in the next
passes, so every live build is reached."""
RETIRE_LIMIT = 64
"""Images of a kind one retirement retires at most; the rest follow in the next."""
LIST_LIMIT = 50
"""Builds and images of the operator's list (`listing`), newest first."""
RETIRED_LISTED = 16
"""Retired images a device is told to delete (`device_view`) and the job looks for in the launcher's reports, newest
first: a device that missed older ones deletes them by the launcher's report of what it holds."""
DEVICE_BUILDS = 8
"""Builds placed on one device, or kept by one executor, that `device_view` names at most."""
LOCK = 2020_0005
"""The transaction lock of the job's passes: one pass at a time, taken only when free."""
ORDER_LOCK = 2020_0006
"""With the kind's hash, the transaction lock of the orders of one kind (module docstring, **Order**)."""
ADDRESS = "{channel}/archive/v1/images/{sha256}"
"""Where a device fetches an image: the archive channel of the executor that keeps it (ADR-538 section 4b point 3),
with a request the device signs; the device checks the SHA-256 before it uses the image (D-2020-8)."""
ADDRESS_MAX = 2048
"""The one bound of an address (and of a channel) in every contract: `$defs/image/address` of
`contracts/launcher/objects.json` and the addresses and channels of `GET /v1/device/images` and
`GET /v1/platform/images` (`^https://[!-~]{1,2040}$`). A channel the executor reported may be as long, so an address
built from it can exceed the bound: it then counts as none (`bounded`)."""
URL_RE = re.compile(rf"https://[!-~]{{1,{ADDRESS_MAX - len('https://')}}}")
PLACE_LIMIT = 2
"""Waiting builds one placement pass ranks at most, oldest first; the rest wait for the next pass. The placement holds
the audit lock from the ranking of its first build to its commit and reads the scheduler's candidates of the build's
workgroup for each build (`ranked_device`, about 15 ms at 300 devices), so two keep that transaction well below
100 ms; builds are ordered a few per release, so two per pass of 30 s place every one at once."""

COLUMNS = (
    "id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason, device_id, executor_id,"
    " placements, sha256, size_bytes, created_at, placed_at, ended_at"
)
_ONE = f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE id = %s"
_ONE_LOCKED = _ONE + " FOR UPDATE"
_ORDER_LOCK = "SELECT pg_try_advisory_xact_lock(%s::int4, hashtext(%s))"
_SAME = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE kind = %s AND source_commit = %s"
    " AND state NOT IN ('failed', 'superseded')"
)
_INSERT = (
    "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
    " placements, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'waiting', 0, %s)"
)
_SUPERSEDE = (
    "UPDATE hub.vm_image_build SET state = 'superseded', reason = 'newer_order', ended_at = %s"
    " WHERE kind = %s AND state = 'waiting' AND id <> %s RETURNING id"
)
_WAITING = f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE state = 'waiting' ORDER BY created_at, id LIMIT %s"
"""The oldest waiting builds of a placement, read without a lock (the index `vm_image_build_waiting`)."""
_LIVE = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE state IN ('placed', 'started', 'built')"
    " ORDER BY checked_at NULLS FIRST, id LIMIT %s"
)
"""The live builds checked longest ago, read without a lock (the index `vm_image_build_live`)."""
_CHECKED = "UPDATE hub.vm_image_build SET checked_at = %s WHERE id = %s"
_CLAIM = "SELECT 1 FROM hub.vm_image_build WHERE id = %s AND state = %s AND placements = %s FOR UPDATE SKIP LOCKED"
"""A pass's claim of one build it changes, at its end: the row only while no report holds it and it is still the row
the pass read (state and placements; every change of a build changes one of them or ends it)."""
_TASK = "SELECT id, org_id, wg_id FROM hub.task WHERE id = %s"
_TASKS = "SELECT id, org_id, wg_id FROM hub.task WHERE id = ANY(%s::uuid[])"
_UPDATE = (
    "UPDATE hub.vm_image_build SET state = %(state)s, reason = %(reason)s, device_id = %(device)s,"
    " executor_id = %(executor)s, placements = %(placements)s, sha256 = %(sha256)s, size_bytes = %(size)s,"
    " placed_at = %(placed_at)s, ended_at = %(ended_at)s WHERE id = %(id)s"
)
_PUBLISH = (
    "INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordered_at,"
    " published_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING RETURNING sha256"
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
IMAGE_COLUMNS = "sha256, kind, size_bytes, build_id, source_commit, executor_id, ordered_at, published_at, retired_at"
_CURRENT = (
    f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL"
    " ORDER BY ordered_at DESC, build_id DESC LIMIT %s"
)
"""The newest images of a kind by the order of their builds (module docstring, **Ranking**; `vm_image_current`)."""
_RETIRED = (
    f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE retired_at IS NOT NULL ORDER BY retired_at DESC, sha256 DESC"
    " LIMIT %s"
)
_NEWEST_IMAGES = f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image ORDER BY published_at DESC, sha256 DESC LIMIT %s"
_TO_RETIRE = (
    "SELECT sha256 FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL"
    " ORDER BY ordered_at DESC, build_id DESC OFFSET %s LIMIT %s"
)
_RETIRE = "UPDATE hub.vm_image SET retired_at = %s WHERE sha256 = ANY(%s::text[]) AND retired_at IS NULL"
_HOLDERS = (
    "SELECT r.device_id, i.sha256 FROM hub.launcher_report r"
    " CROSS JOIN LATERAL (SELECT value ->> 'sha256' AS sha256 FROM jsonb_array_elements(r.images)) i"
    " WHERE i.sha256 = ANY(%s::text[]) AND NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id ="
    " r.device_id AND o.state = 'queued' AND o.kind = 'delete' AND o.spec ->> 'image_sha256' = i.sha256)"
    " ORDER BY r.device_id, i.sha256 LIMIT %s"
)
"""The devices whose launcher's newest report names one of the retired images and that hold no queued delete of it
(one row per device in `hub.launcher_report`, at most 16 images each, ML-03; the queued orders of a device through
the index `launcher_order_queued`, at most 32)."""
DELETES_PER_PASS = 8
"""Launcher deletes one pass queues at most, so a pass stays short; the rest follow in the next passes."""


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
    ordered_at: datetime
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
    """An image as both reads name it (`state` `current`, `previous` or `retired`; `address` None for a retired one,
    while its executor serves no images or when it exceeds the bound)."""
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


def bounded(url: str | None) -> str | None:
    """`url` when it has the one form of an address of the contracts (`URL_RE`: https, printable, at most
    `ADDRESS_MAX` characters), else None: an address or channel beyond it counts as none."""
    return url if url is not None and URL_RE.fullmatch(url) is not None else None


def address(channel: str | None, sha256: str) -> str | None:
    """The address of an image at its executor's archive channel (`ADDRESS`); None without a channel or when the
    address would exceed the contracts' bound (`bounded`): then no start order names the image and the routes answer
    null."""
    return None if channel is None else bounded(ADDRESS.format(channel=channel.rstrip("/"), sha256=sha256))


@dataclass(frozen=True)
class Serving:
    """The executors that serve images now (`serving`) and their channels, for the addresses of one read."""

    executors: frozenset[UUID]
    channels: dict[UUID, str | None]

    def address(self, image: Image) -> str | None:
        """The image's address while its executor serves images, else None (module docstring, **Reads**)."""
        if image.executor_id not in self.executors:
            return None
        return address(self.channels.get(image.executor_id), image.sha256)


def serving(connection: Connection, root_key: bytes, now: datetime, online_seconds: int) -> list[UUID]:
    """The executors that keep images now, by ID: a valid central certificate, the feature `EXECUTOR_FEATURE`
    announced, online (`agent_hub.central.store.online`, the minimum runner version included) and an archive channel
    reported - the executor of a placement is the first of them."""
    from agent_hub.central import store as central  # noqa: PLC0415 - the central area imports the scheduler

    valid = central._announced(connection, central.executors(connection, root_key), EXECUTOR_FEATURE)
    found = central.online(connection, valid, now=now, online_seconds=online_seconds)
    cache: dict[UUID, str | None] = {}
    return [executor for executor in found if _channel(connection, executor, cache) is not None]


def _serving(connection: Connection, root_key: bytes, now: datetime, online_seconds: int) -> Serving:
    found = serving(connection, root_key, now, online_seconds)
    cache: dict[UUID, str | None] = {}
    return Serving(frozenset(found), {executor: _channel(connection, executor, cache) for executor in found})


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
    `request_invalid` for cores outside the catalogue or bounds outside their range, `not_found` for an unknown task,
    `conflict` while another order of the kind runs (`ORDER_LOCK`, never waited for)."""
    cores = DEFAULT_CPUS if cpus is None else cpus
    limit = DEFAULT_TIMEOUT_S if timeout_seconds is None else timeout_seconds
    size = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    if kind not in KINDS or cores not in vm_size.ALL_SIZES:
        raise HubError("request_invalid")
    if not TIMEOUT_BOUNDS[0] <= limit <= TIMEOUT_BOUNDS[1] or not MAX_BYTES_BOUNDS[0] <= size <= MAX_BYTES_BOUNDS[1]:
        raise HubError("request_invalid")
    if connection.execute(_TASK, (task_id,)).fetchone() is None:
        raise HubError("not_found")
    if not cast(tuple[Any, ...], connection.execute(_ORDER_LOCK, (ORDER_LOCK, kind)).fetchone())[0]:
        raise HubError("conflict")
    # under the kind's lock no other order inserts or supersedes a build of the kind, and a report only ends builds:
    # the read and the insert below see one state
    found = connection.execute(_SAME, (kind, source_commit)).fetchone()
    if found is not None:
        unchanged()
        return {"result": "exists", "build": build_json(_build(found))}
    build_id = UUID(uuid7())
    connection.execute(_INSERT, (build_id, kind, source_commit, task_id, cores, limit, size, now))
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
    """The executor keeps exactly the reported image: its row of `hub.vm_image`, ranked by its build's order, and the
    build `published`; then every image of the kind beyond the `KEPT` newest is retired (module docstring,
    **Ranking**). An image another build published already ends the build `failed` with `DUPLICATE_IMAGE`."""
    assert build.sha256 is not None
    assert build.size_bytes is not None
    assert build.executor_id is not None
    values = (
        build.sha256,
        build.kind,
        build.size_bytes,
        build.id,
        build.source_commit,
        build.executor_id,
        build.created_at,
        now,
    )
    if connection.execute(_PUBLISH, values).fetchone() is None:
        return _write(connection, build, state=FAILED, reason=DUPLICATE_IMAGE, ended_at=now)
    published = _write(connection, build, state=PUBLISHED, reason=None, ended_at=now)
    _retire_kind(connection, build.kind, now)
    return published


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
        if device in (build.device_id, build.executor_id):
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
    found = None
    if own:
        found = _on_device(connection, build, event=event, reason=reason, sha256=sha256, size_bytes=size_bytes, now=now)
    if found is None and keeps:
        found = _on_executor(
            connection, build, event=event, reason=reason, sha256=sha256, size_bytes=size_bytes, now=now
        )
    return found


def _on_device(
    connection: Connection,
    build: Build,
    *,
    event: str,
    reason: str | None,
    sha256: str | None,
    size_bytes: int | None,
    now: datetime,
) -> Build | None:
    """The build's next row for a report of its device (`started`, `built`, `failed`), or None."""
    if event == "started" and build.state == PLACED:
        return _write(connection, build, state=STARTED, reason=None)
    if event == "built" and build.state in (PLACED, STARTED) and sha256 is not None and size_bytes:
        if size_bytes > build.max_bytes:
            return _write(connection, build, state=FAILED, reason="oversized", ended_at=now)
        return _write(connection, build, state=BUILT, reason=None, sha256=sha256, size=size_bytes)
    if event == "failed" and reason in DEVICE_REASONS:
        if reason == REFUSED and build.state == PLACED:
            return _again(connection, build, REFUSED, now)
        return _write(connection, build, state=FAILED, reason=reason, ended_at=now)
    return None


def _on_executor(
    connection: Connection,
    build: Build,
    *,
    event: str,
    reason: str | None,
    sha256: str | None,
    size_bytes: int | None,
    now: datetime,
) -> Build | None:
    """The build's next row for a report of its executor (`stored`, `refused`), or None."""
    if build.state != BUILT:
        return None
    if event == "stored":
        if (sha256, size_bytes) != (build.sha256, build.size_bytes):
            return _write(connection, build, state=FAILED, reason="image_mismatch", ended_at=now)
        return _publish(connection, build, now)
    if event == "refused" and reason in EXECUTOR_REASONS:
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


def _overdue(build: Build, now: datetime) -> bool:
    """The build had its time limit, the grace and - once built - the time of its upload, and is still live."""
    if build.placed_at is None:
        return False
    limit = build.timeout_seconds + GRACE_S + (UPLOAD_S if build.state == BUILT else 0)
    return now - build.placed_at > timedelta(seconds=limit)


def _claim(connection: Connection, build: Build) -> bool:
    """The pass's claim of a build it changes (`_CLAIM`, module docstring, **The job**): True while the build is free
    and still the row the pass read; it never waits."""
    return connection.execute(_CLAIM, (build.id, build.state, build.placements)).fetchone() is not None


def run_pass(
    connection: Connection,
    *,
    root_key: bytes,
    now: datetime,
    online_seconds: int,
    launcher: bool,
) -> Pass | None:
    """The first transaction of a pass of the job (module docstring, **The job**, point 1) in the caller's
    transaction; None while another pass runs. `launcher`: the switch `vm_launcher` is on, so retired images are
    deleted by the launcher's orders too. The placement is `place_pass`, in a transaction of its own after this one."""
    from agent_hub.stream import presence  # noqa: PLC0415 - the stream area imports the device areas

    if not lock(connection):
        return None
    done = Pass()
    live = [_build(row) for row in connection.execute(_LIVE, (LIVE_LIMIT,)).fetchall()]
    executors = set(serving(connection, root_key, now, online_seconds)) if live else set()
    present = presence.online_devices(
        connection, [build.device_id for build in live if build.device_id], now, online_seconds
    )
    judged: list[tuple[Build, str | None]] = []
    for build in live:
        if build.device_id not in present or _overdue(build, now):
            judged.append((build, LOST))
        elif build.executor_id not in executors:
            judged.append((build, EXECUTOR_LOST))
        else:
            judged.append((build, None))
    done.retired = sum(_retire_kind(connection, kind, now) for kind in KINDS)
    if launcher:
        retired = [str(row[0]) for row in connection.execute(_RETIRED, (RETIRED_LISTED,)).fetchall()]
        done.deletes = _deletes(connection, retired, now)
    for build, reason in judged:  # the claims and writes last (module docstring, **The job**)
        if not _claim(connection, build):
            continue  # a report holds the build or changed it: the next pass judges it again
        connection.execute(_CHECKED, (now, build.id))
        if reason is not None:
            _again(connection, build, reason, now)
            done.lost += 1
    return done


def place_pass(connection: Connection, *, root_key: bytes, now: datetime, online_seconds: int) -> int | None:
    """The placement of a pass (module docstring, **The job**, point 2), last and in a transaction of its own: the
    oldest `PLACE_LIMIT` waiting builds to a device with room and an executor; the number placed, None while another
    pass runs. The placement's lock (`agent_hub.scheduler.occupancy.LOCK`, the audit lock) is taken only when free,
    right before the ranking of the first build, and held through the ranking, claim and write of each of the at most
    `PLACE_LIMIT` builds to the commit; the pass never waits for it. The builds this pass places take their room on
    their device (`placed`); the scheduler's occupancy counts every live build (`occupancy.COUNTS`)."""
    from agent_hub.centralbuilds.store import ranked_device  # noqa: PLC0415 - the build loop imports the scheduler
    from agent_hub.scheduler import occupancy  # noqa: PLC0415 - the scheduler imports the central area

    if not lock(connection):
        return None
    waiting = [_build(row) for row in connection.execute(_WAITING, (PLACE_LIMIT,)).fetchall()]
    if not waiting:
        return 0
    executors = serving(connection, root_key, now, online_seconds)
    if not executors or not _try_lock(connection, occupancy.LOCK):
        return 0
    tasks = {
        cast(UUID, row[0]): cast(UUID, row[2])
        for row in connection.execute(_TASKS, (sorted({str(build.task_id) for build in waiting}),)).fetchall()
    }
    taken: dict[str, tuple[int, int]] = {}
    placed = 0
    for build in waiting:
        refused = frozenset({str(build.device_id)}) if build.reason == REFUSED and build.device_id else frozenset()
        wg = tasks.get(build.task_id)
        if wg is None:
            continue  # the build's task is not known: it waits, shown by its state
        device = ranked_device(
            connection,
            wg,
            build.cpus,
            DEVICE_FEATURE,
            now=now,
            online_seconds=online_seconds,
            placed=taken,
            refused=refused,
        )
        if device is None or not _claim(connection, build):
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


def _retire_kind(connection: Connection, kind: str, now: datetime) -> int:
    """Retire every published image of `kind` but the `KEPT` newest by the order of their builds (module docstring,
    **Ranking**), at most `RETIRE_LIMIT` at once; the number retired."""
    rows = connection.execute(_TO_RETIRE, (kind, KEPT, RETIRE_LIMIT)).fetchall()
    if rows:
        connection.execute(_RETIRE, (now, [str(row[0]) for row in rows]))
    return len(rows)


def _deletes(connection: Connection, retired: list[str], now: datetime) -> int:
    """Queue the launcher's delete of every retired image a device's launcher still reports (module docstring); the
    number queued. A device whose queue is busy or full now, or that is no platform device, gets no order now; the next
    pass tries again."""
    from agent_hub.launcher import orders  # noqa: PLC0415 - optional: only while the switch vm_launcher is on

    if not retired:
        return 0
    queued = 0
    for device, sha256 in connection.execute(_HOLDERS, (retired, DELETES_PER_PASS)).fetchall():
        try:
            orders.enqueue(connection, device, "delete", {"image_sha256": sha256}, now=now, order_id=UUID(uuid7()))
        except (orders.QueueBusy, orders.QueueFull, orders.NotPlatform):
            continue
        queued += 1
    return queued


# -- the reads ------------------------------------------------------------------------------------------------------


def _images(connection: Connection, now_serving: Serving) -> list[dict[str, Any]]:
    """The current and previous image of each kind with their address while their executor serves, then the newest
    retired ones without."""
    found: list[dict[str, Any]] = []
    for kind in KINDS:
        for index, row in enumerate(connection.execute(_CURRENT, (kind, KEPT)).fetchall()):
            image = _image(row)
            found.append(image_json(image, "current" if index == 0 else "previous", now_serving.address(image)))
    found.extend(
        image_json(_image(row), "retired", None) for row in connection.execute(_RETIRED, (RETIRED_LISTED,)).fetchall()
    )
    return found


def start_image(
    connection: Connection, kind: str, *, root_key: bytes, now: datetime, online_seconds: int
) -> dict[str, Any] | None:
    """The image a launcher's start order of a VM of `kind` names (ADR-2020 section 3 point 1): the current image of
    the kind as `{sha256, size_bytes, address}` (`contracts/launcher/objects.json#/$defs/image`, signed with the order),
    or None while the kind has no current image, its executor serves no images (`serving`) or its address exceeds the
    bound - then no start order is queued. The producer of the start orders (ML-09) takes the image from here; the
    launcher fetches it from the address with a request signed with its device key and checks the SHA-256 and the size
    before it uses it."""
    if kind not in KINDS:
        raise ValueError(f"unknown image kind {kind!r}")
    row = connection.execute(_CURRENT, (kind, 1)).fetchone()
    if row is None:
        return None
    image = _image(row)
    found = _serving(connection, root_key, now, online_seconds).address(image)
    if found is None:
        return None
    return {"sha256": image.sha256, "size_bytes": image.size_bytes, "address": found}


def _owners(connection: Connection, builds: list[Build]) -> dict[UUID, tuple[UUID, UUID]]:
    if not builds:
        return {}
    rows = connection.execute(_TASKS, (sorted({str(build.task_id) for build in builds}),)).fetchall()
    return {cast(UUID, row[0]): (cast(UUID, row[1]), cast(UUID, row[2])) for row in rows}


def device_view(
    connection: Connection, device: UUID, *, root_key: bytes, now: datetime, online_seconds: int
) -> dict[str, Any]:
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
                "channel": bounded(_channel(connection, build.executor_id, cache)),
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
    images = _images(connection, _serving(connection, root_key, now, online_seconds))
    return {"images": images, "builds": builds, "stores": stores}


def listing(connection: Connection, *, root_key: bytes, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/platform/images` (module docstring, **Reads**): the newest builds and images, each newest first; an
    image's address only while it is not retired and its executor serves images."""
    images = [_image(row) for row in connection.execute(_NEWEST_IMAGES, (LIST_LIMIT,)).fetchall()]
    current = {kind: [str(row[0]) for row in connection.execute(_CURRENT, (kind, KEPT)).fetchall()] for kind in KINDS}
    now_serving = _serving(connection, root_key, now, online_seconds)

    def state(image: Image) -> str:
        if image.retired_at is not None:
            return "retired"
        named = current.get(image.kind, [])
        return "current" if named[:1] == [image.sha256] else "previous"

    return {
        "builds": [build_json(_build(row)) for row in connection.execute(_NEWEST_BUILDS, (LIST_LIMIT,)).fetchall()],
        "images": [
            image_json(image, state(image), None if image.retired_at is not None else now_serving.address(image))
            for image in images
        ],
    }
