"""The images of the VMs: the hub's order of a build, its placement and the registry of images by digest (ADR-2020
D-2020-8, package ML-05; migration `20261223114500_vm_images`; switch `central_images`).

An image of the VMs (`golden`, the image of the session VMs; `work`, the image of the work VMs) is built once and
fetched by every device by its address and SHA-256, so a new program pinned in an image needs a new image and no update
of the devices (rule E-96: nothing new on the macOS of a device; rule E-76: the hub decides, the device carries out).

**Order** (`order`, `POST /v1/platform/image-builds`, the operator with the platform root): a build of one kind of one
commit of this repository, with the fixed task the build VM belongs to and is billed to (as a build rule's task, ADR-538
section 4c point 3), its cores (a size of the package catalogue; an order that names none gets the hub's one default,
`agent_hub.vm_size.DEFAULT_CPUS`, 1 core, rule E-78), its time limit and its size limit. The orders of a
kind are serialized: an order takes the kind's transaction lock (`ORDER_LOCK`) only when it is free and is refused
`409 conflict` while another order of the kind holds it (the operator orders again), so no order waits and two orders
never both stay waiting. One build of a kind and commit lives at a time: a repeated order of a build that lives or was
published answers that build and changes nothing. A new order supersedes every build of its kind that still waits
(`superseded`, reason `newer_order`, at most `SUPERSEDE_LIMIT`); a placed build is never stopped for a newer one. It
claims those builds before it writes anything, never waiting (`_FREE_WAITING`, `FOR UPDATE SKIP LOCKED`): while a report
or a pass of the job holds one of them, the order is refused whole with `503 unavailable` and `Retry-After`
(`agent_hub.errors.busy`), nothing written, and the operator orders again.

**States** (`hub.vm_image_build`, one row per build, every change of state kept in `hub.row_history`):
`waiting` -> `placed` (the job chose the device and the executor) -> `started` -> `built` (the device reported the
image's SHA-256 and size) -> `published` (the executor reported that it keeps exactly that image; the row of
`hub.vm_image`). A device's `failed` ends the build `failed` with its reason, except `refused` (the device refused the
build's VM before it existed): the build waits again, and every device that refused it stays out of its placements
within the hold of a refusal (`_refusing`, each from the time of its own refusal, which no later try or placement
moves), as the central builds leave out every device that refused within it, then judged again. A build whose
device or executor is lost, or that is overdue, waits again (`lost`, `executor_lost`); its fourth placement that ends so
ends it `failed`. The executor's `refused` (the archive does not match what the device reported, or is too large) ends
it `failed`. A build whose task the hub no longer holds (the tables name no task by a foreign key) ends `failed` with
`no_task`: the job ends it, a waiting one also while no executor serves, a report of it ends it under its row's lock
before anything of it is published, and neither list of a device's read names it (the builds placed on the device
and the builds its executor keeps, `device_view`); the operator's `listing` shows it among the newest builds with its
failure `no_task`, on purpose.

**Attempts**: every placement counts one more in `placements`, the build's attempt; the device's and the executor's
part of a build name it (`device_view`), every report names it again, and a report of another attempt - a delayed
report of a placement that was lost and placed anew under the same ID - changes nothing and answers the state.

**Ranking**: the images of a kind rank by the order of their builds (`ordinal`, one more than every earlier order of
the kind, written under the kind's order lock, so the order the lock serialized is the ranking whatever the clock
said), never by when they were published: the newest order's image is current whatever finished first. The
publications and retirements of a kind are serialized by the kind's transaction lock (`PUBLISH_LOCK`), taken only when
free: a publication inserts its image and retires every image of its kind beyond the `KEPT` newest in one transaction
under it, so at every commit a kind has at most `KEPT` images that are not retired, and an older build that publishes
after a newer one goes straight to previous or retired. A `stored` report that finds the kind's lock held changes
nothing and is answered `503 unavailable` with `Retry-After` (`agent_hub.errors.busy`): the executor sends it again
(part 2 of ML-05 carries that out). A retirement is never dated before the image's publication.

**The job** (`images.loop`, `agent_hub.images.jobs`), one pass at a time (`LOCK`, taken only when free), in a first
transaction, one of the launcher's deletes and one more per waiting build it tries; each reads its builds without a
lock, by its own bounded selection, decides in memory and claims at its end only the builds it changes, each only while
it is free and still the row it read (`_check_live` all live builds at once, `_claim` one waiting build, `FOR UPDATE
SKIP LOCKED` with the state and placements read; a build a report holds or changed meanwhile is left to the next pass):

1. `run_pass`: first the verification of the executors (**Executors**), then the `LIVE_LIMIT` live builds checked
   longest ago (`checked_at`, so every live build is reached in turn):
   a lost or overdue one goes back to waiting (or ends), and so does one that has not started on a device that no
   longer takes builds (its runner below the minimum version or `DEVICE_FEATURE` gone; a started one runs on), one
   whose task is gone ends, every other is marked checked;
   before those claims the retirement of each kind whose lock is free - every published image of the kind but the
   `KEPT` newest.
2. `delete_pass`, in a transaction of its own and only while the switch `vm_launcher` is on: the launcher's order to
   delete a retired image a device's launcher still reports (`_deletes`, `agent_hub.launcher.orders.enqueue`, which
   never waits for the audit lock), on a bounded page of the reports after a cursor and once per report: another delete
   of the same image only after a
   report evidenced - measured and received - once the earlier delete ended; never of an image a queued start of the
   device names, a start of it ended since the report (both checked again under the device's queue lock), or a live
   build on the device has the digest of; within a device the images never tried first.
3. `place_pass`, last: the `PLACE_LIMIT` waiting builds tried longest ago (`checked_at`, so a build that cannot be
   placed now never holds back the others), each in a transaction of its own that does nothing else, so a call that
   waits for the audit lock waits for one build at most and gets the lock before the next. Before the
   placement's lock it reads, under the pass lock, the live builds of every device and executor (`_DEVICE_LOAD`,
   `_EXECUTOR_LOAD`: only a placement pass makes a build live, and a report or an order only lowers what they hold)
   and the plan of the build, its workgroup's candidates (`load.candidates`); then it takes the placement's lock
   (`agent_hub.scheduler.occupancy.try_lock`, after the audit lock) only when free and holds it only through the
   ranking of the plan on what holds now (the plan's devices still online candidates of the workgroup, `load.current`,
   and the occupancy, the disk reservations, the classes, the bookings and the announced feature, read again after the
   lock), the claim and the write of its one build to its commit, so a call that appends an audit row waits for no read
   of the candidates. Its admission is atomic: a build is placed only on a device that has room for the build's size in
   its own class, however many builds it holds - judged as a placed test run's target is (ADR-1776),
   never by the workgroup's session VM: the class offers the size, the disk of its clone fits the measured figures less
   every promise of disk not yet measured (the hub's reservations, the live image builds not started yet or started
   since the measurement among them, those placed before it in the same pass included, judged against the same disk
   figures; a device without measured disk figures takes none), its RAM by the class table beside the live builds' RAM,
   and its free CPU beside the cores of the live builds its report does not show yet
   (`agent_hub.centralbuilds.store.ranked_device` with `sized`), and beside every start the hub promised
   there that its report does not show yet: no other open grant unless the device may hold several (`starts._offering`,
   "Several grants per device"), and its reported RAM covers the VM beside everything booked on it, the open grants
   included (`_booking`, `agent_hub.capacity.room.has_room`); the placed build records the disk and the RAM it was
   admitted on (`disk_mib`, `memory_mib`), which every admission of RAM counts until its report shows the build VM -,
   and only with an executor among `serving`, the one with the fewest live builds first, while fewer than
   `LISTED_BUILDS` builds live in the whole hub; otherwise it waits and is marked
   tried, with the reason `UNMEASURED_DISK` and a log line while devices that would take it report no measured disk
   figures (`_waits`). A pass
   that finds the lock held for a build marks it tried and does not place it; a later pass tries it again, the next
   one at the earliest, after the builds never tried. A build none of whose planned candidates fits any more under the
   lock is marked tried as well and planned anew by that later pass. While the switch is on, every live build counts as
   a work unit on its device in the scheduler's occupancy (`agent_hub.scheduler.occupancy.IMAGE_BUILDS`, ADR-1452).

No request waits for a build's row: a report's claim (`_MINE_LOCKED`, `FOR UPDATE SKIP LOCKED`) skips a row a pass or
another report holds and answers `503 unavailable` with `Retry-After` (**Reports**), and an order claims the waiting
builds it supersedes the same way and is refused whole while one is held (**Order**). No statement of a pass waits for
a lock either.

**Duplicate digests**: a build whose stored image has the SHA-256 of an image another build published already (the
same bytes built twice) ends `failed` with the reason `duplicate_image`; the image stays the earlier build's, with its
own place among the newest of its kind, and the operator orders another commit when a new image is wanted. The
publications of one digest are serialized across the kinds by the digest's transaction lock (`DIGEST_LOCK`), taken
only when free after the kind's: a `stored` report that finds it held changes nothing and is answered `503
unavailable` with `Retry-After`, so the insert of an image never waits for another kind's uncommitted insert of the
same digest.

**Executors**: which central executors keep images - a valid central certificate by the verified platform log and the
feature `EXECUTOR_FEATURE` announced - only the job verifies, at the start of each pass (`verify_executors`: the newest
certificate of each device that announced the feature, whatever the history of the certificates, and, on a cold cache,
the whole platform log); it records at most `EXECUTORS_MAX` of them with the time of the verification in
`hub.vm_image_executor` and drops the others.
Every request reads that record (`serving`, `serves`): the executors verified within `FRESH_S`, newest first and
at most `EXECUTORS_MAX`, then online now and with a usable channel (`_carries`, `usable_channel`), each statement
bounded whatever the history; it never verifies a certificate or the platform log itself (ADR-1191). An executor the
job no longer verifies serves nothing after the next pass, and none serves longer than `FRESH_S` after the last
verification. An executor whose newest channel cannot carry an image (no usable channel, `usable_channel` lists the
conditions) serves nothing at once: the placement passes it over, the job sends its live builds back
(`EXECUTOR_LOST`), its reports publish nothing, and the hub reports the channel as a warning once per change
(`_unusable` says what a change is), also while no image is published; an executor that reported no channel serves
nothing either and is not reported.

**Reports** (`report`, `POST /v1/device/image-builds/{id}/report`): only from the build's device (`started`, `built`,
`failed`) or its executor (`stored`, `refused`) while that executor serves images now (`serves`: an executor that
ended - offline, below the minimum version or its channel gone or unusable at once; decertified or its feature gone
from the job's next pass on, **Executors** - publishes nothing), each of the build's current attempt; a report that
does not fit the build's state, its attempt or its executor changes nothing and answers the state. The build's row
is read and claimed only for its device or executor and never waited for (`_MINE_LOCKED`): another caller gets `404`
and can hold nothing, and a row another transaction holds is answered `503 unavailable` with `Retry-After`. A device's
`built` report, which makes its live build need the image's digest, takes the device's launcher queue lock the job's
deletes are decided under, only when free, and changes nothing while a delete of that digest is queued for the device
(`_establishes`, `503` as well).

**Reads**: `device_view` (`GET /v1/device/images`) - the images a device may fetch with their address, the retired ones
it deletes (none a queued start of the device names, a start of it ended since the device's launcher report, or a live
build on it has the digest of), the builds placed on it
(each with its executor's channel while that executor serves images; one that has not started only while the device
takes builds now) and, while
the calling device serves images itself, the builds whose image it keeps; `listing` (`GET /v1/platform/images`) - the
newest builds and images for the operator. Each is a handful of index probes with a fixed bound; `device_view` reads
all of them in one statement (`_VIEW`, `view_read`), and the images and their states of `listing` come from one. An
image has an address, and `start_image` names it, only while its executor is one of `serving`: the image of an
executor that ended is served nowhere and named in no start order; moving an image to another executor is part 2 of
ML-05.

**Switched off** (`central_images`): no route exists, the job runs nothing, and the occupancy counts no image build;
the rows stay as they are. Switched on again, the job's loss check reaches every live build in turn and sends back or
ends what went stale meanwhile (`lost`, `executor_lost`, `no_task`, overdue), and the placement goes on with the
waiting ones.

The image itself never enters the hub's database: the executor keeps it and serves it on its archive channel
(`ADDRESS`, ADR-538 section 4b point 3); the hub keeps its digest, size, commit, executor and states.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.audit.recorder import unchanged
from agent_hub.capacity import room, starts
from agent_hub.central import store as central
from agent_hub.central.buildrule import MAX_BYTES_RANGE, TIMEOUT_DEFAULT, TIMEOUT_RANGE
from agent_hub.centralbuilds.loop import MAX_PLACEMENTS  # placements of one build at most, as a central build's
from agent_hub.centralbuilds.store import TRY_BUILD_LOCK, ranked_device, refusal_hold
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept as db_kept
from agent_hub.device import runner_version
from agent_hub.errors import HubError, busy
from agent_hub.images.states import BUILT, LIVE, LIVE_SQL, PLACED, STARTED
from agent_hub.launcher import orders
from agent_hub.launcher.models import ADDRESS_MAX, ADDRESS_PATTERN
from agent_hub.platformjoin.store import certified_seqs
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.scheduler import load as scheduler_load
from agent_hub.stream import presence

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.images")

KINDS = ("golden", "work")
WAITING = "waiting"
PUBLISHED, FAILED, SUPERSEDED = "published", "failed", "superseded"
DEVICE_EVENTS = ("started", "built", "failed")
EXECUTOR_EVENTS = ("stored", "refused")
DEVICE_REASONS = ("exit", "timeout", "oversized", "refused")
"""The closed reasons of a device's `failed`: the build's own exit, its time limit, its size limit, or the device
refused the build's VM before it existed (ADR-1774 section 1.4)."""
EXECUTOR_REASONS = ("image_mismatch", "image_incomplete", "oversized")
"""The closed reasons of an executor's `refused` (the archive channel's refusals of an upload, ADR-538 section 4b)."""
NEWER_ORDER, LOST, EXECUTOR_LOST, REFUSED = "newer_order", "lost", "executor_lost", "refused"
NO_TASK = "no_task"
"""The reason a build ends `failed` whose task the hub no longer holds (module docstring, **States**)."""
UNMEASURED_DISK = "unmeasured_disk"
"""The reason a waiting build carries while the devices that would take it report no measured disk figures (module
docstring, **The job**): the operator's list shows it (`listing`), the job logs it, and the next placement after a
measured heartbeat clears it (runbook `golden-image-release.md`)."""
DUPLICATE_IMAGE = "duplicate_image"
"""The reason a build ends `failed` whose stored image another build published already (module docstring)."""
DEVICE_FEATURE = "vm.image_build"
"""Announced by a runner device that carries out the builds of `GET /v1/device/images` (ML-05, second part)."""
EXECUTOR_FEATURE = "central.images"
"""Announced by a central executor that keeps images and serves them on its archive channel (ML-05, second part)."""
KEPT = 2
"""The published images of a kind that are not retired: the current one and the one before. Today's runner keeps
only the current one on a device (rule E-96, amendment of 2026-12-26, `agent_runner.vm.golden_cleanup`)."""
DEFAULT_MAX_BYTES = 16 * 1024**3
"""The size limit of an image an order names none of: a disk image of the VMs, larger than the image archive of a
build rule (`buildrule.MAX_BYTES_DEFAULT`), within the same bound (`buildrule.MAX_BYTES_RANGE`). The time limit and both
bounds are the build rules' (`buildrule.TIMEOUT_DEFAULT`, `TIMEOUT_RANGE`, `MAX_BYTES_RANGE`): a build VM the hub
orders, with the same limits."""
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
"""Retired images a device is told to delete (`device_view`), newest first: a device that holds older ones gets the
launcher's delete of each by the launcher's report of what it holds (`_deletes`)."""
LISTED_BUILDS = 256
"""Live builds of the whole hub at most (`_Load.executor`), and so the entries of each list of `device_view`: the bound
of one answer and of one order, no capacity of a device. A device takes builds as long as its CPU, RAM and disk hold
them (module docstring, **The job**); as no more builds than this live at all, the read of a device and of an executor
names every build it has, and one order supersedes every waiting build of its kind (`SUPERSEDE_LIMIT`)."""
LOCK = 2020_0005
"""The transaction lock of the job's passes: one pass at a time, taken only when free."""
ORDER_LOCK = 2020_0006
"""With the kind's hash, the transaction lock of the orders of one kind (module docstring, **Order**)."""
PUBLISH_LOCK = 2020_0007
"""With the kind's hash, the transaction lock of the publications and retirements of one kind (module docstring,
**Ranking**), taken only when free."""
DIGEST_LOCK = 2020_0008
"""With the hash of the image's SHA-256, the transaction lock of the publications of one digest across the kinds
(module docstring, **Duplicate digests**), taken only when free: the insert of an image by its digest, the primary key
of `hub.vm_image`, never waits for another kind's uncommitted insert of the same digest."""
PASS_SECONDS = 30.0
"""The interval of the job's passes (`agent_hub.images.jobs.INTERVAL_SECONDS` is this value)."""
FRESH_S = 3 * int(PASS_SECONDS)
"""How long the job's verification of an executor counts (`hub.vm_image_executor.verified_at`, module docstring,
**Executors**): three passes, so one or two passes another process's lock held back or that failed take no executor
out, and a job that stopped makes no executor serve for longer."""
EXECUTORS_MAX = 32
"""Executors that keep images one verification records and one read names at most (`verify_executors`, `_SERVING`):
the verification keeps the first by ID and logs a cut once per pass (`images.executors cut`), never in silence."""
SUPERSEDE_LIMIT = 257
"""Waiting builds of a kind one order supersedes at most (`order`, `_FREE_WAITING`): the waiting builds of a kind are
the newest order and the builds the job sent back from live (`lost`, `executor_lost`, `refused`) - no more than live at
all (`LISTED_BUILDS`) and that one, since a build waits only by its order, which superseded every other, or after it
lived: so this names all of them."""
ADDRESS = "{channel}/archive/v1/images/{sha256}"
"""Where a device fetches an image: the archive channel of the executor that keeps it (ADR-538 section 4b point 3),
with a request the device signs; the device checks the SHA-256 before it uses the image (D-2020-8)."""
URL_RE = re.compile(ADDRESS_PATTERN)
"""The one form of an address (and of a channel) in every contract, the launcher's (`ADDRESS_PATTERN` and
`ADDRESS_MAX` of `agent_hub.launcher.models`): `$defs/start_image/address` of `contracts/launcher/objects.json` and the
addresses and channels of `GET /v1/device/images` and `GET /v1/platform/images`. A channel the executor reported may
be as long, so an address built from it can exceed the bound: such a channel is no usable channel (`usable_channel`)."""
PLACE_LIMIT = 2
"""Waiting builds one pass of the job ranks at most, those tried longest ago first; the rest wait for the next pass.
Each is ranked and placed in a transaction of its own (`place_pass`), which reads the scheduler's candidates of the
build's workgroup before it takes the audit lock and holds that lock only for the ranking of the plan on what is
promised now, the claim and the write: one ranking per hold, whatever this bound is. The timing tests of
`tests/platform/hub/images/` run in the heavy test run of their directory (`tests/platform/heavy-suites.json`); figures
of the placement pass stand in the entry F-PR2579 of docs/platform/hub-call-inventory. The waiting builds that do not
fit wait for the next passes, every 30 s."""

