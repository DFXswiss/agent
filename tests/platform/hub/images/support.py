"""The scene of the images suite (ADR-2020 D-2020-8, ML-05): two platform devices with signed clients (one builds, one
keeps the images as the executor), the fixed task of the builds, and builds ordered and placed through
`agent_hub.images.store` (the job's placement needs a scheduler scene of its own; the suite places a build by setting
its row the way `store._place` does)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.images import store
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

IMAGES = "/v1/device/images"
BUILDS = "/v1/platform/image-builds"
LISTING = "/v1/platform/images"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
OTHER_COMMIT = "89abcdef0123456789abcdef0123456789abcdef"
SHA = "3f" * 32
OTHER_SHA = "a1" * 32
SIZE = 4 * 1024**3


def report_path(build_id: object) -> str:
    return f"/v1/device/image-builds/{build_id}/report"


@dataclass
class Bench:
    """Two platform devices of one hub, their signed clients and the fixed task of the builds."""

    hub: HubHarness
    world: World
    device: Actor
    executor: Actor
    client: SignedClient
    executor_client: SignedClient
    task: uuid.UUID

    @classmethod
    def build(cls, world: World, fleet: Fleet) -> Bench:
        device, executor = world.device("platform"), world.device("platform")
        task = uuid.UUID(uuid7())
        now = world.hub.clock()
        with world.hub.pool.connection() as connection, connection.transaction():
            org = uuid7()
            connection.execute(
                "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
                " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)",
                (task, org, org, org, now, now, now),
            )
        return cls(world.hub, world, device, executor, fleet.client(device), fleet.client(executor), task)

    @property
    def now(self) -> datetime:
        return self.hub.clock()

    def order(self, kind: str = "golden", commit: str = COMMIT, **sizes: Any) -> dict[str, Any]:
        with self.hub.pool.connection() as connection, connection.transaction():
            return store.order(
                connection,
                kind=kind,
                source_commit=commit,
                task_id=self.task,
                cpus=sizes.get("cpus"),
                timeout_seconds=sizes.get("timeout_seconds"),
                max_bytes=sizes.get("max_bytes"),
                now=self.now,
            )

    def place(self, build_id: str, device: Actor | None = None) -> None:
        """The row `store._place` writes for a placed build: the device, this bench's executor, one placement more."""
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "UPDATE hub.vm_image_build SET state = 'placed', reason = NULL, device_id = %s, executor_id = %s,"
                " placements = placements + 1, placed_at = %s WHERE id = %s",
                ((device or self.device).id, self.executor.id, self.now, build_id),
            )

    def publish(self, kind: str = "golden", commit: str = COMMIT, sha256: str = SHA) -> str:
        """Order, place, build and store one image through the routes; the build's ID."""
        build_id = str(self.order(kind, commit)["build"]["id"])
        self.place(build_id)
        self.client.post(report_path(build_id), json={"event": "built", "sha256": sha256, "size_bytes": SIZE})
        self.executor_client.post(report_path(build_id), json={"event": "stored", "sha256": sha256, "size_bytes": SIZE})
        return build_id

    def state(self, build_id: object) -> tuple[Any, ...]:
        return self.rows(
            "SELECT state, reason, device_id::text, placements FROM hub.vm_image_build WHERE id = %s", str(build_id)
        )[0]

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)
