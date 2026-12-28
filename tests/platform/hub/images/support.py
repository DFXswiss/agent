"""The scenes of the images suite (ADR-2020 D-2020-8, ML-05).

- `Bench`: a platform device that announced `vm.image_build` with its signed client that builds, a certified central
  executor that serves images (online, `central.images` announced, its archive channel reported) with its signed
  client, and the fixed task of the builds, for the reports, the order and the reads. Where a test is about a report,
  a publication or a read and not about the placement, `Bench.place` sets the placed row as the placement writes it;
  the placement itself is tested with `Placing`.
- `Placing`: the scheduler's real scene - the two devices of a workgroup (`tests/platform/hub/tasks/support.py`), online
  with room and measured disk figures (`MEASURED`), made platform devices of the class sold that announced
  `vm.image_build` - and a certified central executor, online, that announced `central.images` and reported its archive
  channel, so `store.run_pass`, `store.delete_pass`, `store.place_pass` and the job run as in production; doubles only
  at the outer boundary (the clock).

Every report names the build's attempt (`placements`); `Bench.report` and `Placing.report` read it from the row unless a
test names another one.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.images import jobs, store
from agent_hub.scheduler.diskroom import CONTAINER_FREE, CONTAINER_GROWTH
from tests.platform.hub.central.test_central import certificate, features, post
from tests.platform.hub.central.test_renewals import online
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.credentials.support import Desk as CentralDesk
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.tasks.support import CAPACITY
from tests.platform.hub.tasks.support import Desk as TaskDesk

IMAGES = "/v1/device/images"
BUILDS = "/v1/platform/image-builds"
LISTING = "/v1/platform/images"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER_COMMIT = "89abcdef0123456789abcdef0123456789abcdef"
SHA = "3f" * 32
OTHER_SHA = "a1" * 32
SIZE = 4 * 1024**3
CHANNEL = "https://executor.test:8443"
ZERO = "00000000-0000-0000-0000-000000000000"
"""The device before every other (the start of the rotation of `store._deletes`)."""
PLATFORM = (
    "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6',"
    " features = array_append(array_remove(coalesce(features, '{}'::text[]), %s), %s) WHERE id = ANY(%s::uuid[])"
)
"""Platform devices of the class sold that announced `vm.image_build` (the pattern of
`tests/platform/hub/capacity/test_run_placement_timing.py`)."""
BUILDER = (
    "UPDATE hub.device SET features = array_append(array_remove(coalesce(features, '{}'::text[]), %s), %s)"
    " WHERE id = %s"
)
"""The bench's build device announces `vm.image_build`: its read names the builds placed on it that have not started
only while it takes builds (`store.device_view`)."""
TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)"
)
HOST_FREE = CAPACITY["vm_memory_budget_mib"] - CAPACITY["vm_memory_used_mib"]
"""The RAM a build device of `Placing` reports free for a new VM (`memory_free_mib`, `Capacity.host_free_mib`): its
budget less what its VMs use, 56 GiB."""
MEASURED = {**CAPACITY, CONTAINER_FREE: 1024 * 1024, CONTAINER_GROWTH: 0, "memory_free_mib": HOST_FREE}
"""The capacity of a build device of `Placing`: the scheduler's test capacity with measured disk figures (a TiB free in
the container, no growth, DISK-MEASURED.md), which the placement of an image build requires, and the RAM it has free
for a new VM, which the placement weighs against the hub's bookings (`store._booking`, `room.has_room`)."""
CHANNEL_ROW = (
    "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, %s) RETURNING executor_id"
)


def report_path(build_id: object) -> str:
    return f"/v1/device/image-builds/{build_id}/report"


def body(event: str, placements: int = 1, **fields: Any) -> dict[str, Any]:
    """A report's body: its event, the attempt it is about and the fields of the event."""
    return {"event": event, "placements": placements, **fields}


def built(placements: int = 1, sha256: str = SHA, size: int = SIZE) -> dict[str, Any]:
    return body("built", placements, sha256=sha256, size_bytes=size)


def stored(placements: int = 1, sha256: str = SHA, size: int = SIZE) -> dict[str, Any]:
    return body("stored", placements, sha256=sha256, size_bytes=size)


def order(hub: HubHarness, task: uuid.UUID, kind: str = "golden", commit: str = COMMIT, **sizes: Any) -> dict[str, Any]:
    """`store.order` in a transaction of its own at the hub's clock."""
    with hub.pool.connection() as connection, connection.transaction():
        return store.order(
            connection,
            kind=kind,
            source_commit=commit,
            task_id=task,
            cpus=sizes.get("cpus"),
            timeout_seconds=sizes.get("timeout_seconds"),
            max_bytes=sizes.get("max_bytes"),
            now=hub.clock(),
        )