COLUMNS = (
    "id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason, device_id, executor_id,"
    " placements, sha256, size_bytes, created_at, placed_at, ended_at, ordinal, disk_mib, started_at, memory_mib,"
    " refused, refused_at"
)
_ONE = f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE id = %s"
_MINE = _ONE + " AND (device_id = %s OR executor_id = %s)"
"""The build only for its device or its executor: every other caller learns nothing of it (`404`)."""
_MINE_LOCKED = _MINE + " FOR UPDATE SKIP LOCKED"
"""A report's claim of its build, never waiting: a row another transaction holds is not returned (`report`)."""
_SAME = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE kind = %s AND source_commit = %s"
    " AND state NOT IN ('failed', 'superseded')"
)
_INSERT = (
    "INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state,"
    " placements, created_at, ordinal) SELECT %(id)s, %(kind)s, %(commit)s, %(task)s, %(cpus)s, %(limit)s, %(size)s,"
    " 'waiting', 0, %(now)s, coalesce(max(ordinal), 0) + 1 FROM hub.vm_image_build WHERE kind = %(kind)s"
)
"""A new order, its `ordinal` one more than every earlier order of its kind, read and written under the kind's order
lock (`ORDER_LOCK`; the newest of the kind by the index `vm_image_build_ordinal`): the order the lock serialized is the
order of the ranking, whatever the clock said."""
_KIND_WAITING = "SELECT id FROM hub.vm_image_build WHERE kind = %s AND state = 'waiting' ORDER BY id LIMIT %s"
"""The waiting builds of a kind, read without a lock (the index `vm_image_build_kind_waiting`)."""
_FREE_WAITING = _KIND_WAITING + " FOR UPDATE SKIP LOCKED"
"""An order's claim of the waiting builds of its kind it supersedes, never waiting: a row a report or a pass holds is
not returned (`order`)."""
_SUPERSEDE = (
    "UPDATE hub.vm_image_build SET state = 'superseded', reason = 'newer_order', ended_at = %s"
    " WHERE id = ANY(%s::uuid[]) AND state = 'waiting'"
)
"""Supersede the waiting builds the order claimed (`_FREE_WAITING`): rows its own transaction holds, so it waits for
nothing."""
_WAITING = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE state = 'waiting'"
    " AND id <> ALL(%s::uuid[]) ORDER BY checked_at NULLS FIRST, created_at, id LIMIT 1"
)
"""The waiting build tried longest ago (never tried first, then the oldest) that is none of the given ones, those the
same pass of the job tried already (fewer than `PLACE_LIMIT`), read without a lock (the index
`vm_image_build_waiting`)."""
_LIVE = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE state IN ({LIVE_SQL}) ORDER BY checked_at NULLS FIRST, id LIMIT %s"
)
"""The live builds checked longest ago, read without a lock (the index `vm_image_build_live`)."""
_CHECKED = "UPDATE hub.vm_image_build SET checked_at = %s WHERE id = %s"
_CLAIM = "SELECT 1 FROM hub.vm_image_build WHERE id = %s AND state = %s AND placements = %s FOR UPDATE SKIP LOCKED"
"""A pass's claim of one build it changes, at its end: the row only while no report holds it and it is still the row
the pass read (state and placements; every change of a build changes one of them or ends it)."""
_CHECK_LIVE = (
    "WITH free AS (SELECT b.id FROM unnest(%s::uuid[], %s::text[], %s::int[]) r(id, state, placements)"
    " JOIN hub.vm_image_build b ON b.id = r.id AND b.state = r.state AND b.placements = r.placements"
    " FOR UPDATE OF b SKIP LOCKED)"
    " UPDATE hub.vm_image_build b SET checked_at = %s FROM free WHERE b.id = free.id RETURNING b.id"
)
"""`_CLAIM` and `_CHECKED` of all live builds a pass judged (at most `LIVE_LIMIT`) in one statement (`run_pass`): it
claims those that are free and still the row the pass read, never waiting, marks them checked and returns their IDs."""
_TASK = "SELECT id, org_id, wg_id FROM hub.task WHERE id = %s"
_TASKS = "SELECT id, org_id, wg_id FROM hub.task WHERE id = ANY(%s::uuid[])"
_CHANNELS = (
    "SELECT e.id, (SELECT c.url FROM hub.central_channel c WHERE c.executor_id = e.id ORDER BY c.id DESC LIMIT 1)"
    " FROM unnest(%s::uuid[]) e(id)"
)
"""The newest archive channel of each executor in one statement, each one probe of the index
`central_channel_executor` (as `agent_hub.central.channel.NEWEST` reads one)."""
_DEVICE_LOAD = (
    f"SELECT device_id::text, cpus, count(*) FROM hub.vm_image_build WHERE state IN ({LIVE_SQL})"
    " GROUP BY device_id, cpus"
)
"""The live builds of every device by size, read under the pass lock before the placement's lock (`place_pass`; the
index `vm_image_build_device`; one row per device and size)."""
_EXECUTOR_LOAD = (
    "SELECT executor_id, count(*) FROM hub.vm_image_build WHERE executor_id = ANY(%s::uuid[])"
    f" AND state IN ({LIVE_SQL}) GROUP BY executor_id"
)
"""The live builds the serving executors keep, read under the pass lock (`place_pass`; the index
`vm_image_build_executor`)."""
_UPDATE = (
    "UPDATE hub.vm_image_build SET state = %(state)s, reason = %(reason)s, device_id = %(device)s,"
    " executor_id = %(executor)s, placements = %(placements)s, sha256 = %(sha256)s, size_bytes = %(size)s,"
    " placed_at = %(placed_at)s, ended_at = %(ended_at)s, disk_mib = %(disk)s, started_at = %(started)s,"
    " memory_mib = %(memory)s, refused = %(refused)s::uuid[], refused_at = %(refused_at)s::timestamptz[]"
    " WHERE id = %(id)s"
)
_PUBLISH = (
    "INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal,"
    " published_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (sha256) DO NOTHING RETURNING sha256"
)
_ON_DEVICE = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE device_id = %(device)s AND state IN ({LIVE_SQL})"
    " ORDER BY created_at, id LIMIT %(listed)s"
)
"""The live builds placed on a device, at most `LISTED_BUILDS` (the index `vm_image_build_device`; part of `_VIEW`)."""
_ON_EXECUTOR = (
    f"SELECT {COLUMNS} FROM hub.vm_image_build WHERE executor_id = %(device)s AND state IN ({LIVE_SQL})"
    " ORDER BY created_at, id LIMIT %(listed)s"
)
"""The live builds whose image a device keeps, at most `LISTED_BUILDS` (the index `vm_image_build_executor`; part of
`_VIEW`)."""
_SERVING = (
    "SELECT executor_id FROM hub.vm_image_executor WHERE verified_at > %s"
    " ORDER BY verified_at DESC, executor_id LIMIT %s"
)
"""The executors the job verified within `FRESH_S`, newest first, at most `EXECUTORS_MAX` (the index
`vm_image_executor_verified`): the reads' and the placement's executors, never verified in a request (module
docstring, **Executors**)."""
_SERVES = "SELECT 1 FROM hub.vm_image_executor WHERE executor_id = %s AND verified_at > %s"
"""One executor's verification within `FRESH_S`, a probe of the primary key (`serves`)."""
_CANDIDATES = (
    "SELECT d.id, c.seq, d.certified_seq FROM hub.device d CROSS JOIN LATERAL (SELECT seq FROM hub.central_certificate"
    " WHERE device_id = d.id ORDER BY seq DESC LIMIT 1) c WHERE d.kind = 'platform' AND d.state = 'active'"
    " AND d.certified_seq IS NOT NULL AND %s = ANY(d.features) ORDER BY d.id"
)
"""The active platform devices that announced a feature, each with the `seq` of its newest central certificate and that
of its certification (`verify_executors`). It starts from the devices and probes the primary key of
`hub.central_certificate` once for each, so its cost never grows with the certificates the hub keeps (E-66), unlike
`agent_hub.central.store.EXECUTORS`, which reads all of them."""
_VERIFIED = (
    "INSERT INTO hub.vm_image_executor (executor_id, verified_at) SELECT e, %s FROM unnest(%s::uuid[]) e"
    " ON CONFLICT (executor_id) DO UPDATE SET verified_at = excluded.verified_at"
)
"""Record the executors the job verified now, at most `EXECUTORS_MAX` in one statement (`verify_executors`)."""
_UNVERIFIED = "DELETE FROM hub.vm_image_executor WHERE NOT (executor_id = ANY(%s::uuid[]))"
"""Drop every executor the job no longer verifies (`verify_executors`): each pass leaves at most the `EXECUTORS_MAX` it
recorded, so the statement reads at most those and the ones of the pass before it."""
_NEWEST_BUILDS = f"SELECT {COLUMNS} FROM hub.vm_image_build ORDER BY created_at DESC, id DESC LIMIT %s"
IMAGE_COLUMNS = "sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal, published_at, retired_at"
_CURRENT = (
    f"SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL ORDER BY ordinal DESC LIMIT %s"
)
"""The newest images of a kind by the order of their builds (module docstring, **Ranking**; `vm_image_current`)."""
_VIEW_IMAGES = (
    f"SELECT {IMAGE_COLUMNS}, part, n FROM ("
    + " UNION ALL ".join(
        f"(SELECT {IMAGE_COLUMNS}, {part} AS part, row_number() OVER (ORDER BY ordinal DESC) AS n"
        f" FROM (SELECT {IMAGE_COLUMNS} FROM hub.vm_image WHERE kind = '{kind}' AND retired_at IS NULL"
        f" ORDER BY ordinal DESC LIMIT {KEPT}) k)"
        for part, kind in enumerate(KINDS)
    )
    + f" UNION ALL (SELECT {IMAGE_COLUMNS}, {len(KINDS)} AS part,"
    " row_number() OVER (ORDER BY retired_at DESC, sha256 DESC) AS n FROM (SELECT"
    f" {IMAGE_COLUMNS} FROM hub.vm_image WHERE retired_at IS NOT NULL"
    f" ORDER BY retired_at DESC, sha256 DESC LIMIT {RETIRED_LISTED}) i"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = %(device)s AND o.state = 'queued'"
    " AND o.kind = 'start' AND o.spec -> 'image' ->> 'sha256' = i.sha256)"
    " AND NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = %(device)s AND o.kind = 'start'"
    " AND o.spec -> 'image' ->> 'sha256' = i.sha256 AND o.ended_at >= coalesce((SELECT least(r.measured_at,"
    " r.received_at) FROM hub.launcher_report r WHERE r.device_id = %(device)s), '-infinity'::timestamptz))"
    " AND NOT EXISTS (SELECT 1 FROM hub.vm_image_build b WHERE b.device_id = %(device)s"
    f" AND b.state IN ({LIVE_SQL}) AND b.sha256 = i.sha256))) v ORDER BY part, n"
)
"""The images of `device_view` in one statement, so one snapshot names their states: per kind the `KEPT` newest that
are not retired (`vm_image_current`; `n` 1 the current, 2 the previous), then of the `RETIRED_LISTED` newest retired
ones (`vm_image_retired`, read first and bounded, so the statement reads at most `RETIRED_LISTED` retired images
whatever the history and the device's orders) those the device may delete - none a queued start of the device names, a
start of it ended at or after the evidence of the device's launcher report (`_REPORT_PAGE`'s evidence, the earlier of
its measurement and its receipt; any ended start while the device has no report; `launcher_report_pkey` and
`launcher_order_image_start`, one probe each) or a live build on it has the digest of (as `_HOLDERS` and `_NEEDED`) -,
so the read never tells a device to delete an image it still needs: after a start of it ended, it lists the image again
only once a later report evidences that the device still holds it. An image the read leaves out is not replaced by an
older one: an older retired image the device still holds gets its delete from the job by the launcher's report
(`_deletes`), as one beyond the `RETIRED_LISTED` newest does."""
_BUILD_TYPES = (
    "uuid", "text", "text", "uuid", "integer", "integer", "bigint", "text", "text", "uuid", "uuid", "integer", "text",
    "bigint", "timestamptz", "timestamptz", "timestamptz", "bigint", "bigint", "timestamptz", "bigint", "uuid[]",
    "timestamptz[]",
)  # fmt: skip
"""The types of `COLUMNS` (migration `20261223114500_vm_images`), for the typed empty columns of `_VIEW`."""
_IMAGE_TYPES = ("text", "text", "bigint", "uuid", "text", "uuid", "bigint", "timestamptz", "timestamptz")
"""The types of `IMAGE_COLUMNS`, likewise."""
_NO_BUILD = ", ".join(f"NULL::{kind}" for kind in _BUILD_TYPES)
_NO_IMAGE = ", ".join(f"NULL::{kind}" for kind in _IMAGE_TYPES)
_NO_OWNER = "NULL::uuid, NULL::uuid"
_ONLY_EXECUTOR = ", ".join(
    "s.executor_id" if name.strip() == "executor_id" else f"NULL::{kind}"
    for name, kind in zip(COLUMNS.split(","), _BUILD_TYPES, strict=True)
)
"""The columns of a build that name only an executor of `_SERVING_NOW` (part 1 of `_VIEW`)."""
_SERVING_NOW = (
    "SELECT e.executor_id, (SELECT c.url FROM hub.central_channel c WHERE c.executor_id = e.executor_id"
    " ORDER BY c.id DESC LIMIT 1) AS channel FROM (SELECT executor_id FROM hub.vm_image_executor"
    " WHERE verified_at > %(fresh)s ORDER BY verified_at DESC, executor_id LIMIT %(executors)s) e"
    f" JOIN hub.device d ON d.id = e.executor_id AND {runner_version.meets_sql('d')}"
    " WHERE EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = e.executor_id"
    " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(online)s)"
)
"""The executors `serving` reads in three statements, in one: verified within `FRESH_S` (`_SERVING`), their runner at
the minimum version and online now (`agent_hub.central.store.online`), each with its newest channel (`_CHANNELS`)."""
_B_COLUMNS = ", ".join(f"b.{name.strip()}" for name in COLUMNS.split(","))
_VIEW = (
    f"WITH s AS ({_SERVING_NOW})"
    f" (SELECT 0 AS part, 0::bigint AS n, {_NO_BUILD}, {_NO_OWNER}, {_NO_IMAGE}, NULL::text AS channel"
    " FROM hub.device d WHERE d.id = %(device)s AND %(feature)s = ANY(d.features)"
    f" AND {runner_version.meets_sql('d')})"
    f" UNION ALL (SELECT 1, 0, {_ONLY_EXECUTOR}, {_NO_OWNER}, {_NO_IMAGE}, s.channel FROM s)"
    f" UNION ALL (SELECT 2, row_number() OVER (ORDER BY b.created_at, b.id), {_B_COLUMNS}, t.org_id, t.wg_id,"
    f" {_NO_IMAGE}, NULL FROM ({_ON_DEVICE}) b LEFT JOIN hub.task t ON t.id = b.task_id)"
    f" UNION ALL (SELECT 3, row_number() OVER (ORDER BY b.created_at, b.id), {_B_COLUMNS}, t.org_id, t.wg_id,"
    f" {_NO_IMAGE}, NULL FROM ({_ON_EXECUTOR}) b LEFT JOIN hub.task t ON t.id = b.task_id"
    " WHERE EXISTS (SELECT 1 FROM s WHERE s.executor_id = %(device)s))"
    f" UNION ALL (SELECT 4 + v.part, v.n, {_NO_BUILD}, {_NO_OWNER}, {IMAGE_COLUMNS}, NULL FROM ({_VIEW_IMAGES}) v)"
    " ORDER BY part, n"
)
"""`device_view` in one statement, so a device's read waits once and one snapshot names every value (ADR-1191, V1 of
the hub call inventory: the device state reads it ahead with the other areas' reads, `agent_hub.images.device_state`).
Each row is one part: 0, one row while the device may still be given builds (`_eligible`: `DEVICE_FEATURE` announced,
the runner at the minimum version); 1, each executor of `_SERVING_NOW` with its channel; 2, the builds placed on the
device (`_ON_DEVICE`) and 3, while the device is one of those executors, the builds whose image it keeps
(`_ON_EXECUTOR`), each with the organization and workgroup of its task while the hub holds the task (`_TASKS`); 4 to 6,
the parts of `_VIEW_IMAGES`. Every part keeps the bound of its own statement."""
_VIEW_BUILD = slice(2, 2 + len(_BUILD_TYPES))
_VIEW_OWNER = slice(_VIEW_BUILD.stop, _VIEW_BUILD.stop + 2)
_VIEW_IMAGE = slice(_VIEW_OWNER.stop, _VIEW_OWNER.stop + len(_IMAGE_TYPES))
_VIEW_EXECUTOR = _VIEW_BUILD.start + [name.strip() for name in COLUMNS.split(",")].index("executor_id")
"""Where a row of `_VIEW` names an executor of part 1 (`_ONLY_EXECUTOR`)."""
_NEWEST_IMAGES = (
    f"SELECT {IMAGE_COLUMNS}, CASE WHEN i.retired_at IS NOT NULL THEN 'retired' WHEN NOT EXISTS (SELECT 1 FROM"
    " hub.vm_image n WHERE n.kind = i.kind AND n.retired_at IS NULL AND n.ordinal > i.ordinal) THEN 'current'"
    " ELSE 'previous' END FROM hub.vm_image i ORDER BY i.published_at DESC, i.sha256 DESC LIMIT %s"
)
"""The operator's newest images with their state in one statement (`vm_image_newest`, and `vm_image_current` for the
state): one snapshot names every state, and a kind has at most `KEPT` images that are not retired (**Ranking**)."""
_TO_RETIRE = (
    "SELECT sha256 FROM hub.vm_image WHERE kind = %s AND retired_at IS NULL ORDER BY ordinal DESC OFFSET %s LIMIT %s"
)
_RETIRE = (
    "UPDATE hub.vm_image SET retired_at = greatest(%s, published_at) WHERE sha256 = ANY(%s::text[])"
    " AND retired_at IS NULL"
)
"""Retire images, never dated before their publication (the check of the migration)."""
_REPORT_PAGE = (
    "SELECT device_id, least(measured_at, received_at), images FROM hub.launcher_report WHERE device_id > %s"
    " ORDER BY device_id LIMIT %s"
)
"""The page of the launchers' reports one pass looks at (`_deletes`): the `REPORTS_PER_PASS` devices after the cursor,
by the primary key of `hub.launcher_report` (one row per device), each with the time of its evidence and the images it
names (at most 16, ML-03). The evidence is never later than the hub received the report: the earlier of the
launcher's measurement (`measured_at`, its own clock, stored as sent) and the hub's receipt (`received_at`), so a
launcher clock ahead of the hub's never makes an unchanged report count as newer than a delete that ended."""
_HOLDERS = (
    "SELECT c.device_id, c.sha256, c.seen_at"
    " FROM unnest(%s::uuid[], %s::timestamptz[], %s::text[]) c(device_id, seen_at, sha256)"
    " JOIN hub.vm_image v ON v.sha256 = c.sha256 AND v.retired_at IS NOT NULL"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = c.device_id AND o.state = 'queued'"
    " AND coalesce(o.spec ->> 'image_sha256', o.spec -> 'image' ->> 'sha256') = c.sha256)"
    " AND NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = c.device_id AND o.kind = 'delete'"
    " AND o.spec ->> 'image_sha256' = c.sha256 AND o.ended_at >= c.seen_at)"
    " AND NOT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = c.device_id AND o.kind = 'start'"
    " AND o.spec -> 'image' ->> 'sha256' = c.sha256 AND o.ended_at >= c.seen_at)"
    " AND NOT EXISTS (SELECT 1 FROM hub.vm_image_build b WHERE b.device_id = c.device_id"
    f" AND b.state IN ({LIVE_SQL}) AND b.sha256 = c.sha256)"
    " ORDER BY c.device_id, (SELECT max(o.ended_at) FROM hub.launcher_order o WHERE o.device_id = c.device_id"
    " AND o.kind = 'delete' AND o.spec ->> 'image_sha256' = c.sha256) NULLS FIRST, c.sha256 LIMIT %s"
)
"""Of the images the page of reports names (`_REPORT_PAGE`, device, evidence, SHA-256 each; with that evidence for
`_NEEDED`), those the registry holds
as retired (one probe of its key each) that nothing on the device still needs and that were not deleted since the
report's evidence: no queued order of the device names the image - a delete, or a start that fetches or runs it, also
one the launcher began and has not reported (`launcher_order_queued`, at most `QUEUE_MAX` per device) -, no delete and
no start of it ended at or after the evidence (`launcher_order_image_delete`, `launcher_order_image_start`, one range
probe each: a start the hub expired may have run on), and no live build on the device has its digest (a build of the
same bytes whose `stored` report has not resolved the duplicate yet; `vm_image_build_device`). So an unchanged report
gives one delete and no more, whether it succeeded, failed or expired, and only a report evidenced after it ended -
fresh evidence that the device still holds the image - gives another. Within a device the images never tried
come first, then those whose last delete ended longest ago (one probe of
`launcher_order_image_delete` each), so the deletes of a device that keep failing never hold back its others."""
_NEEDED = (
    "SELECT EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = %(device)s AND o.state = 'queued'"
    " AND o.kind = 'start' AND o.spec -> 'image' ->> 'sha256' = %(sha256)s)"
    " OR EXISTS (SELECT 1 FROM hub.launcher_order o WHERE o.device_id = %(device)s AND o.kind = 'start'"
    " AND o.spec -> 'image' ->> 'sha256' = %(sha256)s AND o.ended_at >= %(seen)s)"
    " OR EXISTS (SELECT 1 FROM hub.vm_image_build b WHERE b.device_id = %(device)s"
    f" AND b.state IN ({LIVE_SQL}) AND b.sha256 = %(sha256)s)"
)
"""Whether the device still needs the image, by every rule of `_HOLDERS` that a producer can change: a queued start of
the device names it, a start of it ended at or after the report's evidence (`seen`, the evidence `_HOLDERS` judged), or
a live build on the device has its digest - read under the device's queue lock right before its delete is queued
(`_deletes`): a start a producer queued, or queued and ended, after `_HOLDERS` read is seen, and a start queued after
the delete comes after it in the device's queue and fetches its image again (the same indexes as `_HOLDERS`)."""
_DELETE_QUEUED = (
    "SELECT 1 FROM hub.launcher_order WHERE device_id = %s AND state = 'queued' AND kind = 'delete'"
    " AND spec ->> 'image_sha256' = %s"
)
"""A delete of the image queued for the device (`launcher_order_queued`, at most `QUEUE_MAX` per device), read under
the device's queue lock before a `built` report establishes the image's digest on it (`_establishes`)."""
REPORTS_PER_PASS = 32
"""Launcher reports one pass looks at (`_REPORT_PAGE`), so the pass's look for retired images is bounded by the page,
never by the number of devices: at most `REPORTS_PER_PASS` reports of at most 16 images each."""
DELETES_PER_PASS = 8
"""Launcher deletes one pass tries at most, so a pass stays short; the rest follow in the next passes."""
ZERO_DEVICE = "00000000-0000-0000-0000-000000000000"
"""The cursor before every device (`_ROTATION`)."""
_ROTATION: dict[str, str] = {"after": ZERO_DEVICE}
"""The device the last pass's look for retired images ended at (`_deletes`): the next pass begins after it, so a device
whose queue is busy, full or no platform device's never holds back the others, and a page without a retired image
moves the cursor all the same. Kept in the process; a new process begins at the start, which only changes the order."""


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
    ordinal: int
    disk_mib: int | None
    """The disk the placement admitted on the build's device, in MiB (None while it waits): its reservation there
    (`agent_hub.scheduler.diskroom.IMAGE_RESERVED_SQL`)."""
    started_at: datetime | None
    """When the device reported the build VM started (None before, and again once the build waits): until then its disk
    reservation counts whole, from then until the device's measurement holds it (`IMAGE_RESERVED_SQL`)."""
    memory_mib: int | None
    """The RAM the placement admitted on the build's device, in MiB (None while it waits): counted by every admission of
    RAM until the device reported the build VM started and then a heartbeat after that (`IMAGE_RESERVED_SQL`,
    `agent_hub.capacity.room.has_room`)."""
    refused: tuple[UUID, ...]
    """Every device that answered `refused` to a placement of the build, in the order of the refusals (`_again`;
    at most one per placement, kept over every later try and placement): its placements leave out each of them whose
    refusal lies within the hold of a refusal (`_refusing`)."""
    refused_at: tuple[datetime, ...]
    """The time of each refusal of `refused`, at the same position, which no later try or placement moves."""


