"""U-HUB-images (timing, ADR-2020 D-2020-8, ML-05, rule E-87, ADR-1191): the four routes of the images of the VMs
answer each call within 100 ms in the hub's process, on a real PostgreSQL, at a production volume, and so does each
of their statements and each transaction of a pass of the job `images.loop` (the figures go into the entry M-PR2231 of
docs/platform/hub-call-inventory before Ready; they come from the CI timing job).

Volume, the rows a long use leaves, since the hub never deletes one (E-66):

- the estate of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`_estate`): 300 online devices assigned to
  one workgroup, 100,000 tasks, 500,000 ended and 20,000 resting sessions; here every device of that workgroup is a
  platform device that announced `vm.image_build` (`store.DEVICE_FEATURE`), so the placement ranks the scheduler's
  real candidates;
- a certified central executor, online, that announced `central.images` (`store.EXECUTOR_FEATURE`) and reported its
  archive channel, so `place_pass` really places;
- `ENDED` ended builds (published and failed by turns), `PUBLISHED` images of each kind of which all but the two newest
  are retired, a launcher report of 16 retired images on every platform device, and `OPEN` open builds of the
  estate's task waiting, some placed on the measured device.

Calls, each measured around the hub app's whole ASGI stack (`Timer`, ADR-1191 section 2), `CALLS` after `WARM`:
`GET /v1/device/images` of the device and of the executor, `POST /v1/device/image-builds/{id}/report` (a first
`started`, a repeated one, an unknown build, a first `built`, and the executor's `stored`, which publishes an image),
`POST /v1/platform/image-builds` (a new order, a repeated one) and `GET /v1/platform/images`. Statements, each on a new
connection, its first and further executions. The job: `PASSES` passes of `store.run_pass` (each with one image to
retire and the launcher's deletes) and of `store.place_pass` (each with `store.PLACE_LIMIT` waiting builds of the
estate's workgroup to place), each timed around its transaction; the placements are counted and must happen.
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

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from agent_hub.images import store
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk as CentralDesk
from tests.platform.hub.images.support import BUILDS, IMAGES, LISTING, SIZE, Bench, report_path
from tests.platform.hub.launcher.timing import lines, over, statement_figures, statement_lines
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED as ESTATE_SEEDED
from tests.platform.hub.scheduler.test_runner_version_timing import _estate
from tests.platform.hub.tasks.support import Desk as TaskDesk

ENDED, PUBLISHED, OPEN = 200_000, 20_000, 56
CALLS, WARM, PASSES = 200, 20, 30
UNKNOWN = "01930028-0000-7000-8000-0000000000ff"
"""A build no row names."""
CHANNEL = "https://executor.test:8443"
SEEDED = (*ESTATE_SEEDED, "hub.vm_image_build", "hub.vm_image", "hub.launcher_report", "hub.central_channel")
ELIGIBLE = """
UPDATE hub.device SET kind = 'platform', owner_org = NULL,
  features = array_append(coalesce(features, '{}'::text[]), %(feature)s)
WHERE id IN (SELECT device_id FROM hub.wg_device WHERE wg_id = %(wg)s)
"""
SEED = """
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, reason,
  device_id, executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at)
SELECT gen_random_uuid(), (ARRAY['golden', 'work'])[1 + n %% 2], substr(md5(n::text) || md5((n + 1)::text), 1, 40),
  %(task)s, 4, 3600, 17179869184, CASE WHEN n %% 4 < 2 THEN 'published' ELSE 'failed' END,
  CASE WHEN n %% 4 < 2 THEN NULL ELSE 'exit' END, %(device)s, %(executor)s, 1,
  CASE WHEN n %% 4 < 2 THEN encode(sha256(n::text::bytea), 'hex') END,
  CASE WHEN n %% 4 < 2 THEN 4294967296 END,
  %(old)s - n * interval '1 minute', %(old)s - n * interval '1 minute', %(old)s - n * interval '1 minute'
    + interval '20 minutes'
FROM generate_series(1, %(ended)s) n;
INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, published_at, retired_at)
SELECT b.sha256, b.kind, b.size_bytes, b.id, b.source_commit, b.executor_id, b.ended_at, b.ended_at + interval '1 day'
FROM (SELECT *, row_number() OVER (PARTITION BY kind ORDER BY ended_at DESC) AS r FROM hub.vm_image_build
  WHERE state = 'published') b WHERE b.r <= %(published)s;
UPDATE hub.vm_image SET retired_at = NULL WHERE sha256 IN (SELECT sha256 FROM (SELECT sha256,
  row_number() OVER (PARTITION BY kind ORDER BY published_at DESC, sha256 DESC) AS r FROM hub.vm_image) i
  WHERE i.r <= 2);
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, device_id,
  executor_id, placements, created_at, placed_at)
