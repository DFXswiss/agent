"""U-HUB-images (timing, ADR-2020 D-2020-8, ML-05, rule E-87, ADR-1191): asserts that the four routes of the images of
the VMs answer each call within the maximum in the hub's process, on a real PostgreSQL, at a production volume, and so
does each of their statements, each transaction of a pass of the job `images.loop`, the occupancy's statement of the
live image builds and the occupancy count with and without it. Marked `timing`, it runs only in the heavy test run
`hub/deploy and release`; its figures of a test VM with few cores are no measurement at the hub, so the route files of
docs/platform/hub-call-inventory call none of the four routes held (P-PR2900, P-PR3196, V-PR3127).
A call that waits for the audit lock while a placement pass holds it is timed by
`tests/platform/hub/images/test_images_lock_timing.py`.

Volume, the rows a long use leaves, since the hub never deletes one (E-66), every ID of version 7 as the contracts
take it (`V7`):

- the estate of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`_estate`): 300 online devices assigned to
  one workgroup, 100,000 tasks, 500,000 ended and 20,000 resting sessions; here every device of that workgroup is a
  platform device of the class sold that announced `vm.image_build` (`store.DEVICE_FEATURE`), so the placement ranks
  the scheduler's real candidates;
- the bench's certified central executor, online, that announced `central.images` (`store.EXECUTOR_FEATURE`) and
  reported its archive channel: every call, report and pass acts with it, so `place_pass` really places;
- `ENDED` ended builds (published and failed by turns), `PUBLISHED` images of each kind of which all but the two newest
  are retired, a launcher report of the 16 newest retired images on every platform device, `PLACED` builds placed on
  the measured device with the executor and `WAITING` waiting builds of the estate's task;
- `CERTIFICATES` stored central certificates of devices that are no executors (a history the job's verification never
  reads: it probes the newest certificate of each device that announced `central.images`, `store._CANDIDATES`), and the
  job's record of the bench's executor (`hub.vm_image_executor`), which every request reads.

Before every pass the heartbeats of every device are renewed at the hub's clock (`renew`), and the launcher reports
name the 16 newest retired images again (`HOLDERS`), so no device ages out of the online window and every pass has
retired images to delete; the builds a pass placed end after it, outside the clock, so the executor stays below its
bound of `store.LISTED_BUILDS`.

Calls, each measured around the hub app's whole ASGI stack (`Timer`, ADR-1191 section 2), `CALLS` after `WARM`:
`GET /v1/device/images` of the device and of the executor - the executor's also with the cache of the verified platform
log cleared before every call, and so `GET /v1/platform/images` -, `POST /v1/device/image-builds/{id}/report` (a first
`started`, a repeated one, an unknown build, a first `built`, and the executor's `stored`, which publishes an image and
retires the one beyond the two newest), `POST /v1/platform/image-builds` (a new order, a repeated one) and
`GET /v1/platform/images`. Statements, each on a new connection, its first and further executions, each in a
transaction that is rolled back (the writes too: the order's insert, the supersede, a build's update, the publication,
the retirement, the job's record of the executors), each asserted first to take the path it is measured for
(`PATHS`). The job: `PASSES` passes of `store.run_pass` (each with the verification of the executors beside
`CERTIFICATES`, one image to retire and `store.LIVE_LIMIT` live builds to check), of `store.delete_pass`
(`store.DELETES_PER_PASS` launcher deletes) and of
the `store.PLACE_LIMIT` transactions of `store.place_pass` after it (each one waiting build of the estate's workgroup,
tried before every other), each timed around its transaction and asserted: the first to have retired one image and
checked its live builds, the second to have queued its delete batch, each of the others to have placed its build. The
occupancy: `occupancy.IMAGE_BUILDS` over every
device, and `occupancy.counts` over every device with the switch `central_images` bound off and on.
"""

from __future__ import annotations

import gc
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.centralbuilds import store as centralbuilds
from agent_hub.crypto.ids import uuid7
from agent_hub.features import LOCAL, Switches
from agent_hub.http import limits
from agent_hub.images import store
from agent_hub.images.states import LIVE, LIVE_SQL
from agent_hub.launcher import orders
from agent_hub.orgs import logs
from agent_hub.scheduler import diskroom, occupancy
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.images.occupancy_switch import ENDED
from tests.platform.hub.images.support import BUILDS, IMAGES, LISTING, PLATFORM, SIZE, ZERO, Bench, body, report_path
from tests.platform.hub.launcher.timing import lines, over, statement_figures, statement_lines
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED as ESTATE_SEEDED
from tests.platform.hub.scheduler.test_runner_version_timing import V7, _estate
from tests.platform.hub.tasks.support import Desk as TaskDesk