@dataclass(frozen=True)
class Image:
    """One row of `hub.vm_image`."""

    sha256: str
    kind: str
    size_bytes: int
    build_id: UUID
    source_commit: str
    executor_id: UUID
    ordinal: int
    published_at: datetime
    retired_at: datetime | None


def _build(row: Iterable[Any]) -> Build:
    """A build of its row, `refused` and `refused_at` (the last two columns) as tuples."""
    fields = list(row)
    fields[-2:] = [tuple(fields[-2]), tuple(fields[-1])]
    return Build(*fields)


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


def _channels(connection: Connection, executors: Iterable[UUID]) -> dict[UUID, str]:
    """The newest archive channel each of `executors` reported, in one statement (`_CHANNELS`); an executor that
    reported none is left out."""
    wanted = sorted(set(executors))
    if not wanted:
        return {}
    rows = connection.execute(_CHANNELS, (wanted,)).fetchall()
    return {cast(UUID, row[0]): str(row[1]) for row in rows if row[1] is not None}


def bounded(url: str | None) -> str | None:
    """`url` when it has the one form of an address of the contracts (`URL_RE`: https, the characters of
    `ADDRESS_CHARS`, at most `ADDRESS_MAX` characters), else None: an address or channel beyond it counts as none."""
    return url if url is not None and URL_RE.fullmatch(url) is not None else None


