"""Live publishing of the hub (ADR-027 section 4: live publishing only through this module).

Areas call `publish(audience, frame, data)` after their transaction committed: `audience` names who receives the frame
(the browsers of an organization or of one user, every browser (`all` with the ID `ALL`, the community of ADR-069), or
one device), `frame` the SSE frame type of 03-api.md section 5 or the device hint type of section 6.2, `data` its JSON
body (identifiers, metadata and signed or encrypted items only, never plaintext content). `hint(device_id, type, body)`
is the shorthand for a device hint. A browser frame that belongs to one workgroup (task, session and operation rows,
workgroup metrics) reaches only browsers that may read that workgroup: the stream takes the workgroup from `wg_id=` or
from the row in `data` (`agent_hub.stream.sse`).

The default fan-out is `LIVE`: it hands every frame to the live services attached to it - one per running hub app
(`agent_hub.stream.service`), which delivers it to its own browsers and devices and, over the PostgreSQL bus, to every
other hub process (`agent_hub.stream.bus`). Without an attached service a frame is dropped: nobody is connected to this
process, and the hub never queues frames or hints (03-api.md section 6.2). The frames of events (`event` and the frames
of the watched kinds, `agent_hub.events.watched`) are announced by `agent_hub.events.notify` and reach every process
through the event channel `hub_events` (which the bus listens to), so the live services ignore them here. A live frame
of a platform browser travels as the internal reference `BROWSER_LIVE_REF` (`agent_hub.stream.browser`): every
process reads the frame from the database and sends it as `browser_live`. Tests install `MemoryPublisher` with
`set_publisher`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from uuid import UUID

AudienceKind = Literal["org", "user", "device", "all"]
ALL = UUID(int=0)
"""The ID of the audience `all` (every browser stream of every user; the community, ADR-069)."""
# 03-api.md section 5: every frame of GET /v1/stream; `hello` and `resync` are made by the stream itself.
BROWSER_FRAMES = frozenset(
    {
        "hello",
        "event",
        "browser_action",
        "browser_live",
        "task",
        "session",
        "operation",
        "log",
        "org",
        "wraps",
        "notification",
        "device_response",
        "metrics",
        "community",
        "attention",
        "attention_orgs",
        "repo_overview",
        "pulls",
        "pr_watch",
        "pr_links",
        "direct_message",
        "merge_constraints",
        "ci_waits",
        "platform_alerts",
        "platform_operations",
        "platform_ops_sources",
        "device_waiting",
        "org_models",
        "contents_removed",
        "resync",
    }
)
# An internal frame that is never sent to a browser: it ends the open streams of the keys in `data["key_ids"]` of the
# user (a revoked agent, an ended browser session; KOR-24), in every hub process.
CLOSE_KEYS = "close_keys"
# Key IDs per `close_keys` frame: 100 key IDs of about 40 characters keep the frame far below the bus limit
# (`agent_hub.stream.bus.NOTIFY_LIMIT`), so the other hub processes receive the keys, not only a resync.
CLOSE_KEYS_BATCH = 100
# An internal frame that is never sent to a browser: `{session_id, seq}` names the new latest live frame of a session's
# platform browser (`hub.browser_live`, KOR-44); every hub process reads it and sends `browser_live` to its streams.
BROWSER_LIVE_REF = "browser_live_ref"
# An internal frame that is never sent to a browser: a hub process that runs no job of the stored model lists names the
# rows a committed write concerns to the processes that do (`agent_hub.models.listnames`, ADR-5092). Its audience is
# `all`; its data holds IDs and access keys only.
LISTS_NAMED = "org_models_named"
TAKERS: dict[str, Callable[[Mapping[str, Any]], object]] = {}
"""Who takes the data of a frame one hub process sends to the other processes themselves (`LISTS_NAMED`), by frame:
the area that sends it enters itself when it is loaded. The live service calls it on the bus's listener thread for a
message of another process and never delivers such a frame to a stream (`agent_hub.stream.service`)."""
PUBLISHED_FRAMES = (BROWSER_FRAMES - {"hello", "resync", "browser_live"}) | {CLOSE_KEYS, BROWSER_LIVE_REF, LISTS_NAMED}
# 03-api.md section 6.2: every hint of GET /v1/device/ws; `hello` is sent by the socket itself.
DEVICE_HINTS = frozenset(
    {
        "hello",
        "reconcile",
        "session.start",
        "session.control",
        "session.orchestrator",
        "prompt",
        "events",
        "log",
        "wraps",
        "credentials",
        "request",
        "ping",
        "decertified",
        "browser",
        "github_events",
        "fix_order_now",  # ADR-1088 section 6: read GET /v1/device/fix-orders now
        "notice_now",  # ADR-1316 P4: read GET /v1/device/notices now
        "work.call",  # ML-18: join the calls stream of a placed work VM (agent_hub.workplace.stream)
    }
)
# An internal field of the `events` hint that is never sent to a device: `true` marks an event of a kind no device
# waits for a hint of (none of `agent_hub.events.notify.HINTED_KINDS`). The process that holds the device's socket
# removes it, sends the hint `{scope_id, scope_seq}` as before only to a runner that did not announce
# `agent_hub.device.features.SELF_PULL` (read from the socket) and drops it for the others (`agent_hub.stream.service`).
# The frame stays `events` on the bus, so a hub process of an earlier release decodes it and delivers the hint to every
# device as before.
UNCONSUMED = "unconsumed"
# An internal frame that is never sent to a device: the signature gate refused its connection (`key_revoked`), so its
# relayed streams end (`agent_hub.stream.service`). Such a device may have lost its access while it was away.
UNUSABLE = "unusable"
PUBLISHED_HINTS = (DEVICE_HINTS - {"hello"}) | {UNUSABLE}


@dataclass(frozen=True)
class Audience:
    """The receivers of a frame: the browsers of an organization, of a user or of everybody (`all`), or one device."""

    kind: AudienceKind
    id: UUID


@dataclass(frozen=True)
class Published:
    """One published frame; `wg_id` restricts a browser frame to readers of that workgroup."""

    audience: Audience
    frame: str
    data: Mapping[str, Any]
    wg_id: UUID | None = None


class Publisher(Protocol):
    """The fan-out behind `publish`."""

    def publish(self, item: Published) -> None: ...


def check(item: Published) -> None:
    """Refuse a frame type that the audience cannot receive (a programming error of the publishing area)."""
    if item.audience.kind not in ("org", "user", "device", "all"):
        raise ValueError("unknown audience kind")
    if item.audience.kind == "all" and (item.audience.id != ALL or item.wg_id is not None):
        raise ValueError("the audience all has the ID 0 and no workgroup restriction")
    allowed = PUBLISHED_HINTS if item.audience.kind == "device" else PUBLISHED_FRAMES
    if item.frame not in allowed:
        raise ValueError(f"{item.frame!r} is not a frame for a {item.audience.kind} audience")
    if item.audience.kind == "device" and (item.wg_id is not None or "type" in item.data):
        raise ValueError("a device hint has no workgroup restriction and no field `type` in its body")


class MemoryPublisher:
    """In-process fake: keeps every published frame in order (for tests)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[Published] = []

    def publish(self, item: Published) -> None:
        with self._lock:
            self._items.append(item)

    def items(self) -> list[Published]:
        with self._lock:
            return list(self._items)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