PUBLISHED, PLACED, WAITING = 20_000, 250, 50
"""`PLACED`: as many builds as a device can hold work VMs (`agent_runner.workvm.accounts.MAX_SLOTS`)."""
CERTIFICATES = 100_000
"""Stored central certificates of 1,000 devices that are no executors, 100 each (the history of their renewals, E-66):
neither the routes nor the job read one of them."""
CALLS, WARM, PASSES, COUNTED = 200, 20, 30, 20
PASS_STEPS = ("run_pass", "delete_pass", "place_pass")
"""The functions of `agent_hub.images.store` the job runs in transactions of their own, in its order."""
CHECKED_NOW = f"SELECT count(*) FROM hub.vm_image_build WHERE state IN ({LIVE_SQL}) AND checked_at = %s"
"""The live builds the pass of this moment checked."""
UNKNOWN = "01930028-0000-7000-8000-0000000000ff"
"""A build no row names."""
SEEDED = (
    *ESTATE_SEEDED,
    "hub.vm_image_build",
    "hub.vm_image",
    "hub.launcher_report",
    "hub.launcher_order",
    "hub.central_channel",
    "hub.central_certificate",
    "hub.vm_image_executor",
)
WORKGROUP = "SELECT device_id FROM hub.wg_device WHERE wg_id = %s"
RENEW = (
    "UPDATE hub.device_presence SET last_heartbeat_at = %(now)s, connected_at = least(connected_at, %(now)s),"
    " disconnected_at = NULL"
)
NEWEST_RETIRED = (
    "(SELECT jsonb_agg(jsonb_build_object('sha256', sha256, 'size_bytes', size_bytes)) FROM (SELECT sha256, size_bytes"
    " FROM hub.vm_image WHERE retired_at IS NOT NULL ORDER BY retired_at DESC, sha256 DESC LIMIT 16) i)"
)
MEASURED_DISK = (
    "UPDATE hub.device SET capacity = coalesce(capacity, '{}'::jsonb)"
    " || jsonb_build_object('disk_container_free_mib', 1048576, 'disk_container_growth_mib', 0,"
    " 'memory_free_mib', 57344) WHERE id = ANY(%s::uuid[])"
)
"""Measured disk figures on every device of the estate's workgroup (a TiB free, no growth): the placement of an image
build takes only a device that reports them; and 56 GiB of RAM free for a new VM, which it weighs against the hub's
bookings (`store._booking`)."""
HOLDERS = f"UPDATE hub.launcher_report SET images = {NEWEST_RETIRED}"
"""The launcher of every platform device holds the 16 newest retired images (refreshed before every pass)."""
SEED = f"""
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason,
  device_id, executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at, ordinal)
SELECT {V7}, (ARRAY['golden', 'work'])[1 + n %% 2], substr(md5(n::text) || md5((n + 1)::text), 1, 40),
  %(task)s, 4, 3600, 17179869184, CASE WHEN n %% 4 < 2 THEN 'published' ELSE 'failed' END,
  CASE WHEN n %% 4 < 2 THEN NULL ELSE 'exit' END, %(device)s, %(executor)s, 1,
  CASE WHEN n %% 4 < 2 THEN encode(sha256(n::text::bytea), 'hex') END,
  CASE WHEN n %% 4 < 2 THEN 4294967296 END,
  %(old)s - n * interval '1 minute', %(old)s - n * interval '1 minute', %(old)s - n * interval '1 minute'
    + interval '20 minutes', %(ended)s - n + 1
FROM generate_series(1, %(ended)s) n;
INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal, published_at,
  retired_at)
SELECT b.sha256, b.kind, b.size_bytes, b.id, b.source_commit, b.executor_id, b.ordinal, b.ended_at,
  b.ended_at + interval '1 day'
FROM (SELECT *, row_number() OVER (PARTITION BY kind ORDER BY created_at DESC) AS r FROM hub.vm_image_build
  WHERE state = 'published') b WHERE b.r <= %(published)s;
UPDATE hub.vm_image SET retired_at = NULL WHERE sha256 IN (SELECT sha256 FROM (SELECT sha256,
  row_number() OVER (PARTITION BY kind ORDER BY ordinal DESC) AS r FROM hub.vm_image) i
  WHERE i.r <= 2);
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, device_id,
  executor_id, placements, created_at, placed_at, ordinal, disk_mib)
SELECT {V7}, (ARRAY['golden', 'work'])[1 + n %% 2], substr(md5('open' || n) || md5('o' || n), 1, 40),
  CASE WHEN n <= %(placed)s THEN %(task)s::uuid ELSE %(estate_task)s::uuid END, 4, 3600, 17179869184,
  CASE WHEN n <= %(placed)s THEN 'placed' ELSE 'waiting' END,
  CASE WHEN n <= %(placed)s THEN %(device)s::uuid END, CASE WHEN n <= %(placed)s THEN %(executor)s::uuid END,
  CASE WHEN n <= %(placed)s THEN 1 ELSE 0 END, %(now)s - interval '1 hour' + n * interval '1 second',
  CASE WHEN n <= %(placed)s THEN %(now)s END, %(ended)s + n, CASE WHEN n <= %(placed)s THEN 61440 END
FROM generate_series(1, %(placed)s + %(waiting)s) n;
UPDATE hub.device SET updated_at = %(now)s - interval '1 minute' WHERE id = %(device)s;
INSERT INTO hub.central_certificate (device_id, seq, sig, created_at)
SELECT md5('certificate' || (n / 100))::uuid, n %% 100 + 1,
  decode(md5(n::text) || md5((n + 1)::text) || md5((n + 2)::text) || md5((n + 3)::text), 'hex'),
  %(old)s + n * interval '1 second'
FROM generate_series(0, %(certificates)s - 1) n;
INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)
VALUES (%(device)s, 'test', %(now)s, %(now)s)
ON CONFLICT (device_id) DO UPDATE SET last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL;
INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances, images, capacity,
  health, running)
SELECT d.id, %(now)s, %(now)s, '1.0.0', 3600, '[]'::jsonb, {NEWEST_RETIRED}, '{{}}'::jsonb, '{{}}'::jsonb, '[]'::jsonb
FROM hub.device d WHERE d.kind = 'platform'
  AND NOT EXISTS (SELECT 1 FROM hub.launcher_report r WHERE r.device_id = d.id)
"""
NEW_BUILD = """
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, device_id,
  executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at, ordinal)
VALUES (%(id)s, %(kind)s, %(commit)s, %(task)s, 4, 3600, 17179869184, %(state)s, %(device)s, %(executor)s,
  %(placements)s, %(sha256)s, %(size)s, %(created)s, %(placed_at)s, %(ended_at)s,
  (SELECT coalesce(max(ordinal), 0) + 1 FROM hub.vm_image_build WHERE kind = %(kind)s))
"""
NEW_IMAGE = """
INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, ordinal, published_at)
VALUES (%(sha256)s, 'golden', 4294967296, %(id)s, %(commit)s, %(executor)s,
  (SELECT ordinal FROM hub.vm_image_build WHERE id = %(id)s), %(now)s)
"""
END_PLACED = (
    "UPDATE hub.vm_image_build SET state = 'failed', reason = 'exit', ended_at = %(now)s"
    f" WHERE state IN ({LIVE_SQL}) AND NOT (id = ANY(%(kept)s::uuid[]))"
)
"""The live builds the calls and the passes made end outside the clock: the executor keeps only the seeded ones."""