CHANNEL_REFUSED = ("?", "#")
"""The characters that end the path of a URL (its query, its fragment): a channel that holds one gives no address and
is no usable channel (`usable_channel`), since a path appended after it would land in the query or the fragment."""


ANY_SHA256 = "0" * 64
"""A SHA-256 as an image's address names it: every one has 64 hex characters (`agent_hub.launcher.models.Sha256`), so
whether an address is within the contracts' form (`bounded`) never depends on which image it names."""


def _image_address(channel: str, sha256: str) -> str:
    """The one construction of an image's address from a channel (`ADDRESS`, the channel without its trailing `/`)."""
    return ADDRESS.format(channel=channel.rstrip("/"), sha256=sha256)


def _authority(url: str) -> bool:
    """Whether `url` names a host to fetch from, as the runner checks an executor's `ARCHIVE_URL`
    (`agent_runner.config._url`): a host name that is not empty, a port that is a number from 1 to 65535 when one is
    given, and no user information (neither a name nor a password, also an empty one). `urlsplit` raises `ValueError`
    for an unclosed or invalid `[...]` host, and reading its `port` raises it for a port that is not a number or out
    of range (both inside the `try`): such a URL names no host. Nothing is resolved or fetched."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return False
    return bool(host) and port != 0 and parts.username is None and parts.password is None


def usable_channel(channel: str | None) -> str | None:
    """`channel` when an image's address can be built from it and fetched, else None. The one definition, checked in
    this order:

    1. the one form of the contracts (`bounded`): `https://`, only the characters of `ADDRESS_CHARS` (so no space or
       control character), at most `ADDRESS_MAX` characters;
    2. nothing after its path: no `?` or `#` (`CHANNEL_REFUSED`), also an empty query or fragment, since the path of
       `ADDRESS` is appended to it as text and would land in them;
    3. a host to fetch from (`_authority`): a host name that is not empty (not `https:///base`, not only slashes), a
       valid port other than 0 when one is given, no user information;
    4. room for the complete address of an image (`_image_address` of `ANY_SHA256` within `bounded`).

    Appending the path keeps the scheme, the host and the port of the channel, and a trailing `/` is the only part
    dropped, so the address of a usable channel passes the same checks. The one decision of `_carries` (the placement,
    the job's loss check and the executor's reports), of `address` and of the channel a build names
    (`Serving.channel`)."""
    found = bounded(channel)
    if found is None or any(mark in found for mark in CHANNEL_REFUSED) or not _authority(found):
        return None
    return found if bounded(_image_address(found, ANY_SHA256)) is not None else None


def address(channel: str | None, sha256: str) -> str | None:
    """The address of an image at its executor's archive channel (`_image_address`); None without a usable channel
    (`usable_channel`): then no start order names the image and the routes answer null."""
    usable = usable_channel(channel)
    return None if usable is None else bounded(_image_address(usable, sha256))


_UNUSABLE: dict[UUID, str] = {}
"""The executors whose newest channel is no usable channel, with that channel, as this process last reported them
(`_unusable`); at most `EXECUTORS_MAX` entries once the job's verification ran (`verify_executors` forgets the
others)."""


def _unusable(executor: UUID, channel: str | None, *, usable: bool) -> None:
    """Report once per change, as a warning `images.address unusable`, that the newest channel of a verified, online
    executor is no usable channel (`usable_channel`), which also ends its serving (`_carries`); its images are then
    named in no start order and every read answers their address null. The one memory of that report, for every
    caller (`_carries`: the placement, the job's loss check and the reports; `Serving.address`: the reads): an unusable
    channel other than the remembered one is reported and remembered, the same one again is not; a usable channel and
    the end of the executor's verification (`verify_executors`, with `None`) end the memory, so the next unusable
    channel is reported anew (as the runner logs a value of the hub it cannot use once per change). `None` from
    `_carries` is an executor that never reported a channel, which has no memory: the channels are append-only, so a
    reported channel never turns into none."""
    remembered = None if usable else channel
    if remembered is None:
        _UNUSABLE.pop(executor, None)
    elif _UNUSABLE.get(executor) != remembered:
        _UNUSABLE[executor] = remembered
        LOG.warning(
            "images.address unusable executor=%s channel_length=%d bound=%d", executor, len(remembered), ADDRESS_MAX
        )


def _carries(executor: UUID, channel: str | None) -> bool:
    """Whether `executor`'s newest reported `channel` can carry the transfer of an image (`usable_channel`): the one
    decision of `serving` and `serves`, so the placement, the loss check of the job and the executor's reports agree.
    An executor without a usable channel serves no images; every channel it observes goes to `_unusable`, so a reported
    channel that is not usable is reported once per change, also while no published image names it, and an executor
    that reported no channel is not reported."""
    carries = usable_channel(channel) is not None
    _unusable(executor, channel, usable=carries)
    return carries


@dataclass(frozen=True)
class Serving:
    """The executors that serve images now (`serving`), by ID, with the channels the same read obtained."""

    executors: tuple[UUID, ...]
    channels: dict[UUID, str]

    def address(self, image: Image) -> str | None:
        """The image's address while its executor serves images, else None (module docstring, **Reads**). A channel
        that gives no address within the bound is reported (`_unusable`), never dropped in silence."""
        channel = self.channels.get(image.executor_id)
        found = address(channel, image.sha256)
        if channel is not None:  # an executor this read did not observe keeps its memory (`serving` judged the others)
            _unusable(image.executor_id, channel, usable=found is not None)
        return found

    def channel(self, executor: UUID) -> str | None:
        """The executor's channel while it serves images and the channel is usable (`usable_channel`), else None."""
        return usable_channel(self.channels.get(executor))


def verify_executors(connection: Connection, *, root_key: bytes, now: datetime) -> list[UUID]:
    """The job's verification of the executors that keep images (module docstring, **Executors**), in the caller's
    transaction: the devices that announced `EXECUTOR_FEATURE` and whose newest central certificate is valid by the
    verified platform log (`_CANDIDATES` and `agent_hub.platformjoin.store.certified_seqs`, the rule of
    `agent_hub.central.store.executors`: the certificate is no older than the device's certification), recorded with
    `now` at most `EXECUTORS_MAX` of them (the first by ID; a cut is logged), every other row dropped, and the reported
    unusable channel of every other executor forgotten (`_unusable`); the executors recorded. Only the job calls it: a
    request reads the record (`serving`, `serves`) and verifies nothing itself."""
    rows = [
        (cast(UUID, row[0]), int(row[1]), int(row[2]))
        for row in connection.execute(_CANDIDATES, (EXECUTOR_FEATURE,)).fetchall()
    ]
    since = certified_seqs(connection, [(device, certified) for device, _seq, certified in rows], root_key)
    found = [device for device, seq, _certified in rows if device in since and since[device] <= seq]
    if len(found) > EXECUTORS_MAX:
        LOG.warning("images.executors cut found=%d bound=%d", len(found), EXECUTORS_MAX)
    kept = found[:EXECUTORS_MAX]
    if kept:
        connection.execute(_VERIFIED, (now, kept))
    connection.execute(_UNVERIFIED, (kept,))
    for gone in set(_UNUSABLE).difference(kept):
        _unusable(gone, None, usable=True)
    return kept


def _fresh(now: datetime) -> datetime:
    """The oldest verification that still counts at `now` (`FRESH_S`)."""
    return now - timedelta(seconds=FRESH_S)


def _serving_of(found: Iterable[UUID], channels: dict[UUID, str]) -> Serving:
    """The executors of `found` (verified, online) whose channel of `channels` is usable (`_carries`), by ID; the one
    construction of `serving` and of `device_view`."""
    ordered = sorted(set(found))
    return Serving(tuple(executor for executor in ordered if _carries(executor, channels.get(executor))), channels)


def serving(connection: Connection, now: datetime, online_seconds: int) -> Serving:
    """The executors that keep images now: verified by the job within `FRESH_S` (`_SERVING`, at most `EXECUTORS_MAX`:
    a valid central certificate, the feature `EXECUTOR_FEATURE` announced), online now
    (`agent_hub.central.store.online`, the minimum runner version included) and a usable archive channel reported
    (`_carries`) - their channels read once for all of them (`_channels`) and kept for the read's addresses. Each
    statement is bounded by `EXECUTORS_MAX`, whatever the history of the certificates or of the platform log."""
    rows = connection.execute(_SERVING, (_fresh(now), EXECUTORS_MAX)).fetchall()
    found = central.online(connection, [cast(UUID, row[0]) for row in rows], now=now, online_seconds=online_seconds)
    return _serving_of(found, _channels(connection, found))


def serves(connection: Connection, executor: UUID, now: datetime, online_seconds: int) -> bool:
    """Whether `executor` is one of `serving` now, by its own probes: the job verified it within `FRESH_S`
    (`_SERVES`), it is online now (the minimum runner version included) and its channel is usable (`_carries`)."""
    return (
        connection.execute(_SERVES, (executor, _fresh(now))).fetchone() is not None
        and bool(central.online(connection, [executor], now=now, online_seconds=online_seconds))
        and _carries(executor, _channels(connection, [executor]).get(executor))
    )


def _kind_lock(connection: Connection, key: int, kind: str) -> bool:
    """The kind's transaction lock `key` (`ORDER_LOCK`, `PUBLISH_LOCK`) when it is free; False while it is held."""
    return bool(cast(tuple[Any, ...], connection.execute(TRY_BUILD_LOCK, (key, kind)).fetchone())[0])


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
    `conflict` while another order of the kind runs (`ORDER_LOCK`, never waited for); `503 unavailable` with
    `Retry-After` (`agent_hub.errors.busy`) while a report or a pass of the job holds a waiting build of the kind the
    order would supersede: nothing is written then (the order is refused whole, never in part, and waits for no row),
    and the operator orders again."""
    cores = vm_size.DEFAULT_CPUS if cpus is None else cpus
    limit = TIMEOUT_DEFAULT if timeout_seconds is None else timeout_seconds
    size = DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    if kind not in KINDS or cores not in vm_size.ALL_SIZES:
        raise HubError("request_invalid")
    if not TIMEOUT_RANGE[0] <= limit <= TIMEOUT_RANGE[1] or not MAX_BYTES_RANGE[0] <= size <= MAX_BYTES_RANGE[1]:
        raise HubError("request_invalid")
    if connection.execute(_TASK, (task_id,)).fetchone() is None:
        raise HubError("not_found")
    if not _kind_lock(connection, ORDER_LOCK, kind):
        raise HubError("conflict")
    # under the kind's lock no other order inserts or supersedes a build of the kind, and a report only ends builds:
    # the read and the insert below see one state
    found = connection.execute(_SAME, (kind, source_commit)).fetchone()
    if found is not None:
        unchanged()
        return {"result": "exists", "build": build_json(_build(found))}
    # the waiting builds it supersedes, claimed before anything is written and never waited for: a row a report or a
    # pass holds (their claims, `_MINE_LOCKED`, `_CLAIM`) is skipped by the claim but seen by the plain read
    free = {cast(UUID, row[0]) for row in connection.execute(_FREE_WAITING, (kind, SUPERSEDE_LIMIT)).fetchall()}
    seen = [cast(UUID, row[0]) for row in connection.execute(_KIND_WAITING, (kind, SUPERSEDE_LIMIT)).fetchall()]
    if any(build not in free for build in seen):
        raise busy()  # refused whole: nothing is written, the caller's transaction ends and frees the claimed rows
    build_id = UUID(uuid7())
    values = {"id": build_id, "kind": kind, "commit": source_commit, "task": task_id, "cpus": cores, "limit": limit}
    connection.execute(_INSERT, {**values, "size": size, "now": now})
    if free:
        connection.execute(_SUPERSEDE, (now, sorted(free)))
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
        "disk": build.disk_mib,
        "started": build.started_at,
        "memory": build.memory_mib,
        "refused": list(build.refused),
        "refused_at": list(build.refused_at),
    }
    values.update(changed)
    connection.execute(_UPDATE, values)
    return _build(cast(tuple[Any, ...], connection.execute(_ONE, (build.id,)).fetchone()))


def _again(connection: Connection, build: Build, reason: str, now: datetime) -> Build:
    """A build whose placement ran nothing to its end waits again (module docstring, **States**), or, after its
    `MAX_PLACEMENTS`th placement, ends `failed` with the same reason. A `refused` one keeps the refusing device in its
    row and appends it with the time of the refusal to every earlier refusal of the build (`refused`, `refused_at`),
    so its placements leave out each device that refused it within the hold of a refusal (`_refusing`)."""
    if build.placements >= MAX_PLACEMENTS:
        return _write(connection, build, state=FAILED, reason=reason, ended_at=now)
    refusal = reason == REFUSED  # a placed build (`_on_device`): its row names its device (the migration's check)
    return _write(
        connection,
        build,
        state=WAITING,
        reason=reason,
        device=build.device_id if refusal else None,
        executor=None,
        sha256=None,
        size=None,
        placed_at=None,
        disk=None,
        started=None,
        memory=None,
        refused=[*build.refused, build.device_id] if refusal else list(build.refused),
        refused_at=[*build.refused_at, now] if refusal else list(build.refused_at),
    )


def _publish(connection: Connection, build: Build, now: datetime) -> Build:
    """The executor keeps exactly the reported image: under the kind's lock (`PUBLISH_LOCK`, the caller took it) its
    row of `hub.vm_image`, ranked by its build's order, and the build `published`; then every image of the kind beyond
    the `KEPT` newest is retired (module docstring, **Ranking**). An image another build published already ends the
    build `failed` with `DUPLICATE_IMAGE`."""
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
        build.ordinal,
        now,
    )
    if connection.execute(_PUBLISH, values).fetchone() is None:
        return _write(connection, build, state=FAILED, reason=DUPLICATE_IMAGE, ended_at=now)
    published = _write(connection, build, state=PUBLISHED, reason=None, ended_at=now)
    _retire(connection, build.kind, now)
    return published


@dataclass(frozen=True)
class Report:
    """One report of a build's device or executor (the body of `POST /v1/device/image-builds/{id}/report`): its event,
    the attempt it reports on (`placements`) and the fields of the event."""

    event: str
    placements: int
    reason: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None


def report(
    connection: Connection,
    device: UUID,
    build_id: UUID,
    found: Report,
    *,
    now: datetime,
    online_seconds: int,
    clock: Callable[[], datetime],
) -> dict[str, Any]:
    """`POST /v1/device/image-builds/{id}/report` (module docstring, **Reports**): `{state}`; `not_found` for a build
    that is neither placed on `device` nor kept by it (the row is read only for its device or executor, so no other
    caller learns of it or holds it); `503 unavailable` with `Retry-After` (`agent_hub.errors.busy`) while another
    transaction holds the build's row or, for a `stored` report, the kind's publications or those of the image's
    digest, for a `built` report the device's launcher queue or a queued delete of the digest (`_establishes`; nothing
    changed, never waited for). A live build whose task is gone ends `failed` with `no_task` on any
    report of its participants, so nothing of it is published. `clock` dates a publication after the kind's lock is
    taken; `now` every other change."""
    row = connection.execute(_MINE_LOCKED, (build_id, device, device)).fetchone()
    if row is None:
        if connection.execute(_MINE, (build_id, device, device)).fetchone() is not None:
            raise busy()  # another transaction holds the row: answered at once, the caller sends it again
        raise HubError("not_found")
    build = _build(row)
    own = build.state in LIVE and build.device_id == device
    keeps = build.state in LIVE and build.executor_id == device
    if not own and not keeps:
        unchanged()  # a late or repeated report of a build that moved on: its state, nothing changes
        return {"state": build.state}
    if not _tasks(connection, [build]):
        return {"state": _write(connection, build, state=FAILED, reason=NO_TASK, ended_at=now).state}
    changed = None
    if found.placements == build.placements:  # a report of another attempt changes nothing (**Attempts**)
        if own and found.event in DEVICE_EVENTS:
            changed = _on_device(connection, build, found, now)
        elif keeps and found.event in EXECUTOR_EVENTS and serves(connection, device, now, online_seconds):
            changed = _on_executor(connection, build, found, now, clock)
    if changed is None:
        unchanged()
        return {"state": build.state}
    return {"state": changed.state}


def _on_device(connection: Connection, build: Build, found: Report, now: datetime) -> Build | None:
    """The build's next row for a report of its device (`started`, `built`, `failed`), or None; the first of `started`
    and `built` dates the start of the build VM (`started_at`, the end of its whole disk reservation). A `built` report
    establishes the image's digest on the device only when `_establishes` lets it, else it is answered `503 unavailable`
    with `Retry-After` (`agent_hub.errors.busy`), nothing changed, and the device sends it again."""
    started = build.started_at or now
    if found.event == "started" and build.state == PLACED:
        return _write(connection, build, state=STARTED, reason=None, started=started)
    if found.event == "built" and build.state in (PLACED, STARTED):
        assert found.sha256 is not None
        assert found.size_bytes is not None
        assert build.device_id is not None
        if found.size_bytes > build.max_bytes:
            return _write(connection, build, state=FAILED, reason="oversized", ended_at=now)
        sha256, size = found.sha256, found.size_bytes
        if not _establishes(connection, build.device_id, sha256):
            raise busy()
        return _write(connection, build, state=BUILT, reason=None, sha256=sha256, size=size, started=started)
    if found.event == "failed":
        if found.reason == REFUSED and build.state == PLACED:
            return _again(connection, build, REFUSED, now)
        return _write(connection, build, state=FAILED, reason=found.reason, ended_at=now)
    return None


def _establishes(connection: Connection, device: UUID, sha256: str) -> bool:
    """Whether a `built` report may establish the digest `sha256` on the build's device now: under the device's queue
    lock (`orders.lock_queue`, the lock `_deletes` decides and queues a delete under; taken only when free, never waited
    for) and while no delete of that image is queued for the device (`_DELETE_QUEUED`). So the transition that makes a
    live build need the digest (`_NEEDED`) and the job's decision to delete it are serialized: a report that comes
    while the job looks under the lock finds the lock held, and one that comes after the delete was queued waits until
    that delete ended; a live build that needs the digest and a queued delete of it never exist together."""
    queued = (device, sha256)
    return orders.lock_queue(connection, device) and connection.execute(_DELETE_QUEUED, queued).fetchone() is None


def _on_executor(
    connection: Connection, build: Build, found: Report, now: datetime, clock: Callable[[], datetime]
) -> Build | None:
    """The build's next row for a report of its executor that serves images (`stored`, `refused`), or None; a
    publication only under the kind's lock (`PUBLISH_LOCK`) and the digest's (`DIGEST_LOCK`), dated after they were
    taken (`busy` while either is held: the insert of the image never waits for another kind's insert of the same
    digest, module docstring, **Duplicate digests**)."""
    if build.state != BUILT:
        return None
    if found.event == "refused":
        return _write(connection, build, state=FAILED, reason=found.reason, ended_at=now)
    if (found.sha256, found.size_bytes) != (build.sha256, build.size_bytes):
        return _write(connection, build, state=FAILED, reason="image_mismatch", ended_at=now)
    assert build.sha256 is not None
    if not _kind_lock(connection, PUBLISH_LOCK, build.kind) or not _kind_lock(connection, DIGEST_LOCK, build.sha256):
        raise busy()
    return _publish(connection, build, clock())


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
    """The build had its time limit, the grace and - once built - the time of its upload, and is still live (a live
    build always has its `placed_at`, the check of the migration)."""
    assert build.placed_at is not None
    limit = build.timeout_seconds + GRACE_S + (UPLOAD_S if build.state == BUILT else 0)
    return now - build.placed_at > timedelta(seconds=limit)


def _claim(connection: Connection, build: Build) -> bool:
    """The pass's claim of a build it changes (`_CLAIM`, module docstring, **The job**): True while the build is free
    and still the row the pass read; it never waits."""
    return connection.execute(_CLAIM, (build.id, build.state, build.placements)).fetchone() is not None


def _tasks(connection: Connection, builds: list[Build]) -> dict[UUID, tuple[UUID, UUID]]:
    """The organization and workgroup of the builds' tasks the hub holds, by task."""
    if not builds:
        return {}
    rows = connection.execute(_TASKS, (sorted({str(build.task_id) for build in builds}),)).fetchall()
    return {cast(UUID, row[0]): (cast(UUID, row[1]), cast(UUID, row[2])) for row in rows}


