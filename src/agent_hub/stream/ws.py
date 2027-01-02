"""The device WebSocket `GET /v1/device/ws` (03-api.md section 6.2, ADR-013).

The upgrade request is signed by the device key (`agent-request-v1` over an empty body) and passes the request
pipeline like every signed request; an unknown or refused key (`key_revoked` for a decertified or removed device)
closes the handshake with 1008 before it is accepted. The device must be `active` (`agent_hub.stream.presence`).

**From the hub**: `hello {hub_time}` right after the upgrade, then the content-free hints published for this device
(`agent_hub.stream.publish`; a hint is `{"type": <hint>, ...identifiers}`). The device always fetches the data by a
signed HTTP request. Hints wait in a per-socket buffer of `HINT_BUFFER`; on overflow the buffer is replaced by one
`reconcile` (the device then pulls its whole state). After `decertified` the socket is closed (1008). Hints are never
queued for a device that is not connected.

**From the device**: `heartbeat {capacity, sessions, vms}` every 15 s, and the frames `run.*` of a placed run's
stream (`agent_hub.runplace.stream`, ADR-1776: handed to the other end's socket, which sends them after its waiting
hints, one frame of each end in turn); any other frame, a binary frame or a frame over `MAX_FRAME_BYTES`
closes the socket with 1008/1003/1009. Each heartbeat refreshes `device_presence` and
`device.capacity`, and one that carries a load measurement adds a row to `device_load` and sets the device's load
score (ADR-819, `agent_hub.stream.presence.heartbeat`). What it names of the sessions is kept in
`device_presence.reported_states` for the watchdog alone (`agent_hub.failover.watchdog`); the VM list is checked but
not stored. `sessions` null says that the device could not read them: such a frame says nothing of any session, also not
that the device has it no more. The session and VM states the hub shows and acts on reach it through the outbox. A
socket without a
heartbeat for
`AGENT_HUB_DEVICE_ONLINE_SECONDS` is closed (1008): the device is offline. A newer socket of the same
device replaces an older one (closed with 1008 in this process; in another process its next heartbeat finds the presence
row taken over and closes it).

Close codes: 1008 policy (refused, superseded, decertified, removed, missing heartbeat, invalid frame), 1003 binary
frame, 1009 frame too large, 1011 internal failure (logged), 1012 hub shutting down.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID

from starlette.websockets import WebSocket, WebSocketDisconnect

from agent_hub.scheduler.core import LOAD_FULL_PCT, LOAD_KEYS, measurement
from agent_hub.stream.backlog import Backlog

LOG = logging.getLogger("agent_hub.stream")
BEATS = "heartbeat"
"""The key of a socket's heartbeats in its backlog."""
HINT_BUFFER = 256
MAX_FRAME_BYTES = 64 * 1024
REFUSAL_BUFFER = 256
"""The most refusals of ends (`run.closed` of an end that never joined) that wait on one socket. The frames of an end
that joined wait in its own lane, whose bound `agent_hub.runplace.stream` keeps (`LANE_FRAMES`)."""
RUN_FRAME = '{"type":"run.'
"""The start of every frame of a placed run's stream (the device's side writes its frames compactly, type first)."""
MAX_SAFE_INTEGER = 2**53 - 1
POLICY = 1008
UNSUPPORTED = 1003
TOO_LARGE = 1009
INTERNAL = 1011
RESTART = 1012
CAPACITY_KEYS = frozenset({"vm_memory_budget_mib", "vm_memory_used_mib", "pool_ready"})
OPTIONAL_CAPACITY_KEYS = frozenset(
    {
        "cpus",
        "memory_total_mib",
        "disk_free_mib",
        "vms_running",
        "sessions_active",
        "work_vms_running",
        "macs_total",
        "macs_free",
        "macs_assigned",
        "macs_erasing",
        "memory_free_mib",
        "memory_measured_free_mib",
        "memory_promised_mib",
        "memory_promise_max_mib",
        "memory_queued_mib",
        "vms_queued",
        "workvm_disk_room_mib",
        "workvm_disk_reclaim_mib",
        "workvm_disk_pool_mib",
        "workvm_disk_max_mib",
        "workvm_disk_base_mib",
        "disk_container_free_mib",
        "disk_container_growth_mib",
        "disk_container_size_mib",
        "disk_container_starting_mib",
        "disk_work_free_mib",
        "disk_work_growth_mib",
        "vm_pool_cpus",
        "disk_measured_s",
        *LOAD_KEYS,
    }
)
"""Counters and settings a runner may add to its capacity (ADR-075 section 2; the dedicated Macs of ADR-325; the
inputs of the capacity warning, contracts/changes/CAPACITY-STATE.md; the load measurement of ADR-819,
contracts/changes/E-71.md; the disk figures of a work start, contracts/changes/WORK-DISK.md; the container's size of
the free figure, contracts/changes/FREE-FIGURE.md; the disk of the VMs being started, which a runner sends only to a hub
whose device state names `refusal_reports`, contracts/changes/VM-REFUSAL.md)."""
DROPPED_CAPACITY_KEYS = frozenset(
    {
        "cpu_load_pct",
        "cpu_load_max_pct",
        "disk_container_expected_mib",
        "disk_work_expected_mib",
        "vm_slots_total",
        "vm_slots_free",
        "sessions_per_vm",
        "vms_max",
    }
)
"""Counters the hub accepts and drops: they are checked as counters, then neither stored nor served nor read.

The two counters of DEVICE-CPU (the load average per core and the admission's bound) are sent by a runner of the
release before ADR-819: for the one roll-out step of ADR-819 section 9 such a device stays connected. They leave this
set and the contract once every device reports a load measurement.

The two expected disk figures were sent by a runner of 2026-12-26 only and decide nothing
(contracts/changes/DISK-FREE.md): a device that runs it stays connected.

The four counts of VMs and sessions are sent by a runner before contracts/changes/VM-SLOTS.md: a device's capacity is
its RAM, CPU and disk, never a number of VMs. They leave this set and the contract once no device sends them."""