def _some(found: Any) -> bool:
    """The statement returned or changed at least one row."""
    return bool(found)


def _none(found: Any) -> bool:
    """The statement returned or changed no row: its path at this volume (a new order, nothing left to retire, no
    executor to drop)."""
    return found in ([], 0)


def _taken(found: Any) -> bool:
    """A transaction lock taken when free (`TRY_BUILD_LOCK` answered true)."""
    return bool(found == [(True,)])


PATHS: dict[str, Callable[[Any], bool]] = {
    "waiting build tried longest ago": _some,
    "live builds checked longest ago": _some,
    "checked": _some,
    "claim": _some,
    "one build": _some,
    "one build of its device or executor": _some,
    "one build of its device, claimed": _some,
    "kind lock of the publications": _taken,
    "kind lock of the orders": _taken,
    "digest lock of the publications": _taken,
    "same kind and commit, a repeated order": _some,
    "same kind and commit, a new order": _none,
    "task of an order": _some,
    "insert of an order": _some,
    "waiting builds of a kind": _some,
    "waiting builds of a kind, claimed": _some,
    "supersede": _some,
    "update of a build": _some,
    "tasks of builds": _some,
    "channels of the executors": lambda found: bool(found) and found[0][1] is not None,
    "serving executors": _some,
    "one serving executor": _some,
    "the job's record of the verified executors": _some,
    "the job's drop of the executors it no longer verifies": _none,
    "the job's verification: the newest certificates of the devices that keep images": lambda found: len(found) == 1,
    "live builds of a pass, claimed and checked": lambda found: len(found) == store.LIVE_LIMIT,
    "live builds of every device": _some,
    "live builds of the serving executors": _some,
    "classes of the candidates": _some,
    "disk of the live image builds": lambda found: any(int(row[1]) > 0 for row in found),
    "RAM of the live image builds, read again under the lock": _some,
    "publish": _some,
    "retire": _some,
    "builds on a device": _some,
    "builds of an executor": _some,
    "a device's read in one statement": lambda found: any(row[0] == 2 for row in found),
    "an executor's read in one statement": lambda found: any(row[0] == 3 for row in found),
    "newest builds": _some,
    "current images of a kind": _some,
    "images of a device's read": _some,
    "images still needed on a device": lambda found: found == [(False,)],
    "a queued delete of an image on a device": _none,
    "queue lock of a device's launcher orders": _taken,
    "newest images with their state": _some,
    "images to retire": _none,
    "a page of launcher reports": lambda found: len(found) == store.REPORTS_PER_PASS,
    "launchers holding retired images": _some,
}
"""The path each measured statement is measured for (`Scene.statements`), asserted before it is measured."""