def _eligible(connection: Connection, devices: Iterable[UUID | None]) -> set[UUID]:
    """Those of `devices` that may still be given a build: they announce `DEVICE_FEATURE` and their runner meets the
    minimum runner version (`agent_hub.central.store.taking`, one statement over the asked devices), as the placement
    asked of them; whether they are online is the caller's (`run_pass` reads it, a device's own read is its contact)."""
    return set(central.taking(connection, {device for device in devices if device is not None}, DEVICE_FEATURE))


def _judged(
    build: Build,
    *,
    tasks: dict[UUID, tuple[UUID, UUID]],
    present: set[UUID],
    eligible: set[UUID],
    executors: set[UUID],
    overdue: bool,
) -> str | None:
    """Why the job ends or sends back a live build (`run_pass`), None for none: its task is gone (`NO_TASK`); its device
    is offline or it is `overdue` (`LOST`); it has not started and its device no longer takes builds - its runner below
    the minimum version or `DEVICE_FEATURE` no longer announced - so it is placed anew (`LOST`; a started build runs
    on, nothing is stopped); its executor no longer serves (`EXECUTOR_LOST`)."""
    if build.task_id not in tasks:
        return NO_TASK
    if build.device_id not in present or overdue or (build.state == PLACED and build.device_id not in eligible):
        return LOST
    return EXECUTOR_LOST if build.executor_id not in executors else None