SESSION_STATES = frozenset(
    {
        "requested",
        "vm_assigning",
        "vm_ready",
        "sandbox_ready",
        "agent_starting",
        "prompt_delivering",
        "working",
        "idle",
        "suspended",
        "resuming",
        "stopping",
        "stopped",
        "failed",
    }
)
VM_STATES = frozenset({"pool", "assigning", "running", "stopping", "stopped", "deleted"})
MAX_LIST_ITEMS = 1000
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_VM_ID_RE = re.compile(r"vm-[0-9a-f]{8}")


class FrameInvalid(ValueError):
    """A frame from the device breaks contracts/ws/device/heartbeat.json."""


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_SAFE_INTEGER:
        raise FrameInvalid("count")
    return value


def _items(value: object, keys: tuple[str, str], pattern: re.Pattern[str], states: frozenset[str]) -> None:
    if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
        raise FrameInvalid("list")
    for item in value:
        if not isinstance(item, dict) or set(item) != set(keys):
            raise FrameInvalid("list item")
        ident, state = item[keys[0]], item[keys[1]]
        if not isinstance(ident, str) or pattern.fullmatch(ident) is None or state not in states:
            raise FrameInvalid("list item")


def parse_heartbeat(text: str) -> dict[str, Any]:
    """The capacity of a heartbeat frame (`read_heartbeat`)."""
    return read_heartbeat(text)[0]