def _probe(connect: Callable[[], psycopg.Connection[Any]], statement: str, values: Any) -> Any:
    """The rows `statement` returns, or else the number of rows it changes, in one execution on a new connection in a
    transaction that is rolled back (as `statement_figures` runs it)."""
    with connect() as connection, connection.transaction(force_rollback=True):
        cursor = connection.execute(statement, values)
        return cursor.fetchall() if cursor.description is not None else cursor.rowcount


def _hex(prefix: str, number: int, width: int) -> str:
    return (prefix + f"{number:x}").rjust(width, "0")[-width:]


class Scene:
    """The seeded hub with the timer in place (module docstring)."""

    def __init__(self, bench: Bench, estate_task: str, writer_url: str) -> None:
        self.bench, self.estate_task, self.writer_url = bench, estate_task, writer_url
        self.timer = Timer(bench.hub.app.middleware_stack)
        bench.hub.app.middleware_stack = self.timer
        self.counter = 0
        self.seeded = [str(row[0]) for row in bench.rows("SELECT id FROM hub.vm_image_build WHERE state = 'placed'")]

    def next(self) -> int:
        self.counter += 1
        return self.counter

    def insert(self, statement: str, **values: Any) -> None:
        with self.bench.hub.pool.connection() as connection, connection.transaction():
            connection.execute(statement, values)

    def build(
        self,
        state: str,
        *,
        task: str,
        device: str | None,
        executor: str | None,
        sha256: str | None,
        created: Any = None,
    ) -> str:
        """A build of `state` outside the timer; its ID."""
        number, build_id, now = self.next(), uuid7(), self.bench.hub.clock()
        placed = state in LIVE or state == store.PUBLISHED
        self.insert(
            NEW_BUILD,
            id=build_id,
            kind="golden",
            commit=_hex("b", number, 40),
            task=task,
            state=state,
            device=device,
            executor=executor,
            placements=1 if placed else 0,
            sha256=sha256,
            size=SIZE if sha256 else None,
            created=created or now,
            placed_at=now if placed else None,
            ended_at=now if state == store.PUBLISHED else None,
        )
        return build_id

    def renew(self) -> None:
        """Fresh heartbeats of every device at the hub's clock (module docstring)."""
        self.insert(RENEW, now=self.bench.hub.clock())

    def measure(self, call: Callable[[], Any], reset: Callable[[], Any] = lambda: None) -> list[float]:
        for _ in range(WARM):
            reset()
            call()
        gc.collect()
        found = []
        for _ in range(CALLS):
            reset()
            before = len(self.timer.seen)
            call()
            assert len(self.timer.seen) == before + 1
            found.append(self.timer.seen[-1])
        return found

    @staticmethod
    def ok(response: Any) -> Any:
        assert response.status_code == 200, response.text
        return response.json()

    def reads(self, measured: dict[str, list[float]]) -> None:
        """The device reads of the module docstring, warm and with a cold platform log, into `measured`."""
        bench, ok = self.bench, self.ok
        measured["GET /v1/device/images, the build device"] = self.measure(lambda: ok(bench.client.get(IMAGES)))
        kept = self.measure(lambda: ok(bench.executor_client.get(IMAGES)))
        assert len(ok(bench.executor_client.get(IMAGES))["stores"]) == PLACED  # the serving executor reads its part
        measured["GET /v1/device/images, the executor"] = kept
        # the cold cache of the verified platform log before every call: the reads take the executors from the job's
        # record and never verify the log or a certificate, so the cold cache and the stored certificates
        # (`CERTIFICATES`) change nothing of them
        measured["GET /v1/device/images, the executor, a cold platform log"] = self.measure(
            lambda: ok(bench.executor_client.get(IMAGES)), logs.PLATFORM_LOGS.clear
        )
        measured["GET /v1/platform/images, a cold platform log"] = self.measure(
            lambda: ok(bench.hub.root.get(LISTING)), logs.PLATFORM_LOGS.clear
        )
        assert ok(bench.client.get(IMAGES))["images"][0]["address"] is not None  # the executor serves, cold or not

    def calls(self) -> dict[str, list[float]]:
        """Every call of the module docstring, by its name."""
        bench, ok = self.bench, self.ok
        for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client
            limits.PER_MINUTE[kind] = 10_000_000
        # a raised limit fills a bucket that exists only with the time that passes (`RateLimiter._bucket`), and the
        # bench's executor was certified through the root client: one second refills every bucket far beyond the calls
        # below, well within the executor's verification (`store.FRESH_S`) and the heartbeats' window (30 s)
        bench.hub.clock.advance(1)
        device, executor = bench.device.id, bench.executor.id
        measured: dict[str, list[float]] = {}
        self.reads(measured)
        build = self.seeded[0]

        def back() -> None:
            with bench.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.vm_image_build SET state = 'placed' WHERE id = %s AND state = 'started'", (build,)
                )

        def started() -> None:
            assert ok(bench.client.post(report_path(build), json=body("started"))) == {"state": "started"}

        measured["POST /v1/device/image-builds/{id}/report, the first started"] = self.measure(started, back)

        def repeated() -> None:
            assert ok(bench.client.post(report_path(build), json=body("started"))) == {"state": "started"}

        measured["POST /v1/device/image-builds/{id}/report, a repeated started"] = self.measure(repeated)

        def unknown() -> None:
            assert bench.client.post(report_path(UNKNOWN), json=body("started")).status_code == 404

        measured["POST /v1/device/image-builds/{id}/report, an unknown build (404)"] = self.measure(unknown)
        state: dict[str, str] = {}

        def fresh_started() -> None:
            state["build"] = self.build("started", task=str(bench.task), device=device, executor=executor, sha256=None)
            state["sha256"] = _hex("c", self.counter, 64)

        def built() -> None:
            report = body("built", sha256=state["sha256"], size_bytes=SIZE)
            assert ok(bench.client.post(report_path(state["build"]), json=report)) == {"state": "built"}

        measured["POST /v1/device/image-builds/{id}/report, the first built"] = self.measure(built, fresh_started)

        def fresh_built() -> None:
            sha256 = _hex("d", self.next(), 64)
            state["build"] = self.build("built", task=str(bench.task), device=device, executor=executor, sha256=sha256)
            state["sha256"] = sha256

        def stored() -> None:
            report = body("stored", sha256=state["sha256"], size_bytes=SIZE)
            answer = ok(bench.executor_client.post(report_path(state["build"]), json=report))
            assert answer == {"state": "published"}

        measured["POST /v1/device/image-builds/{id}/report, stored: a publication and a retirement"] = self.measure(
            stored, fresh_built
        )

        def order_body() -> dict[str, Any]:
            return {"kind": "work", "source_commit": _hex("e", self.counter, 40), "task_id": str(bench.task)}

        def order() -> None:
            assert ok(bench.hub.root.post(BUILDS, json=order_body()))["result"] == "ordered"

        measured["POST /v1/platform/image-builds, a new order"] = self.measure(order, self.next)

        def again() -> None:
            assert ok(bench.hub.root.post(BUILDS, json=order_body()))["result"] == "exists"

        measured["POST /v1/platform/image-builds, a repeated order"] = self.measure(again)
        measured["GET /v1/platform/images"] = self.measure(lambda: ok(bench.hub.root.get(LISTING)))
        self.insert(END_PLACED, now=bench.hub.clock(), kept=self.seeded)
        return measured

    def passes(self) -> dict[str, list[float]]:
        """`PASSES` passes of each transaction of the job, each timed around its transaction, with what is prepared
        before it outside the clock: fresh heartbeats, the launcher reports of the newest retired images, one new
        published image for `run_pass` to retire, and `PLACE_LIMIT` waiting builds of the estate's workgroup, older
        than every other untried one, for `place_pass` to place; each pass is asserted to have retired one image,
        checked `LIVE_LIMIT` live builds, queued `DELETES_PER_PASS` launcher deletes and placed `PLACE_LIMIT` builds,
        which end after it outside the clock."""
        hub, config, executor = self.bench.hub, self.bench.hub.config, self.bench.executor.id
        estate = self.estate_task
        found: dict[str, list[float]] = {f"job images.loop, {name}": [] for name in PASS_STEPS}
        for index in range(PASSES):
            hub.clock.advance(1)
            self.renew()
            sha256, task = _hex("f", self.next(), 64), str(self.bench.task)
            build = self.build(store.PUBLISHED, task=task, device=None, executor=executor, sha256=sha256)
            commit = _hex("f", self.counter, 40)
            self.insert(NEW_IMAGE, sha256=sha256, id=build, commit=commit, executor=executor, now=hub.clock())
            self.insert(HOLDERS)
            oldest = hub.clock() - timedelta(days=3) + timedelta(seconds=index)
            for _ in range(store.PLACE_LIMIT):
                self.build(store.WAITING, task=estate, device=None, executor=None, sha256=None, created=oldest)
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                done = store.run_pass(
                    connection,
                    root_key=config.platform_root_key,
                    now=hub.clock(),
                    online_seconds=config.device_online_seconds,
                )
            found["job images.loop, run_pass"].append(time.perf_counter() - started)
            assert done is not None, index
            assert (done.retired, done.lost) == (1, 0), index
            assert self.bench.rows(CHECKED_NOW, hub.clock()) == [(store.LIVE_LIMIT,)], index
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                deletes = store.delete_pass(connection, now=hub.clock())
            found["job images.loop, delete_pass"].append(time.perf_counter() - started)
            assert deletes == store.DELETES_PER_PASS, index
            tried: set[uuid.UUID] = set()
            for _ in range(store.PLACE_LIMIT):
                started = time.perf_counter()
                with hub.pool.connection() as connection, connection.transaction():
                    count = store.place_pass(
                        connection, now=hub.clock(), online_seconds=config.device_online_seconds, tried=tried
                    )
                found["job images.loop, place_pass"].append(time.perf_counter() - started)
                assert count == 1, index
            self.insert(END_PLACED, now=hub.clock(), kept=self.seeded)
        return found

    def counted(self) -> dict[str, list[float]]:
        """`occupancy.IMAGE_BUILDS` and `occupancy.counts` over every device under the placement lock, the latter
        with the switch `central_images` bound off (develop's one statement) and on, each single one in a
        transaction of its own (ADR-1191: a changed call shows its figures before and after)."""
        hub = self.bench.hub
        with hub.pool.connection() as connection:
            devices = [str(row[0]) for row in connection.execute("SELECT id FROM hub.device").fetchall()]
            live = connection.execute(f"SELECT count(*) FROM hub.vm_image_build WHERE state IN ({LIVE_SQL})").fetchone()
        assert live is not None
        assert int(live[0]) == PLACED
        found: dict[str, list[float]] = {"occupancy.IMAGE_BUILDS": []}
        totals: dict[str, int] = {}
        for _ in range(COUNTED):
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                occupancy.lock(connection)
                rows = connection.execute(occupancy.IMAGE_BUILDS, {"devices": devices}).fetchall()
            found["occupancy.IMAGE_BUILDS"].append(time.perf_counter() - started)
            assert sum(int(row[1]) for row in rows) == PLACED
        for name, switches in (
            ("occupancy.counts, central_images off", Switches(LOCAL)),
            ("occupancy.counts, central_images on", hub.config.features),
        ):
            occupancy.bind(switches)
            found[name] = []
            for _ in range(COUNTED):
                started = time.perf_counter()
                with hub.pool.connection() as connection, connection.transaction():
                    counted = occupancy.counts(connection, devices)
                found[name].append(time.perf_counter() - started)
                totals[name] = sum(counted.values())
        occupancy.bind(hub.config.features)
        assert totals["occupancy.counts, central_images on"] - totals["occupancy.counts, central_images off"] == PLACED
        return found

    def named(self) -> list[list[Any]]:
        """The devices, measurement times and SHA-256s the first page of launcher reports names, column by column, as
        `store._deletes` passes them to `store._HOLDERS`."""
        page = self.bench.rows(store._REPORT_PAGE, ZERO, store.REPORTS_PER_PASS)
        named = [(device, measured, str(image.get("sha256"))) for device, measured, images in page for image in images]
        return [list(column) for column in zip(*named, strict=True)]

    def statements(self) -> dict[str, list[float]]:
        """Every statement of `agent_hub.images.store` with its real parameters (`statement_figures`, each execution
        in a transaction that is rolled back, so the writes leave nothing), the class read of the sized placement
        (`agent_hub.centralbuilds.store.CLASSES`), the reservation of the live image builds' disk
        (`diskroom.IMAGE_RESERVED_SQL`) and their RAM the moves read again under the lock
        (`diskroom.IMAGE_MEMORY_SQL`). Before it is measured, each is executed once, rolled back as well,
        and asserted to take the path it is measured for (`PATHS`: the rows it returns or changes), so no figure is
        the figure of an empty path by mistake; the claim names the seeded build's real state and attempt."""
        bench, writer_url = self.bench, self.writer_url

        def connect() -> psycopg.Connection[Any]:
            return psycopg.connect(writer_url)

        build = self.seeded[0]
        state, placements, ordinal, commit = bench.rows(
            "SELECT state, placements, ordinal, source_commit FROM hub.vm_image_build WHERE id = %s", build
        )[0]
        row = bench.rows(f"SELECT {store.COLUMNS} FROM hub.vm_image_build WHERE id = %s", build)[0]
        written = store._build(row)
        live = [store._build(found) for found in bench.rows(store._LIVE, store.LIVE_LIMIT)]
        checked = ([found.id for found in live], [found.state for found in live], [found.placements for found in live])
        current = [str(row[0]) for row in bench.rows(store._CURRENT, "golden", store.KEPT)]
        device, executor = uuid.UUID(bench.device.id), uuid.UUID(bench.executor.id)
        devices = [str(row[0]) for row in bench.rows("SELECT id FROM hub.device")]
        tasks = sorted({self.estate_task, str(bench.task)})
        now = bench.hub.clock()
        fresh = now - timedelta(seconds=store.FRESH_S)
        online = bench.hub.config.device_online_seconds
        waiting = [str(row[0]) for row in bench.rows(store._KIND_WAITING, "golden", store.SUPERSEDE_LIMIT)]
        assert waiting  # the seeded waiting builds of the kind golden (the orders of the calls were of the kind work)
        update = {
            "id": build,
            "state": written.state,
            "reason": written.reason,
            "device": written.device_id,
            "executor": written.executor_id,
            "placements": written.placements,
            "sha256": written.sha256,
            "size": written.size_bytes,
            "placed_at": written.placed_at,
            "ended_at": written.ended_at,
            "disk": written.disk_mib,
            "started": written.started_at,
            "memory": written.memory_mib,
            "refused": list(written.refused),
            "refused_at": list(written.refused_at),
        }
        insert = {
            "id": uuid7(),
            "kind": "golden",
            "commit": "1" * 40,
            "task": str(bench.task),
            "cpus": 4,
            "limit": 3600,
            "size": 17179869184,
            "now": now,
        }
        reserved = {"ids": devices, "floor": now - diskroom.WINDOW, "skew": diskroom.SKEW.total_seconds()}
        lock = centralbuilds.TRY_BUILD_LOCK
        statements: dict[str, tuple[str, Any]] = {
            "waiting build tried longest ago": (store._WAITING, ([uuid.UUID(uuid7())],)),
            "live builds checked longest ago": (store._LIVE, (store.LIVE_LIMIT,)),
            "checked": (store._CHECKED, (now, build)),
            "claim": (store._CLAIM, (build, state, placements)),
            "one build": (store._ONE, (build,)),
            "one build of its device or executor": (store._MINE, (build, device, device)),
            "one build of its device, claimed": (store._MINE_LOCKED, (build, device, device)),
            "kind lock of the publications": (lock, (store.PUBLISH_LOCK, "golden")),
            "kind lock of the orders": (lock, (store.ORDER_LOCK, "golden")),
            "digest lock of the publications": (lock, (store.DIGEST_LOCK, "e" * 64)),
            "same kind and commit, a repeated order": (store._SAME, (written.kind, commit)),
            "same kind and commit, a new order": (store._SAME, ("golden", "1" * 40)),
            "task of an order": (store._TASK, (bench.task,)),
            "insert of an order": (store._INSERT, insert),
            "waiting builds of a kind": (store._KIND_WAITING, ("golden", store.SUPERSEDE_LIMIT)),
            "waiting builds of a kind, claimed": (store._FREE_WAITING, ("golden", store.SUPERSEDE_LIMIT)),
            "supersede": (store._SUPERSEDE, (now, waiting)),
            "update of a build": (store._UPDATE, update),
            "tasks of builds": (store._TASKS, (tasks,)),
            "channels of the executors": (store._CHANNELS, ([executor],)),
            "serving executors": (store._SERVING, (fresh, store.EXECUTORS_MAX)),
            "one serving executor": (store._SERVES, (executor, fresh)),
            "the job's record of the verified executors": (store._VERIFIED, (now, [executor])),
            "the job's drop of the executors it no longer verifies": (store._UNVERIFIED, ([executor],)),
            "the job's verification: the newest certificates of the devices that keep images": (
                store._CANDIDATES,
                (store.EXECUTOR_FEATURE,),
            ),
            "live builds of a pass, claimed and checked": (store._CHECK_LIVE, (*checked, now)),
            "live builds of every device": (store._DEVICE_LOAD, None),
            "live builds of the serving executors": (store._EXECUTOR_LOAD, ([executor],)),
            "classes of the candidates": (centralbuilds.CLASSES, (devices,)),
            "disk of the live image builds": (diskroom.IMAGE_RESERVED_SQL, reserved),
            "RAM of the live image builds, read again under the lock": (diskroom.IMAGE_MEMORY_SQL, {"ids": devices}),
            "publish": (store._PUBLISH, ("e" * 64, "golden", SIZE, build, "0" * 40, executor, ordinal, now)),
            "retire": (store._RETIRE, (now, current[-1:])),
            "builds on a device": (store._ON_DEVICE, {"device": device, "listed": store.LISTED_BUILDS}),
            "builds of an executor": (store._ON_EXECUTOR, {"device": executor, "listed": store.LISTED_BUILDS}),
            "a device's read in one statement": (
                store._VIEW,
                store.view_read(device, now=now, online_seconds=online).params,
            ),
            "an executor's read in one statement": (
                store._VIEW,
                store.view_read(executor, now=now, online_seconds=online).params,
            ),
            "newest builds": (store._NEWEST_BUILDS, (store.LIST_LIMIT,)),
            "current images of a kind": (store._CURRENT, ("golden", store.KEPT)),
            "images of a device's read": (store._VIEW_IMAGES, {"device": device}),
            "images still needed on a device": (store._NEEDED, {"device": device, "sha256": "e" * 64, "seen": now}),
            "a queued delete of an image on a device": (store._DELETE_QUEUED, (device, "e" * 64)),
            "queue lock of a device's launcher orders": (orders._LOCK, (device,)),
            "newest images with their state": (store._NEWEST_IMAGES, (store.LIST_LIMIT,)),
            "images to retire": (store._TO_RETIRE, ("golden", store.KEPT, store.RETIRE_LIMIT)),
            "a page of launcher reports": (store._REPORT_PAGE, (ZERO, store.REPORTS_PER_PASS)),
            "launchers holding retired images": (store._HOLDERS, (*self.named(), store.DELETES_PER_PASS)),
        }
        assert set(PATHS) == set(statements)
        for name, (sql, values) in statements.items():
            assert PATHS[name](_probe(connect, sql, values)), name
        return {name: statement_figures(connect, sql, values) for name, (sql, values) in statements.items()}