def verify(hub: HubHarness) -> list[uuid.UUID]:
    """The job's verification of the executors that keep images (`store.verify_executors`, the start of each pass),
    in a transaction of its own at the hub's clock: the requests read only its record (`hub.vm_image_executor`)."""
    with hub.pool.connection() as connection, connection.transaction():
        return store.verify_executors(connection, root_key=hub.config.platform_root_key, now=hub.clock())


def serving_executor(world: World) -> tuple[CentralDesk, Actor]:
    """A certified central executor, online, that announced `central.images` and reported its archive channel, as the
    job verified it (`verify`)."""
    central = CentralDesk.build(world)
    executor: Actor = central.fleet.platform_device()[0]
    post(central, certificate(central, executor))
    features(central, executor, store.EXECUTOR_FEATURE)
    online(central, executor)
    world.rows(CHANNEL_ROW, executor.id, CHANNEL, world.hub.clock())
    verify(world.hub)
    return central, executor


@dataclass
class Bench:
    """A build device and a serving executor of one hub, their signed clients and the fixed task of the builds."""

    hub: HubHarness
    world: World
    device: Actor
    executor: Actor
    client: SignedClient
    executor_client: SignedClient
    task: uuid.UUID
    central: CentralDesk

    @classmethod
    def build(cls, world: World, fleet: Fleet) -> Bench:
        device = world.device("platform")
        central, executor = serving_executor(world)
        task = uuid.UUID(uuid7())
        now = world.hub.clock()
        org = uuid7()
        with world.hub.pool.connection() as connection, connection.transaction():
            connection.execute(TASK, (task, org, org, org, now, now, now))
            connection.execute(BUILDER, (store.DEVICE_FEATURE, store.DEVICE_FEATURE, device.id))
        return cls(world.hub, world, device, executor, fleet.client(device), fleet.client(executor), task, central)

    @property
    def now(self) -> datetime:
        return self.hub.clock()

    def renew(self) -> None:
        """A fresh heartbeat of the executor at the hub's clock and the job's verification of it: it serves images
        whatever the clock did."""
        online(self.central, self.executor)
        verify(self.hub)

    def verify(self) -> None:
        """The job's verification of the executors (`verify`), for a test that changed one."""
        verify(self.hub)

    def order(self, kind: str = "golden", commit: str = COMMIT, **sizes: Any) -> dict[str, Any]:
        return order(self.hub, self.task, kind, commit, **sizes)

    def place(self, build_id: str, device: Actor | None = None) -> None:
        """The row the placement writes for a placed build (`store.place_pass`): the device, this bench's executor, one
        placement more - for the tests of reports, publications and reads; the placement is tested with `Placing`."""
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "UPDATE hub.vm_image_build SET state = 'placed', reason = NULL, device_id = %s, executor_id = %s,"
                " placements = placements + 1, placed_at = %s WHERE id = %s",
                ((device or self.device).id, self.executor.id, self.now, build_id),
            )

    def attempt(self, build_id: object) -> int:
        """The build's attempt as its row names it (`placements`)."""
        return int(self.state(build_id)[3])

    def report(
        self, build_id: object, event: str, *, executor: bool = False, placements: int | None = None, **fields: Any
    ) -> Any:
        """The report of the build's device (or, with `executor`, of the serving executor) of the build's attempt (or of
        `placements`); the response."""
        if executor:
            self.renew()
        attempt = self.attempt(build_id) if placements is None else placements
        client = self.executor_client if executor else self.client
        return client.post(report_path(build_id), json=body(event, attempt, **fields))

    def built(self, build_id: str, sha256: str = SHA) -> dict[str, Any]:
        return dict(self.report(build_id, "built", sha256=sha256, size_bytes=SIZE).json())

    def stored(self, build_id: str, sha256: str = SHA) -> dict[str, Any]:
        return dict(self.report(build_id, "stored", executor=True, sha256=sha256, size_bytes=SIZE).json())

    def publish(self, kind: str = "golden", commit: str = COMMIT, sha256: str = SHA) -> str:
        """Order, place, build and store one image through the routes; the build's ID."""
        build_id = str(self.order(kind, commit)["build"]["id"])
        self.place(build_id)
        self.built(build_id, sha256)
        self.stored(build_id, sha256)
        return build_id

    def state(self, build_id: object) -> tuple[Any, ...]:
        return self.rows(
            "SELECT state, reason, device_id::text, placements FROM hub.vm_image_build WHERE id = %s", str(build_id)
        )[0]

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)