def read_heartbeat(text: str) -> tuple[dict[str, Any], dict[str, str] | None]:
    """The capacity of a heartbeat frame and the state of each session it names, by session ID, or None when the device
    could not read its sessions (`FrameInvalid` for anything else). The capacity: the three counters,
    optionally the further counters and settings of ADR-075 section 2 and the load measurement of ADR-819 -
    `cpu_use_pct` and `memory_use_pct`, whole percentages from 0 to `LOAD_FULL_PCT`, both or neither. The counters of
    `DROPPED_CAPACITY_KEYS` are accepted and left out of the result."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise FrameInvalid("json") from error
    if not isinstance(data, dict) or data.get("type") != "heartbeat":
        raise FrameInvalid("type")
    if set(data) != {"type", "capacity", "sessions", "vms"}:
        raise FrameInvalid("fields")
    capacity = data["capacity"]
    known = CAPACITY_KEYS | OPTIONAL_CAPACITY_KEYS | DROPPED_CAPACITY_KEYS
    if not isinstance(capacity, dict) or not CAPACITY_KEYS <= set(capacity) <= known:
        raise FrameInvalid("capacity")
    checked: dict[str, Any] = {key: _count(value) for key, value in capacity.items()}
    counts = {key: value for key, value in checked.items() if key not in DROPPED_CAPACITY_KEYS}
    figures = [counts[key] for key in LOAD_KEYS if key in counts]
    if len(figures) == 1 or any(value > LOAD_FULL_PCT for value in figures):
        raise FrameInvalid("load")
    _items(data["vms"], ("vm_id", "state"), _VM_ID_RE, VM_STATES)
    if data["sessions"] is None:
        return counts, None
    _items(data["sessions"], ("session_id", "state"), _UUID_RE, SESSION_STATES)
    return counts, {item["session_id"]: item["state"] for item in data["sessions"]}


def hint_text(hint_type: str, body: Mapping[str, Any]) -> str:
    """The JSON frame of a hint."""
    return json.dumps({"type": hint_type, **body}, separators=(",", ":"))


@dataclass(eq=False)
class DeviceSocket:
    """One accepted device socket: its identity, its connection time (the presence row it owns) and its hints."""

    device_id: UUID
    websocket: WebSocket
    connected_at: datetime
    buffer: int = HINT_BUFFER
    close_code: int | None = None
    self_pull: bool = False
    """The device announced `agent_hub.device.features.SELF_PULL` on this connection, kept in memory so a hint's
    delivery reads no statement (`UNCONSUMED`, `agent_hub.stream.publish`)."""
    run_relay: bool = False
    """The device announced `agent_hub.device.features.RUN_RELAY` on this connection (`agent_hub.relay.paths`)."""
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    """The hub's clock, read once for each heartbeat when it arrives."""
    wrote_rows: bool = False
    """A frame of this socket wrote audit rows since it last waited for room (`agent_hub.stream.backlog.Rows.room`)."""
    _hints: deque[str] = field(default_factory=deque)
    _refusals: deque[str] = field(default_factory=deque)
    _lanes: deque[deque[str]] = field(default_factory=deque)
    """The lanes with waiting stream frames, the next one to send from first. One its owner emptied is passed over, and
    goes at the latest when the next lane is added, so a device that reads nothing gathers none."""
    _wake: asyncio.Event = field(default_factory=asyncio.Event)

    def takes_data(self) -> bool:
        """Whether `offer_data` would queue a frame without a lane now."""
        return self.close_code is None and len(self._refusals) < REFUSAL_BUFFER

    def offer_data(self, text: str, lane: deque[str] | None = None) -> bool:
        """Queue a frame of a placed run's stream (`agent_hub.runplace.stream`; event-loop thread) in the lane of its
        end, which bounds and may empty it, or without one as a refusal. False when the socket is closing or
        `REFUSAL_BUFFER` refusals wait."""
        if self.close_code is not None or (lane is None and not self.takes_data()):
            return False
        chosen = self._refusals if lane is None else lane
        chosen.append(text)
        if not any(item is chosen for item in self._lanes):
            self._lanes = deque(item for item in self._lanes if item)
            self._lanes.append(chosen)
        self._wake.set()
        return True

    def drop_refusals(self, start: str) -> None:
        """Drop the waiting refusals that begin with `start` (`agent_hub.runplace.stream`; event-loop thread)."""
        kept = [text for text in self._refusals if not text.startswith(start)]
        if len(kept) < len(self._refusals):
            self._refusals.clear()  # the same deque: it may stand in `_lanes`
            self._refusals.extend(kept)

    def offer(self, hint_type: str, body: Mapping[str, Any]) -> None:
        """Queue a hint (event-loop thread); an overflow leaves one `reconcile`; `decertified` ends the socket."""
        if self.close_code is not None:
            return
        if len(self._hints) >= self.buffer:
            self._hints.clear()
            self._hints.append(hint_text("reconcile", {}))
        self._hints.append(hint_text(hint_type, body))
        if hint_type == "decertified":
            self.close_code = POLICY
        self._wake.set()

    def close(self, code: int) -> None:
        """End the socket with `code` after the queued hints."""
        if self.close_code is None:
            self.close_code = code
        self._wake.set()

    async def send_loop(self) -> None:
        """Send the hints, and between them the frames of placed runs' streams, until the socket is closed by the hub:
        every waiting hint goes before the next stream frame, and each lane sends one frame in its turn, so what waits
        for one end never holds up another one's frame by more than one frame."""
        while True:
            while self._hints or self._lanes:
                while self._hints:
                    await self.websocket.send_text(self._hints.popleft())
                if self._lanes and (lane := self._lanes.popleft()):
                    frame = lane.popleft()
                    if lane:
                        self._lanes.append(lane)
                    await self.websocket.send_text(frame)
            if self.close_code is not None:
                return
            self._wake.clear()
            await self._wake.wait()

    async def _beat(
        self, on_heartbeat: Any, capacity: dict[str, Any], states: dict[str, str] | None, arrived: datetime
    ) -> None:
        """Record one heartbeat with what its own frame named and the time it arrived at. When the socket ended while it
        waited for its turn, only one with a load measurement is still recorded: the history keeps every measurement
        the hub received (ADR-819 section 3)."""
        if self.close_code is not None and measurement(capacity) is None:
            return
        if not await on_heartbeat(capacity, states, arrived):
            self.close(POLICY)

    async def receive_loop(
        self, window: float, on_heartbeat: Any, on_frame: Any = None, backlog: Backlog | None = None
    ) -> None:
        """Read heartbeats, and the frames of placed runs' streams (`run.*`, handed to `on_frame`), until the device
        leaves, stays silent for `window` seconds or sends an invalid frame. With `backlog` the next frame is read while
        a heartbeat is still written; the heartbeats keep their order."""
        while self.close_code is None:
            try:
                message = await asyncio.wait_for(self.websocket.receive(), window)
            except TimeoutError:
                self.close(POLICY)
                return
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(int(message.get("code", 1000)))
            text = message.get("text")
            if text is None:
                self.close(UNSUPPORTED)
                return
            if len(text.encode("utf-8")) > MAX_FRAME_BYTES:
                self.close(TOO_LARGE)
                return
            if on_frame is not None and text.startswith(RUN_FRAME):
                try:
                    await on_frame(json.loads(text))
                except (ValueError, TypeError):  # `agent_hub.runplace.stream.FrameInvalid` is a ValueError
                    self.close(POLICY)
                    return
                continue
            try:
                capacity, states = read_heartbeat(text)
            except FrameInvalid:
                self.close(POLICY)
                return
            beat = partial(self._beat, on_heartbeat, capacity, states, self.clock())
            if backlog is None:
                await beat()
            else:
                await backlog.add(BEATS, beat)