class LivePublisher:
    """The default fan-out: every attached live service receives every frame (module docstring)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sinks: tuple[Publisher, ...] = ()

    def attach(self, sink: Publisher) -> None:
        with self._lock:
            self._sinks = (*self._sinks, sink)

    def detach(self, sink: Publisher) -> None:
        with self._lock:
            self._sinks = tuple(item for item in self._sinks if item is not sink)

    def sinks(self) -> tuple[Publisher, ...]:
        return self._sinks

    def publish(self, item: Published) -> None:
        for sink in self._sinks:
            sink.publish(item)


LIVE = LivePublisher()
_state: dict[str, Publisher] = {"publisher": LIVE}


def set_publisher(publisher: Publisher) -> Publisher:
    """Install the fan-out; returns the previous one."""
    previous = _state["publisher"]
    _state["publisher"] = publisher
    return previous


def current_publisher() -> Publisher:
    """The installed fan-out."""
    return _state["publisher"]


def publish(audience: Audience, frame: str, data: Mapping[str, Any], *, wg_id: UUID | None = None) -> None:
    """Publish one frame to the audience (`ValueError` for a frame the audience cannot receive)."""
    item = Published(audience=audience, frame=frame, data=dict(data), wg_id=wg_id)
    check(item)
    _state["publisher"].publish(item)


def close_keys(user_id: UUID, key_ids: Sequence[str]) -> None:
    """End the open streams and screens of `user_id` signed with one of `key_ids` in every hub process (after the
    commit). The keys travel in frames of at most `CLOSE_KEYS_BATCH` keys, so every frame fits a bus notification with
    its keys."""
    keys = list(key_ids)
    for start in range(0, len(keys), CLOSE_KEYS_BATCH):
        publish(Audience("user", user_id), CLOSE_KEYS, {"key_ids": keys[start : start + CLOSE_KEYS_BATCH]})


def hint(device_id: UUID, hint_type: str, body: Mapping[str, Any] | None = None) -> None:
    """Publish the content-free hint `hint_type` (03-api.md section 6.2) to one device."""
    publish(Audience("device", device_id), hint_type, body or {})
