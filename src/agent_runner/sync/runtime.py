"""The sync objects of one daemon (05-runner.md section 2.3).

`runtime(context)` builds them once per daemon context and keeps them on the context as `sync_runtime`, so the
`sync` and `ws` tasks, the shutdown hook, the hint handlers and other areas share one hub client, one pusher (with
its lock and wake event) and one WebSocket client. Other areas write outbox items with
`runtime(context).enqueue(conn, item_kind, body)` inside their own transaction.

The hub URL and the pinned hub key come from `device.json` (the key pinned at enrollment belongs to that hub); the
storage key is derived from the device's Ed25519 seed (`crypto.storage.storage_key`). A device that is not enrolled
has no runtime (None): the sync tasks then end at once.

Tests may set `sync_options` on the context (`SyncOptions`) to inject the HTTP transport, the wall clock, the jitter
source, the WebSocket connector, the discovery package, the sealer, the hardware name (`agent_runner.hardware`) and
settings of the hub client (`client_settings`).

The self-healing of the hub client (`sync.http`, c92f3ca0) reports here (`report_event`): a rebuilt lane as the fact
line `runner.alert hub_client_rebuilt lane=<lane> failures=<n> seconds=<s> cause=<class>` and the outbox audit
`runner.alert` `{alert: "hub_client_rebuilt", value: <failures>}` with target `hub_client`/`<lane>` (the hub is
reachable again, so the audit arrives); a probe that failed too as `runner.sync hub_probe_failed lane=<lane>
failures=<n> seconds=<s> cause=<class>` (the hub or the network is the fault; nothing is rebuilt and nothing audited).
"""

from __future__ import annotations

import asyncio
import functools
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from psycopg import AsyncConnection

from agent_runner import hardware, registry
from agent_runner.crypto.storage import storage_key
from agent_runner.encoding import b64u_decode
from agent_runner.httpshare import SharedTransport
from agent_runner.sync import confirm, extensions, outbox, resync, starts
from agent_runner.sync.backoff import Backoff
from agent_runner.sync.http import HubClient, HubEvent, LaneStats
from agent_runner.sync.push import Pusher
from agent_runner.sync.seal import Sealer, StoreSealer
from agent_runner.sync.ws import RENEWAL_FEATURES, RENEWAL_HEADER, Connector, WsClient, websocket_connect

ATTRIBUTE = "sync_runtime"
REBUILT_ALERT = "hub_client_rebuilt"


@dataclass
class SyncOptions:
    transport: httpx.AsyncBaseTransport | None = None
    wall: Callable[[], float] = time.time
    random: Callable[[], float] = random.random
    connect: Connector = websocket_connect
    sealer: Sealer | None = None
    package: str | None = None
    pusher_settings: Mapping[str, Any] = field(default_factory=dict)
    device_name: Callable[[], str | None] = hardware.suggestion
    host_name: Callable[[], str | None] = hardware.this_host_name
    """The device's own name for the header `Agent-Host-Name` (ADR-3033)."""
    client_settings: Mapping[str, Any] = field(default_factory=dict)
    """Settings of the hub client (`HubClient`: deadlines, the thresholds of its self-healing, its clock)."""


@dataclass
class SyncRuntime:
    client: HubClient
    pusher: Pusher
    ws: WsClient
    storage_key: bytes
    wall: Callable[[], float]
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    """Set once this device acts no more (`assignments.tasks`, after the teardown of a revocation): the tasks `sync`
    and `ws` end, because the hub refuses every push and every connection of its key for good (`sync.tasks`)."""

    async def enqueue(self, conn: AsyncConnection[Any], item_kind: str, body: Mapping[str, object]) -> int:
        """Append an outbox item in the caller's transaction (`outbox.enqueue`; 0 when it joined a scope queue)."""
        return await outbox.enqueue(conn, self.storage_key, item_kind, body)

    @property
    def transition_resets(self) -> bool:
        """Whether the hub of the last device state takes null for `model_id` and `agent_version` of a
        `session_transition` as "none any more" (`take`); an older hub refuses the transition."""
        return self.pusher.transition_resets

    def take(self, desired: Mapping[str, Any]) -> None:
        """Keep what the hub of this device state says it takes from the outbox (`resync.RESETS`, `confirm.AHEAD`,
        `starts.AHEAD`)."""
        self.pusher.transition_resets = desired.get(resync.RESETS) is True
        self.pusher.starts_ahead = desired.get(confirm.AHEAD) is True
        self.pusher.starts.take(desired.get(starts.AHEAD) is True, starts.unfinished(desired))

    async def close(self) -> None:
        await self.client.aclose()