def _check_live(connection: Connection, builds: list[Build], now: datetime) -> set[UUID]:
    """Claim the live builds a pass judged and mark them checked in one statement (`_CHECK_LIVE`); the IDs of those
    claimed: the others are held by a report or are no longer the row the pass read."""
    if not builds:
        return set()
    ids, found = [build.id for build in builds], [build.state for build in builds]
    values = (ids, found, [build.placements for build in builds], now)
    return {cast(UUID, row[0]) for row in connection.execute(_CHECK_LIVE, values).fetchall()}


def run_pass(connection: Connection, *, root_key: bytes, now: datetime, online_seconds: int) -> Pass | None:
    """The first transaction of a pass of the job (module docstring, **The job**, point 1) in the caller's
    transaction; None while another pass runs. It first verifies the executors that keep images (`verify_executors`),
    then judges the live builds by them. The launcher's deletes are `delete_pass` and the placement is `place_pass`,
    each in transactions of its own after this one."""
    if not lock(connection):
        return None
    done = Pass()
    verify_executors(connection, root_key=root_key, now=now)
    live = [_build(row) for row in connection.execute(_LIVE, (LIVE_LIMIT,)).fetchall()]
    executors = set(serving(connection, now, online_seconds).executors) if live else set()
    tasks = _tasks(connection, live)
    present = presence.online_devices(
        connection, [build.device_id for build in live if build.device_id], now, online_seconds
    )
    unstarted = [build.device_id for build in live if build.state == PLACED]
    eligible = _eligible(connection, unstarted) if unstarted else set()
    judged = [
        (
            build,
            _judged(
                build,
                tasks=tasks,
                present=present,
                eligible=eligible,
                executors=executors,
                overdue=_overdue(build, now),
            ),
        )
        for build in live
    ]
    done.retired = sum(_retire(connection, kind, now) for kind in KINDS if _kind_lock(connection, PUBLISH_LOCK, kind))
    claimed = _check_live(connection, live, now)  # the claims and writes last (module docstring, **The job**)
    for build, reason in judged:
        if reason is None or build.id not in claimed:
            continue  # nothing to change, or a report holds the build or changed it: the next pass judges it again
        if reason == NO_TASK:
            _write(connection, build, state=FAILED, reason=NO_TASK, ended_at=now)
        else:
            _again(connection, build, reason, now)
        done.lost += 1
    return done