def _seed(owner: psycopg.Connection[Any], bench: Bench, desk: TaskDesk) -> tuple[str, float]:
    """The volume of the module docstring; the estate's task and the seconds the seed took."""
    started = time.perf_counter()
    estate_task, _session = _estate(desk, owner)
    now = bench.hub.clock()
    with owner.transaction():
        devices = [str(row[0]) for row in owner.execute(WORKGROUP, (desk.wg,)).fetchall()]
        owner.execute(PLATFORM, (store.DEVICE_FEATURE, store.DEVICE_FEATURE, devices))
        owner.execute(MEASURED_DISK, (devices,))
        values = {
            "now": now,
            "old": now - timedelta(days=1),
            "task": bench.task,
            "estate_task": estate_task,
            "device": bench.device.id,
            "executor": bench.executor.id,
            "ended": ENDED,
            "published": PUBLISHED,
            "placed": PLACED,
            "waiting": WAITING,
            "certificates": CERTIFICATES,
        }
        for statement in SEED.split(";\n"):
            if statement.strip():
                owner.execute(statement, values)
    return estate_task, time.perf_counter() - started


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_every_route_statement_and_pass_of_the_images_stays_below_the_maximum(
    bench: Bench,
    world: World,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # restored after the test; `Scene.calls` raises them for the measured clients
        monkeypatch.setitem(limits.PER_MINUTE, kind, limits.PER_MINUTE[kind])
    estate_task, seconds = _seed(owner, bench, TaskDesk.build(world))
    print(f"seeded in {seconds:.1f} s")
    quiet(migrated_db, *SEEDED)
    scene = Scene(bench, estate_task, migrated_db.writer_url)
    scene.renew()
    calls = scene.calls()
    statements = scene.statements()
    passes = scene.passes()
    counted = scene.counted()
    for line in lines(calls) + lines(passes) + lines(counted):
        print("ms max/p99/median", line)
    for line in statement_lines(statements):
        print("ms statement", line)
    for found in (calls, passes, counted, statements):
        slow = {name: values for name, values in over(found).items() if values}
        assert not slow, slow
