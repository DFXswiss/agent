"""The scene of the launcher suite (ADR-2020 section 4, ML-03): two platform devices with signed clients, orders queued
through `agent_hub.launcher.orders.enqueue` (the producers' function; no route queues an order) and report bodies."""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.launcher import orders
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

ORDERS = "/v1/device/launcher/orders"
REPORT = "/v1/device/launcher/report"
SHA = "ab" * 32
BOOT = "I2Nsb3VkLWNvbmZpZwo"
"""b64u of the boot data `#cloud-config` and a line feed."""


def result_path(order_id: object) -> str:
    return f"{ORDERS}/{order_id}/result"


def start_params(vm: str = "vm-0a1b2c3d", boot: str = BOOT) -> dict[str, Any]:
    return {
        "vm_id": vm,
        "image": {"sha256": SHA, "size_bytes": 4294967296},
        "cpus": 1,
        "memory_mib": 2048,
        "disk_gib": 15,
        "network": "platform",
        "boot": boot,
    }


def done() -> dict[str, Any]:
    return {"schema": "launcher-result/v1", "outcome": "done", "fault": None, "tail": None}


def failed(fault: str = "limactl", tail: str | None = "FATA[0000] instance already exists") -> dict[str, Any]:
    return {"schema": "launcher-result/v1", "outcome": "failed", "fault": fault, "tail": tail}


REPORT_BODY: dict[str, Any] = {
    "schema": "launcher-report/v1",
    "version": "1.0.0",
    "uptime_s": 3600,
    "measured_at": "2026-11-21T12:00:00.000Z",
    "instances": [{"vm_id": "vm-0a1b2c3d", "state": "Running"}],
    "images": [{"sha256": SHA, "size_bytes": 4294967296}],
    "capacity": {
        "cpu_cores": 10,
        "memory_mib": 32768,
        "cpu_use_pct": 42,
        "memory_use_pct": 61,
        "load_milli": 3250,
        "disk_container_size_mib": 950000,
        "disk_container_free_mib": 400000,
        "disk_container_growth_mib": 120000,
        "vm_disks": [{"vm_id": "vm-0a1b2c3d", "allocated_mib": 8192}],
    },
    "health": {
        "rss_mib": 12,
        "threads": 9,
        "open_files": 14,
        "processes": 3,
        "spawns_running": 0,
        "spawns_last_minute": 4,
        "spawn_refusals": 0,
        "deadlines": 0,
        "watchdog_snapshots": 0,
    },
    "running": [],
    "evidence": None,
}
EVIDENCE: dict[str, Any] = {
    "taken_at": "2026-11-21T11:59:30.000Z",
    "trigger": "deadline",
    "process_count": 412,
    "omitted": 411,
    "processes": [
        {"pid": 812, "ppid": 1, "uid": 501, "euid": 501, "started_at": "2026-11-21T11:00:00.000Z", "command": "limactl"}
    ],
    "per_user": [{"id": 501, "count": 112}],
    "per_parent": [{"id": 1, "count": 380}],
    "files_open": 5120,
    "files_ceiling": 245760,
    "procs_ceiling": 8000,
    "procs_ceiling_per_uid": 5333,
}


def report(**changes: Any) -> dict[str, Any]:
    body = copy.deepcopy(REPORT_BODY)
    body.update(changes)
    return body


@dataclass
class Bench:
    """Two platform devices of one hub and their signed clients."""

    hub: HubHarness
    world: World
    device: Actor
    other: Actor
    client: SignedClient
    other_client: SignedClient

    @classmethod
    def build(cls, world: World, fleet: Fleet) -> Bench:
        device, other = world.device("platform"), world.device("platform")
        return cls(world.hub, world, device, other, fleet.client(device), fleet.client(other))

    def enqueue(
        self,
        kind: str = "stop",
        params: dict[str, Any] | None = None,
        *,
        device: Actor | None = None,
        order_id: str | None = None,
        ttl: timedelta = orders.ORDER_TTL,
    ) -> orders.Order:
        found = params if params is not None else ({"vm_id": "vm-0a1b2c3d"} if kind != "start" else start_params())
        with self.hub.pool.connection() as connection, connection.transaction():
            return orders.enqueue(
                connection,
                uuid.UUID((device or self.device).id),
                kind,
                found,
                now=self.hub.clock(),
                order_id=uuid.UUID(order_id or uuid7()),
                ttl=ttl,
            )

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)

    def audits(self, order_id: object) -> list[tuple[Any, ...]]:
        """`(actor_kind, event, fault)` of the order's audit rows in their order."""
        return self.rows(
            "SELECT actor_kind, detail->>'event', detail->>'fault' FROM hub.audit"
            " WHERE action = 'device.launcher_order' AND target_id = %s ORDER BY seq",
            str(order_id),
        )