SELECT gen_random_uuid(), (ARRAY['golden', 'work'])[1 + n %% 2], substr(md5('open' || n) || md5('o' || n), 1, 40),
  CASE WHEN n <= 8 THEN %(task)s::uuid ELSE %(estate_task)s::uuid END, 4, 3600, 17179869184,
  CASE WHEN n <= 8 THEN 'placed' ELSE 'waiting' END,
  CASE WHEN n <= 8 THEN %(device)s::uuid END, CASE WHEN n <= 8 THEN %(executor)s::uuid END,
  CASE WHEN n <= 8 THEN 1 ELSE 0 END, %(now)s - interval '1 hour' + n * interval '1 second',
  CASE WHEN n <= 8 THEN %(now)s END
FROM generate_series(1, %(open)s) n;
INSERT INTO hub.launcher_report (device_id, received_at, measured_at, version, uptime_s, instances, images, capacity,
  health, running)
SELECT d.id, %(now)s, %(now)s, '1.0.0', 3600, '[]'::jsonb,
  (SELECT jsonb_agg(jsonb_build_object('sha256', sha256, 'size_bytes', size_bytes)) FROM (SELECT sha256, size_bytes
    FROM hub.vm_image WHERE retired_at IS NOT NULL ORDER BY retired_at DESC LIMIT 16) i),
  '{}'::jsonb, '{}'::jsonb, '[]'::jsonb
FROM hub.device d WHERE d.kind = 'platform'
  AND NOT EXISTS (SELECT 1 FROM hub.launcher_report r WHERE r.device_id = d.id)
"""
NEW_BUILD = """
INSERT INTO hub.vm_image_build (id, kind, source_commit, task_id, cpus, timeout_seconds, max_bytes, state, device_id,
  executor_id, placements, sha256, size_bytes, created_at, placed_at, ended_at)
VALUES (%(id)s, %(kind)s, %(commit)s, %(task)s, 4, 3600, 17179869184, %(state)s, %(device)s, %(executor)s,
  %(placements)s, %(sha256)s, %(size)s, %(now)s, %(placed_at)s, %(ended_at)s)