@dataclass
class Placing:
    """The scheduler's real scene of the module docstring: two eligible build devices of one workgroup, a task of it and
    a certified central executor that serves images."""

    hub: HubHarness
    world: World
    desk: TaskDesk
    central: CentralDesk
    executor: Actor
    devices: tuple[Actor, Actor]
    task: uuid.UUID

    @classmethod
    def build(cls, world: World) -> Placing:
        hub, desk = world.hub, TaskDesk(org_device_scene(world))  # as test_run_placement_timing.py builds it
        devices = (desk.scene.device, desk.scene.other_device)
        for device in devices:
            desk.online(device, MEASURED)
        task = uuid.UUID(uuid7())
        now = hub.clock()
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(PLATFORM, (store.DEVICE_FEATURE, store.DEVICE_FEATURE, [d.id for d in devices]))
            connection.execute(TASK, (task, desk.org, desk.wg, desk.org, now, now, now))
        central, executor = serving_executor(world)
        return cls(hub, world, desk, central, executor, devices, task)

    def renew(self) -> None:
        """Fresh heartbeats of the build devices and the executor at the hub's clock, and the job's verification of the
        executors."""
        for device in self.devices:
            self.desk.online(device, MEASURED)
        online(self.central, self.executor)
        verify(self.hub)

    def order(self, kind: str = "golden", commit: str = COMMIT, **sizes: Any) -> dict[str, Any]:
        return order(self.hub, self.task, kind, commit, **sizes)

    def client(self, actor: Actor) -> SignedClient:
        return self.central.fleet.client(actor)

    def place(self) -> int | None:
        """The placement of a pass after the job's verification of the executors, which comes first in every pass."""
        verify(self.hub)
        return jobs.place(self.hub.pool, self.hub.clock, self.hub.config.device_online_seconds)

    def run(self, *, launcher: bool = True) -> store.Pass | None:
        """The transactions of a pass before its placement, as the job runs them: `store.run_pass`, then, with
        `launcher` (the switch `vm_launcher` on), `store.delete_pass`."""
        with self.hub.pool.connection() as connection, connection.transaction():
            done = store.run_pass(
                connection,
                root_key=self.hub.config.platform_root_key,
                now=self.hub.clock(),
                online_seconds=self.hub.config.device_online_seconds,
            )
        if done is not None and launcher:
            deletes = self.delete()
            assert deletes is not None  # no other pass runs
            done.deletes = deletes
        return done

    def delete(self) -> int | None:
        """`store.delete_pass` in a transaction of its own at the hub's clock."""
        with self.hub.pool.connection() as connection, connection.transaction():
            return store.delete_pass(connection, now=self.hub.clock())

    def job(self) -> store.Pass | None:
        return jobs.loop(SimpleNamespace(config=self.hub.config, pool=self.hub.pool, clock=self.hub.clock))

    def start_image(self, kind: str = "golden") -> dict[str, Any] | None:
        """The image of a start order after the job's verification of the executors (`verify`)."""
        verify(self.hub)
        with self.hub.pool.connection() as connection:
            return store.start_image(
                connection, kind, now=self.hub.clock(), online_seconds=self.hub.config.device_online_seconds
            )

    def row(self, build_id: object) -> tuple[Any, ...]:
        return self.world.rows(
            "SELECT state, reason, device_id::text, executor_id::text, placements FROM hub.vm_image_build"
            " WHERE id = %s",
            str(build_id),
        )[0]

    def device_of(self, build_id: object) -> Actor:
        """The build device the placement chose for the build."""
        return next(actor for actor in self.devices if actor.id == self.row(build_id)[2])

    def report(self, actor: Actor, build_id: object, event: str, **fields: Any) -> Any:
        """The report of `actor` of the build's attempt as its row names it; the response."""
        attempt = int(self.row(build_id)[4])
        return self.client(actor).post(report_path(build_id), json=body(event, attempt, **fields))

    def publish(self, commit: str = COMMIT, sha256: str = SHA) -> str:
        """Order, place through the job's placement, build and store one image through the routes; the build's ID."""
        build_id = str(self.order(commit=commit)["build"]["id"])
        assert self.place() == 1
        device = self.device_of(build_id)
        assert self.report(device, build_id, "built", sha256=sha256, size_bytes=SIZE).json() == {"state": "built"}
        self.renew()
        answer = self.report(self.executor, build_id, "stored", sha256=sha256, size_bytes=SIZE).json()
        assert answer == {"state": "published"}
        return build_id