def delete_pass(connection: Connection, *, now: datetime) -> int | None:
    """The second transaction of a pass of the job while the switch `vm_launcher` is on (module docstring, **The job**,
    point 2): the launcher's deletes of retired images (`_deletes`); the number queued, None while another pass runs. A
    transaction of its own, so neither the live builds' claims nor the kinds' locks of `run_pass` are held through the
    orders it queues, nor the audit lock those orders take through the work of `run_pass`."""
    return _deletes(connection, now) if lock(connection) else None


@dataclass
class _Load:
    """What the live builds hold, read under the pass lock `LOCK` before the placement's lock (`place_pass`: only a
    placement pass makes a build live, so nothing raises it before the pass's commit): the cores of each live build by
    device, and the live builds each serving executor keeps."""

    devices: dict[str, list[int]]
    executors: dict[UUID, int]

    @classmethod
    def read(cls, connection: Connection, executors: list[UUID]) -> _Load:
        devices: dict[str, list[int]] = {}
        for device, cpus, count in connection.execute(_DEVICE_LOAD).fetchall():
            devices.setdefault(str(device), []).extend([int(cpus)] * int(count))
        kept = {cast(UUID, row[0]): int(row[1]) for row in connection.execute(_EXECUTOR_LOAD, (executors,)).fetchall()}
        return cls(devices, {executor: kept.get(executor, 0) for executor in executors})

    def executor(self) -> UUID | None:
        """The serving executor with the fewest live builds (then by ID); None while none serves or `LISTED_BUILDS`
        builds live in the whole hub, on whatever device and executor (module docstring, **The job**)."""
        if sum(len(builds) for builds in self.devices.values()) >= LISTED_BUILDS:
            return None
        found = [(count, str(executor), executor) for executor, count in self.executors.items()]
        return min(found)[2] if found else None


def _waits(connection: Connection, build: Build, unmeasured: set[str]) -> None:
    """Say why a waiting build the placement found no device for waits (`UNMEASURED_DISK`): while devices that would
    judge it report no measured disk figures (`unmeasured`, from `ranked_device`), the build carries the reason and the
    job logs one line of it, at most `PLACE_LIMIT` a pass; once none is left, the reason goes. A build a device
    refused keeps `REFUSED` (the log line still says it); every device that refused it stays out of its placements
    within the hold all the same (`_refusing`, by `refused` and `refused_at`, whatever the reason)."""
    if unmeasured:
        LOG.warning("images.placement unmeasured build=%s devices=%d", build.id, len(unmeasured))
        if build.reason not in (REFUSED, UNMEASURED_DISK):
            _write(connection, build, reason=UNMEASURED_DISK)
    elif build.reason == UNMEASURED_DISK:
        _write(connection, build, reason=None)


def _refusing(build: Build, now: datetime) -> frozenset[str]:
    """The devices a waiting build's placement leaves out: every device that refused its VM (`refused`, appended by
    `_again`) whose refusal (`refused_at`) lies within the hold of a refusal - the central builds' hold
    (`agent_hub.centralbuilds.store.refusal_hold`, ADR-1774 section 1 point 4), which leaves out every device that
    refused within it (`agent_hub.centralbuilds.store.refusing`) -, whatever the build did since. So the build goes at
    once to an eligible device that did not refuse it, and to a refusing one again once its hold ended, also when that
    is its only eligible device; no try or placement moves the time of a refusal (`_CHECKED` writes `checked_at`)."""
    since = now - timedelta(seconds=refusal_hold())
    return frozenset(str(device) for device, at in zip(build.refused, build.refused_at, strict=True) if at > since)


def _booking(
    connection: Connection, cpus: int, now: datetime, memories: dict[str, int]
) -> Callable[[list[Any], Mapping[str, str | None]], list[Any]]:
    """The images' part of the admission of `ranked_device` (its `admits`): of the candidates with room by their class,
    disk and live builds, those that hold the build's VM of `cpus` cores beside every start the hub promised there that
    their report does not show yet, as a placed test run's or a placed work VM's target is judged
    (`agent_hub.capacity.starts._admit_run`, `agent_hub.workplace.store`): no other open grant on the device unless it
    may hold several (`starts._offering`, "Several grants per device": its measured disk and its free RAM, judged with
    every grant counted), and its reported RAM covers the VM's RAM in its class beside
    everything booked on it (`room.has_room` with `room.booked_many`, read for all of them at once: the moves, the open
    grants of work starts, placed runs and placed work VMs, the unstarted children, and the live image builds its report
    does not show yet, `diskroom.Reserved.image_memory_mib`). Each device admitted records
    that RAM in `memories`, which the placement writes as the build's (`memory_mib`)."""

    def admits(found: list[Any], classes: Mapping[str, str | None]) -> list[Any]:
        devices = [candidate.device_id for candidate in found]
        offering = starts._offering(connection, devices, cpus, now)
        booked = room.booked_many(connection, devices, now)
        kept: list[Any] = []
        for candidate in found:
            vm_class = cast(str, classes[candidate.device_id])  # a candidate with room has a class (`sized_room`)
            need = vm_size.memory_mib(cpus, vm_class, candidate.capacity.vm_memory_budget_mib)
            if candidate.device_id in offering and room.has_room(candidate, need, booked[candidate.device_id]):
                memories[candidate.device_id] = need
                kept.append(candidate)
        return kept

    return admits


def _place(
    connection: Connection,
    build: Build,
    wg_id: UUID,
    found: list[Any],
    load: _Load,
    *,
    now: datetime,
    online_seconds: int,
) -> int:
    """Phase B of `place_pass`, under the placement's lock whenever the plan `found` has candidates: the build ranked on
    its plan (`ranked_device` with `found`: the plan's candidates refreshed after the lock), claimed and written; 1 when
    it was placed, else 0. A build without a device or an executor is marked tried (`_waits` says why). A plan whose
    candidates no longer fit is not ranked again: a later pass plans the build anew."""
    executor = load.executor()
    device = None
    disks: dict[str, int] = {}
    memories: dict[str, int] = {}
    unmeasured: set[str] = set()
    if executor is not None and found:
        device = ranked_device(
            connection,
            wg_id,
            build.cpus,
            DEVICE_FEATURE,
            now=now,
            online_seconds=online_seconds,
            refused=_refusing(build, now),
            sized=load.devices,
            disks=disks,
            unmeasured=unmeasured,
            admits=_booking(connection, build.cpus, now, memories),
            found=found,
            reads=diskroom.Reads(connection, now),
        )
    if not _claim(connection, build):
        return 0  # a report or an order holds it: the next pass tries it
    if device is None or executor is None:
        connection.execute(_CHECKED, (now, build.id))  # tried: the next pass tries the others first
        _waits(connection, build, unmeasured)
        return 0
    _write(
        connection,
        build,
        state=PLACED,
        reason=None,
        device=UUID(device),
        executor=executor,
        placements=build.placements + 1,
        placed_at=now,
        disk=disks[device],
        memory=memories[device],
    )
    return 1


def place_pass(connection: Connection, *, now: datetime, online_seconds: int, tried: set[UUID]) -> int | None:
    """One step of the placement of a pass (module docstring, **The job**, point 3), in a transaction of its own: the
    waiting build tried longest ago that is not in `tried` to a device with room and an executor while fewer than
    `LISTED_BUILDS` builds live; the number placed (0 or 1), None while another pass runs. The build it read
    joins `tried`, so the caller's next step takes the one behind it (`agent_hub.images.jobs.place`, at most
    `PLACE_LIMIT` steps); none joins when no other build waits. A step reads again what the live builds hold, so it
    counts the build the step before it placed.

    Phase A, under the pass lock `LOCK` and without the placement's lock: the waiting build, its end when its task is
    gone, the serving executors, what the live builds hold (`_Load.read`: only a placement pass makes a build live and
    `LOCK` is held for the whole transaction; a report or an order only lowers it) and its workgroup's candidates of
    `now`, the plan (`load.candidates` as the placement of a test run reads them, `run`, without their reservations,
    which the ranking under the lock reads; none while `LISTED_BUILDS` builds live). Phase B: the
    placement's lock (`occupancy.try_lock`, after the audit lock) is only tried, never waited for, and held from
    there through the ranking of the plan on what is promised now (`ranked_device` with `found`), the claim and
    the write to the commit (`_place`); a plan without a candidate takes no lock. The step takes no task or session
    row, so it holds none while it tries the audit lock and never waits for a row under it (the claims are `SKIP
    LOCKED`), the lock order of every request of the hub.

    A build that is not placed is marked tried, so the next pass tries others first - also while no executor serves or
    the placement's lock is held, so the scan always moves on; a build whose task is gone ends `failed` (`NO_TASK`). A
    placed build records the disk and the RAM its device admitted (`disk_mib`, `ranked_device` with `disks`;
    `memory_mib`, `_booking`) and keeps its refusals; every device that refused the build is left out only within its
    hold (`_refusing`)."""
    if not lock(connection):
        return None
    row = connection.execute(_WAITING, (list(tried),)).fetchone()
    if row is None:
        return 0
    build = _build(row)
    tried.add(build.id)
    task = _tasks(connection, [build]).get(build.task_id)
    if task is None:  # a build whose task is gone ends whether or not an executor serves
        if _claim(connection, build):
            _write(connection, build, state=FAILED, reason=NO_TASK, ended_at=now)
        return 0
    executors = serving(connection, now, online_seconds).executors
    load = _Load.read(connection, list(executors)) if executors else None
    found: list[Any] = []
    if load is not None and load.executor() is not None:
        found = scheduler_load.candidates(connection, task[1], now, online_seconds, run=True, reserved_now=False)
    if load is None or (found and not occupancy.try_lock(connection)):
        if _claim(connection, build):  # tried: the scan moves on to the builds behind it in the next pass
            connection.execute(_CHECKED, (now, build.id))
        return 0
    return _place(connection, build, task[1], found, load, now=now, online_seconds=online_seconds)