async def report_event(context: Any, key: bytes, event: HubEvent) -> None:
    """The fact line of a self-healing step of the hub client and, for a rebuilt lane, its audit (module docstring).
    The line is written first: a store that cannot take the audit leaves it and the line
    `runner.alert hub_client_rebuilt_unrecorded error=<class>`."""
    facts = f"lane={event.lane} failures={event.failures} seconds={event.seconds:.0f} cause={event.cause}"
    if event.kind != "rebuilt":
        context.log.write(f"runner.sync hub_probe_failed {facts}\n")
        context.log.flush()
        return
    context.log.write(f"runner.alert {REBUILT_ALERT} {facts}\n")
    context.log.flush()
    alert = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "hub_client",
        "target_id": event.lane,
        "detail": {"alert": REBUILT_ALERT, "value": event.failures},
    }
    try:
        async with context.pool.connection() as conn, conn.transaction():
            await outbox.enqueue(conn, key, "audit", alert)
    except Exception as exc:
        context.log.write(f"runner.alert {REBUILT_ALERT}_unrecorded error={type(exc).__name__}\n")
        context.log.flush()


def hub_lanes(context: Any) -> tuple[LaneStats, ...]:
    """The figures of the hub client's lanes (`HubClient.stats`); none while the device has no hub client."""
    built = vars(context).get(ATTRIBUTE)
    client = getattr(built, "client", None)
    return client.stats() if isinstance(client, HubClient) else ()


def _client(
    context: Any,
    options: SyncOptions,
    transport: httpx.AsyncBaseTransport | None,
    on_event: Callable[[HubEvent], Awaitable[None]] | None = None,
) -> HubClient:
    identity = context.identity
    client = HubClient(
        hub_url=identity.device.hub_url,
        key_id=identity.device.key_id,
        signing_key=identity.keys.signing_key(),
        hub_key=b64u_decode(identity.device.hub_key),
        transport=transport,
        wall=options.wall,
        on_event=on_event,
        **dict(options.client_settings),
    )
    client.unsigned_headers[RENEWAL_HEADER] = ",".join(RENEWAL_FEATURES)
    return client


def own_client(context: Any) -> HubClient | None:
    """A hub client for a reader with an event loop of its own (`ci.beside`), made and closed in that loop: the
    connections of `runtime(context).client` belong to the main loop. It heals itself like that one and reports
    nothing, since a report needs the main loop's store. None while the device is not enrolled."""
    if getattr(context, "identity", None) is None:
        return None
    options = _options(context)
    return _client(context, options, None if options.transport is None else SharedTransport(options.transport))


def build(context: Any, options: SyncOptions) -> SyncRuntime:
    identity = context.identity
    host = context.host
    package: str = options.package or host.package
    key = storage_key(identity.keys.sig)
    signing_key = identity.keys.signing_key()
    client = _client(context, options, options.transport, functools.partial(report_event, context, key))
    sealer = options.sealer or StoreSealer(
        storage_key=key, device_id=identity.device.device_id, signing_key=signing_key
    )
    pusher = Pusher(
        pool=context.pool,
        client=client,
        storage_key=key,
        sealer=sealer,
        log=context.log,
        clock=host.clock,
        sleep=host.sleep,
        backoff=Backoff(random=options.random),
        wall=options.wall,
        **dict(options.pusher_settings),
    )
    ws = WsClient(
        context=context,
        signer=client.signer,
        ws_base_url=client.origin.ws_base_url,
        handlers=registry.hint_handlers(package),
        hooks=extensions.connect_hooks(package),
        sections=extensions.heartbeat_sections(package),
        pusher=pusher,
        log=context.log,
        clock=host.clock,
        sleep=host.sleep,
        backoff=Backoff(random=options.random),
        connect=options.connect,
        device_name=options.device_name,
        host_name=options.host_name,
    )
    return SyncRuntime(client=client, pusher=pusher, ws=ws, storage_key=key, wall=options.wall)


def _options(context: Any) -> SyncOptions:
    options = getattr(context, "sync_options", None)
    return options if isinstance(options, SyncOptions) else SyncOptions()


def runtime(context: Any) -> SyncRuntime | None:
    """The sync runtime of `context`, built on first use; None while the device is not enrolled."""
    existing = getattr(context, ATTRIBUTE, None)
    if isinstance(existing, SyncRuntime):
        return existing
    if context.identity is None:
        return None
    built = build(context, _options(context))
    setattr(context, ATTRIBUTE, built)
    return built