"""
NEW_IMAGE = """
INSERT INTO hub.vm_image (sha256, kind, size_bytes, build_id, source_commit, executor_id, published_at)
VALUES (%(sha256)s, 'golden', 4294967296, %(id)s, %(commit)s, %(executor)s, %(now)s)
"""


def _hex(prefix: str, number: int, width: int) -> str:
    return (prefix + f"{number:x}").rjust(width, "0")[-width:]


class Scene:
    """The seeded hub with the timer in place (module docstring)."""

    def __init__(self, bench: Bench, executor: Actor, estate_task: str) -> None:
        self.bench, self.executor, self.estate_task = bench, executor, estate_task
        self.timer = Timer(bench.hub.app.middleware_stack)
        bench.hub.app.middleware_stack = self.timer
        self.counter = 0

    def next(self) -> int:
        self.counter += 1
        return self.counter

    def insert(self, statement: str, **values: Any) -> None:
        with self.bench.hub.pool.connection() as connection, connection.transaction():
            connection.execute(statement, values)

    def build(self, state: str, *, task: str, device: str | None, executor: str | None, sha256: str | None) -> str:
        """A build of `state` outside the timer; its ID."""
        number, build_id = self.next(), uuid7()
        live = state in store.LIVE
        self.insert(
            NEW_BUILD,
            id=build_id,
            kind="golden",
            commit=_hex("b", number, 40),
            task=task,
            state=state,
            device=device,
            executor=executor,
            placements=1 if live or state == store.PUBLISHED else 0,
            sha256=sha256,
            size=SIZE if sha256 else None,
            now=self.bench.hub.clock(),
            placed_at=self.bench.hub.clock() if live or state == store.PUBLISHED else None,
            ended_at=self.bench.hub.clock() if state == store.PUBLISHED else None,
        )
        return build_id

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

    def placed(self) -> str:
        found = self.bench.rows(
            "SELECT id::text FROM hub.vm_image_build WHERE device_id = %s AND state = 'placed' ORDER BY created_at, id"
            " LIMIT 1",
            self.bench.device.id,
        )
        return str(found[0][0])

    def calls(self) -> dict[str, list[float]]:
        """Every call of the module docstring, by its name."""
        for kind in limits.PER_MINUTE:  # the routes are measured, not the rate limits of one client
            limits.PER_MINUTE[kind] = 10_000_000
        bench, ok = self.bench, self.ok
        device, executor = bench.device.id, bench.executor.id
        measured: dict[str, list[float]] = {}
        measured["GET /v1/device/images, the build device"] = self.measure(lambda: ok(bench.client.get(IMAGES)))
        measured["GET /v1/device/images, the executor"] = self.measure(lambda: ok(bench.executor_client.get(IMAGES)))
        build = self.placed()

        def back() -> None:
            with bench.hub.pool.connection() as connection:
                connection.execute(
                    "UPDATE hub.vm_image_build SET state = 'placed' WHERE id = %s AND state = 'started'", (build,)
                )

        def started() -> None:
            assert ok(bench.client.post(report_path(build), json={"event": "started"})) == {"state": "started"}

        measured["POST /v1/device/image-builds/{id}/report, the first started"] = self.measure(started, back)

        def repeated() -> None:
            assert ok(bench.client.post(report_path(build), json={"event": "started"})) == {"state": "started"}

        measured["POST /v1/device/image-builds/{id}/report, a repeated started"] = self.measure(repeated)

        def unknown() -> None:
            answer = bench.client.post(report_path(UNKNOWN), json={"event": "started"})
            assert answer.status_code == 404

        measured["POST /v1/device/image-builds/{id}/report, an unknown build (404)"] = self.measure(unknown)
        state: dict[str, str] = {}

        def fresh_started() -> None:
            state["build"] = self.build("started", task=str(bench.task), device=device, executor=executor, sha256=None)
            state["sha256"] = _hex("c", self.counter, 64)

        def built() -> None:
            body = {"event": "built", "sha256": state["sha256"], "size_bytes": SIZE}
            assert ok(bench.client.post(report_path(state["build"]), json=body)) == {"state": "built"}

        measured["POST /v1/device/image-builds/{id}/report, the first built"] = self.measure(built, fresh_started)

        def fresh_built() -> None:
            sha256 = _hex("d", self.next(), 64)
            state["build"] = self.build("built", task=str(bench.task), device=device, executor=executor, sha256=sha256)
            state["sha256"] = sha256

        def stored() -> None:
            body = {"event": "stored", "sha256": state["sha256"], "size_bytes": SIZE}
            answer = ok(bench.executor_client.post(report_path(state["build"]), json=body))
            assert answer == {"state": "published"}

        measured["POST /v1/device/image-builds/{id}/report, stored: one publication"] = self.measure(
            stored, fresh_built
        )

        def body() -> dict[str, Any]:
            return {"kind": "work", "source_commit": _hex("e", self.counter, 40), "task_id": str(bench.task)}

        def order() -> None:
            assert ok(bench.hub.root.post(BUILDS, json=body()))["result"] == "ordered"

        measured["POST /v1/platform/image-builds, a new order"] = self.measure(order, self.next)

        def again() -> None:
            assert ok(bench.hub.root.post(BUILDS, json=body()))["result"] == "exists"

        measured["POST /v1/platform/image-builds, a repeated order"] = self.measure(again)
        measured["GET /v1/platform/images"] = self.measure(lambda: ok(bench.hub.root.get(LISTING)))
        return measured

    def passes(self) -> tuple[dict[str, list[float]], int, int]:
        """`PASSES` passes of each transaction of the job, each timed around its transaction, with what is prepared
        before it outside the clock: one new published image for `run_pass` to retire, `PLACE_LIMIT` new waiting
        builds of the estate's workgroup for `place_pass` to place. The figures, the images retired and the builds
        placed."""
        hub, config = self.bench.hub, self.bench.hub.config
        found: dict[str, list[float]] = {"job images.loop, run_pass": [], "job images.loop, place_pass": []}
        retired = placed = 0
        for _ in range(PASSES):
            hub.clock.advance(1)
            sha256 = _hex("f", self.next(), 64)
            build = self.build(
                store.PUBLISHED, task=str(self.bench.task), device=None, executor=self.executor.id, sha256=sha256
            )
            self.insert(
                NEW_IMAGE,
                sha256=sha256,
                id=build,
                commit=_hex("f", self.counter, 40),
                executor=self.executor.id,
                now=hub.clock(),
            )
            for _ in range(store.PLACE_LIMIT):
                self.build(store.WAITING, task=self.estate_task, device=None, executor=None, sha256=None)
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                done = store.run_pass(
                    connection,
                    root_key=config.platform_root_key,
                    now=hub.clock(),
                    online_seconds=config.device_online_seconds,
                    launcher=True,
                )
            found["job images.loop, run_pass"].append(time.perf_counter() - started)
            retired += 0 if done is None else done.retired
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                count = store.place_pass(
                    connection,
                    root_key=config.platform_root_key,
                    now=hub.clock(),
                    online_seconds=config.device_online_seconds,
                )
            found["job images.loop, place_pass"].append(time.perf_counter() - started)
            placed += count or 0
        return found, retired, placed

    def statements(self) -> dict[str, list[float]]:
        """Every statement of `agent_hub.images.store` with its real parameters (`statement_figures`)."""
        pool, bench = self.bench.hub.pool, self.bench

        def connect() -> psycopg.Connection[Any]:
            return psycopg.connect(pool.conninfo, **(pool.kwargs or {}))

        build = self.placed()
        retired = [str(row[0]) for row in bench.rows(store._RETIRED, store.RETIRED_LISTED)]
        current = [str(row[0]) for row in bench.rows(store._CURRENT, "golden", store.KEPT)]
        device, executor = uuid.UUID(bench.device.id), uuid.UUID(bench.executor.id)
        now = bench.hub.clock()
        statements: dict[str, tuple[str, Any]] = {
            "open builds": (store._OPEN, (store.OPEN_LIMIT,)),
            "claim": (store._CLAIM, (build, "placed", 1)),
            "one build locked": (store._ONE_LOCKED, (build,)),
            "same kind and commit": (store._SAME, ("golden", "0" * 40)),
            "supersede": (store._SUPERSEDE, (now, "work", build)),
            "publish": (store._PUBLISH, ("e" * 64, "golden", SIZE, build, "0" * 40, executor, now)),
            "retire": (store._RETIRE, (now, current[-1:])),
            "builds on a device": (store._ON_DEVICE, (device, store.DEVICE_BUILDS)),
            "builds of an executor": (store._ON_EXECUTOR, (executor, store.DEVICE_BUILDS)),
            "newest builds": (store._NEWEST_BUILDS, (store.LIST_LIMIT,)),
            "current images of a kind": (store._CURRENT, ("golden", store.KEPT)),
            "retired images": (store._RETIRED, (store.RETIRED_LISTED,)),
            "newest images": (store._NEWEST_IMAGES, (store.LIST_LIMIT,)),
            "images to retire": (store._TO_RETIRE, ("golden", store.KEPT, store.OPEN_LIMIT)),
            "launchers holding retired images": (store._HOLDERS, (retired, store.DELETES_PER_PASS)),
        }
        return {name: statement_figures(connect, sql, values) for name, (sql, values) in statements.items()}


def _executor(world: World) -> Actor:
    """A certified central executor, online, that announced `central.images` and reported its archive channel."""
    desk = CentralDesk.build(world)
    executor: Actor = desk.fleet.platform_device()[0]
    post(desk, certificate(desk, executor))
    features(desk, executor, store.EXECUTOR_FEATURE)
    online(desk, executor)
    world.rows(
        "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, %s) RETURNING executor_id",
        executor.id,
        CHANNEL,
        world.hub.clock(),
    )
    return executor


def _seed(owner: psycopg.Connection[Any], bench: Bench, executor: Actor, desk: TaskDesk) -> tuple[str, float]:
    """The volume of the module docstring; the estate's task and the seconds the seed took."""
    started = time.perf_counter()
    estate_task, _session = _estate(desk, owner)
    now = bench.hub.clock()
    with owner.transaction():
        owner.execute(ELIGIBLE, {"feature": store.DEVICE_FEATURE, "wg": desk.wg})
        values = {
            "now": now,
            "old": now - timedelta(days=1),
            "task": bench.task,
            "estate_task": estate_task,
            "device": bench.device.id,
            "executor": executor.id,
            "ended": ENDED,
            "published": PUBLISHED,
            "open": OPEN,
        }
        for statement in SEED.split(";"):
            if statement.strip():
                owner.execute(statement, values)
    return estate_task, time.perf_counter() - started


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_every_route_statement_and_pass_of_the_images_stays_below_100_ms(
    bench: Bench,
    world: World,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for kind in limits.PER_MINUTE:  # restored after the test; `Scene.calls` raises them for the measured clients
        monkeypatch.setitem(limits.PER_MINUTE, kind, limits.PER_MINUTE[kind])
    executor = _executor(world)
    estate_task, seconds = _seed(owner, bench, executor, TaskDesk.build(world))
    print(f"seeded in {seconds:.1f} s")
    quiet(migrated_db, *SEEDED)
    scene = Scene(bench, executor, estate_task)
    calls = scene.calls()
    statements = scene.statements()
    passes, retired, placed = scene.passes()
    print(f"passes: {PASSES}, images retired {retired}, builds placed {placed}")
    for line in lines(calls) + lines(passes):
        print("ms max/p99/median", line)
    for line in statement_lines(statements):
        print("ms statement", line)
    assert retired >= PASSES, "every run_pass retires the image published before it"
    assert placed >= PASSES, "the placement passes place builds on the estate's devices"
    for found in (calls, passes, statements):
        slow = {name: values for name, values in over(found).items() if values}
        assert not slow, slow