def _retire(connection: Connection, kind: str, now: datetime) -> int:
    """Retire every published image of `kind` but the `KEPT` newest by the order of their builds (module docstring,
    **Ranking**), at most `RETIRE_LIMIT` at once, under the kind's lock (`PUBLISH_LOCK`, the caller took it); the
    number retired."""
    rows = connection.execute(_TO_RETIRE, (kind, KEPT, RETIRE_LIMIT)).fetchall()
    if rows:
        connection.execute(_RETIRE, (now, [str(row[0]) for row in rows]))
    return len(rows)


def _needed(connection: Connection, device: UUID, sha256: str, seen: datetime) -> bool:
    """Whether the device still needs the image now (`_NEEDED`, against the report's evidence `seen`), under its queue
    lock."""
    row = connection.execute(_NEEDED, {"device": device, "sha256": sha256, "seen": seen}).fetchone()
    return row is not None and bool(row[0])


def _deletes(connection: Connection, now: datetime) -> int:
    """Queue the launcher's delete of every retired image a device's launcher still reports (module docstring) on the
    page of `REPORTS_PER_PASS` reports after the device the last pass ended at (`_ROTATION`, `_REPORT_PAGE`), at most
    `DELETES_PER_PASS` tried per pass; the number queued. The cursor moves to the last device tried when the pass's
    deletes ran out, else to the page's last device, and back to the start after the last page, so a page without a
    retired image moves it as well. A device whose queue is busy or full now, or that is no platform device, gets no
    order now and is tried again when the rotation comes round. Each delete is queued under the device's queue lock
    (`orders.lock_queue`, taken only when free) after `_needed` found no start queued, or ended since the report's
    evidence, meanwhile that names the image, and no live build of the device with its digest: the producers of the
    device's orders, and a `built` report that establishes a digest on the device (`_establishes`), are serialized by
    that lock."""
    page = connection.execute(_REPORT_PAGE, (_ROTATION["after"], REPORTS_PER_PASS)).fetchall()
    named = [(device, seen, str(image.get("sha256"))) for device, seen, images in page for image in images]
    rows: list[tuple[Any, ...]] = []
    if named:
        columns = [list(column) for column in zip(*named, strict=True)]
        rows = connection.execute(_HOLDERS, (*columns, DELETES_PER_PASS)).fetchall()
    queued = 0
    for device, sha256, seen in rows:
        if not orders.lock_queue(connection, device) or _needed(connection, device, sha256, seen):
            continue  # another producer queues for it now, or a start queued or ended since `_HOLDERS` names the image
        try:
            orders.enqueue(connection, device, "delete", {"image_sha256": sha256}, now=now, order_id=UUID(uuid7()))
        except (orders.QueueBusy, orders.QueueFull, orders.NotPlatform):
            continue
        queued += 1
    if len(rows) == DELETES_PER_PASS:
        _ROTATION["after"] = str(rows[-1][0])
    elif len(page) == REPORTS_PER_PASS:
        _ROTATION["after"] = str(page[-1][0])
    else:
        _ROTATION["after"] = ZERO_DEVICE
    return queued


# -- the reads ------------------------------------------------------------------------------------------------------


def view_read(device: UUID, *, now: datetime, online_seconds: int) -> db_kept.Read:
    """The one statement of `device_view` (`_VIEW`) for `device` at `now`. The device state sends it ahead with the
    other areas' reads (`agent_hub.images.device_state`, `ahead` of `agent_hub.device.state.Section`), and
    `device_view` then takes its rows without a statement of its own (`agent_hub.db.kept.rows`); anywhere else
    `device_view` sends it itself."""
    return db_kept.Read(
        _VIEW,
        {
            "device": device,
            "feature": DEVICE_FEATURE,
            "fresh": _fresh(now),
            "executors": EXECUTORS_MAX,
            "online": now - timedelta(seconds=online_seconds),
            "listed": LISTED_BUILDS,
        },
    )


@dataclass(frozen=True)
class _View:
    """The rows of `_VIEW` by part."""

    eligible: bool
    serving: Serving
    placed: list[tuple[Build, tuple[UUID, UUID] | None]]
    kept: list[tuple[Build, tuple[UUID, UUID] | None]]
    images: list[tuple[Image, int, int]]


def _owner(row: Any) -> tuple[UUID, UUID] | None:
    """The organization and workgroup of a build's task in a row of `_VIEW`, None while the hub holds no such task."""
    org, wg = row[_VIEW_OWNER]
    return None if org is None else (cast(UUID, org), cast(UUID, wg))


def _view(rows: Iterable[Any]) -> _View:
    """The parts of `_VIEW` (its docstring); the serving executors judged as `serving` judges them (`_serving_of`)."""
    parts: dict[int, list[Any]] = {}
    for row in rows:
        parts.setdefault(int(row[0]), []).append(row)
    executors = [(cast(UUID, row[_VIEW_EXECUTOR]), row[-1]) for row in parts.get(1, [])]
    channels = {executor: str(channel) for executor, channel in executors if channel is not None}
    return _View(
        eligible=bool(parts.get(0)),
        serving=_serving_of([executor for executor, _ in executors], channels),
        placed=[(_build(row[_VIEW_BUILD]), _owner(row)) for row in parts.get(2, [])],
        kept=[(_build(row[_VIEW_BUILD]), _owner(row)) for row in parts.get(3, [])],
        images=[
            (_image(row[_VIEW_IMAGE]), int(row[0]) - 4, int(row[1]))
            for part in range(4, 5 + len(KINDS))
            for row in parts.get(part, [])
        ],
    )


def _images(view: _View) -> list[dict[str, Any]]:
    """The current and previous image of each kind with their address while their executor serves, then the newest
    retired ones the device may delete, without an address (`_VIEW_IMAGES`)."""
    found: list[dict[str, Any]] = []
    for image, part, rank in view.images:
        if part == len(KINDS):
            found.append(image_json(image, "retired", None))
        else:
            found.append(image_json(image, "current" if rank == 1 else "previous", view.serving.address(image)))
    return found


def _placed_json(build: Build, owner: tuple[UUID, UUID], now_serving: Serving) -> dict[str, Any]:
    """A build placed on the device, as `device_view` names it."""
    assert build.executor_id is not None
    return {
        "id": str(build.id),
        "kind": build.kind,
        "source_commit": build.source_commit,
        "task_id": str(build.task_id),
        "org_id": str(owner[0]),
        "wg_id": str(owner[1]),
        "cpus": build.cpus,
        "timeout_seconds": build.timeout_seconds,
        "max_bytes": build.max_bytes,
        "state": build.state,
        "executor_id": str(build.executor_id),
        "channel": now_serving.channel(build.executor_id),
        "placements": build.placements,
    }


def _kept_json(build: Build) -> dict[str, Any]:
    """A build whose image the device keeps, as `device_view` names it."""
    return {
        "id": str(build.id),
        "kind": build.kind,
        "device_id": str(build.device_id),
        "max_bytes": build.max_bytes,
        "state": build.state,
        "sha256": build.sha256,
        "size_bytes": build.size_bytes,
        "placements": build.placements,
    }


def start_image(connection: Connection, kind: str, *, now: datetime, online_seconds: int) -> dict[str, Any] | None:
    """The image a launcher's start order of a VM of `kind` names (ADR-2020 section 3 point 1): the current image of
    the kind as `{sha256, size_bytes, address}` (`contracts/launcher/objects.json#/$defs/start_image`, signed with the
    order), or None while the kind has no current image or its executor serves no images (`serving`, which asks for a
    usable channel) - then no start order is queued. The producer of the start orders (ML-09) takes the image from
    here; the launcher fetches it from the address with a request signed with its device key and checks the SHA-256
    and the size before it uses it."""
    if kind not in KINDS:
        raise ValueError(f"unknown image kind {kind!r}")
    row = connection.execute(_CURRENT, (kind, 1)).fetchone()
    if row is None:
        return None
    image = _image(row)
    found = serving(connection, now, online_seconds).address(image)
    if found is None:
        return None
    return {"sha256": image.sha256, "size_bytes": image.size_bytes, "address": found}


def device_view(connection: Connection, device: UUID, *, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/device/images` (module docstring, **Reads**): a build whose task is gone is in neither list (the job or
    the next report ends it); a build that has not started only while the device may still be given builds
    (`_eligible`: its feature and the minimum runner version), so a device that no longer may gets no new work and the
    job places the build anew, while a started build stays named and runs on; a build's channel only while its executor
    serves images; the builds the device keeps only while it serves images itself. One statement (`_VIEW`,
    `view_read`), which the device state sends ahead (`agent_hub.images.device_state`)."""
    view = _view(db_kept.rows(connection, view_read(device, now=now, online_seconds=online_seconds)))
    # a build whose task is gone names no VM billed to nobody, and the job ends it (`NO_TASK`)
    builds = [
        _placed_json(build, owner, view.serving)
        for build, owner in view.placed
        if owner is not None and (view.eligible or build.state != PLACED)
    ]
    kept = view.kept if device in view.serving.executors else []
    stores = [_kept_json(build) for build, owner in kept if owner is not None]
    return {"images": _images(view), "builds": builds, "stores": stores}


def listing(connection: Connection, *, now: datetime, online_seconds: int) -> dict[str, Any]:
    """`GET /v1/platform/images` (module docstring, **Reads**): the newest builds and images, each newest first, the
    images with their state from one statement (`_NEWEST_IMAGES`); an image's address only while it is not retired and
    its executor serves images. A build whose task is gone is listed on purpose, with its failure `no_task` once the
    job or a report ended it, so the operator sees it."""
    now_serving = serving(connection, now, online_seconds)
    images = []
    for row in connection.execute(_NEWEST_IMAGES, (LIST_LIMIT,)).fetchall():
        image, state = _image(row[:9]), str(row[9])
        images.append(image_json(image, state, None if state == "retired" else now_serving.address(image)))
    return {
        "builds": [build_json(_build(row)) for row in connection.execute(_NEWEST_BUILDS, (LIST_LIMIT,)).fetchall()],
        "images": images,
    }
