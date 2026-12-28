"""The stream of a placed run over the devices' own sockets (rule E-92, ADR-1776 section 4; `agent_hub.runplace.stream`,
`agent_hub.stream.ws`): no hub API call carries it.

Two layers:

- `Channels` alone, with sinks that stand for device sockets: pairing by the role each end names (never by arrival),
  a second end of a role, the check of the recorded attempt, credit counted per direction (a fragment without credit
  ends the transfer, the queue of a socket never holds more than the receiver granted), the hub's own bounds (unpaired,
  expired), an end whose socket ends, and the same rules for one device holding both roles.
- The real hub on a uvicorn server with device sockets of `websockets` clients (`GET /v1/device/ws`): the frames pass
  between two devices and on one device; a role the device does not hold and a closed phase are refused; a receiver
  that reads nothing - and many absent receivers at once - hold up no HTTP call of the hub: every call made meanwhile
  is answered; its time is printed and judged by no test (ADR-3753).
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import httpx
import pytest
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

from agent_hub.device.runner_version import KEPT_DISK_VERSION
from agent_hub.runplace import store, stream
from agent_runner.sync.ws import VERSION_HEADER
from tests.platform.forward_loop import forward
from tests.platform.forward_loop import run as run_forward
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import REPORT, ROOMY, busy, operation, placed, run
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.conftest import HubHarness, SigningKey
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.stream.support import LiveHub, signed_headers
from tests.platform.hub.tasks.conftest import fleet
from tests.platform.hub.tasks.support import Desk

__all__ = ["fleet"]

PLACEMENT = UUID("0193002d-0000-7000-8000-0000000000d1")


# -- the channels alone ------------------------------------------------------------------------------------------


class Sink:
    """A device socket as `Channels` sees it, which reads every frame at once; it takes `limit` frames."""

    def __init__(self, device: str, *, limit: int = 1000) -> None:
        self.device_id = UUID(device)
        self.frames: list[dict[str, Any]] = []
        self.limit = limit
        self.close_code: int | None = None

    def drop_refusals(self, start: str) -> None:
        """None waits: every frame is read at once."""

    def offer_data(self, text: str, lane: object = None) -> bool:
        if len(self.frames) >= self.limit:
            return False
        self.frames.append(json.loads(text))
        return True

    def kinds(self) -> list[str]:
        return [frame["type"] for frame in self.frames]


A = "0193002d-0000-7000-8000-0000000000a1"
B = "0193002d-0000-7000-8000-0000000000b1"


class Scene:
    def __init__(self, *, admit: bool = True) -> None:
        self.channels = stream.Channels()
        self.allowed = admit
        self.audit: list[tuple[str, Mapping[str, Any]]] = []

    async def admit(self, device: UUID, placement: UUID, phase: str, role: str) -> bool:
        return self.allowed

    async def record(self, action: str, device: UUID, placement: UUID, detail: Mapping[str, Any]) -> None:
        self.audit.append((action, dict(detail)))

    async def frame(self, sink: Sink, kind: str, role: str, phase: str = "workspace", **extra: Any) -> None:
        body = {"type": kind, "placement": str(PLACEMENT), "phase": phase, "role": role, **extra}
        await self.channels.frame(sink, body, admit=self.admit, audit=self.record)

    async def pair(self, source: Sink, target: Sink) -> None:
        await self.frame(source, "run.open", "source")
        await self.frame(target, "run.open", "target")


def data(text: bytes = b"sealed", more: bool = False) -> dict[str, Any]:
    import base64  # noqa: PLC0415

    return {"data": base64.urlsafe_b64encode(text).decode().rstrip("="), "more": more}


@pytest.mark.parametrize("target_first", [False, True])
def test_the_ends_pair_by_their_named_roles_whatever_arrives_first(target_first: bool) -> None:
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        if target_first:
            await scene.frame(target, "run.open", "target")
            await scene.frame(source, "run.open", "source")
        else:
            await scene.pair(source, target)
        await scene.frame(target, "run.credit", "target", n=2)
        await scene.frame(source, "run.data", "source", **data())
        await scene.frame(source, "run.close", "source")

    asyncio.run(body())
    assert source.kinds() == ["run.paired", "run.credit"]  # it left itself
    assert target.kinds() == ["run.paired", "run.data", "run.closed"]
    assert target.frames[1]["role"] == "target"
    assert source.frames[1] == {
        "type": "run.credit",
        "placement": str(PLACEMENT),
        "phase": "workspace",
        "role": "source",
        "n": 2,
    }
    assert target.frames[2]["reason"] == "source_left"
    assert scene.audit == [
        ("run_stream.connect", {"phase": "workspace"}),
        ("run_stream.close", {"phase": "workspace", "reason": "source_left", "seconds": 0, "bytes": 6}),
    ]
    assert scene.channels.transfers == {}


def test_one_device_holds_both_roles_on_one_socket() -> None:
    scene, device = Scene(), Sink(A)

    async def body() -> None:
        await scene.pair(device, device)
        await scene.frame(device, "run.credit", "source", n=1)
        await scene.frame(device, "run.data", "target", **data())

    asyncio.run(body())
    assert [(frame["type"], frame["role"]) for frame in device.frames] == [
        ("run.paired", "source"),
        ("run.paired", "target"),
        ("run.credit", "target"),
        ("run.data", "source"),
    ]


def test_a_second_end_of_a_role_and_an_end_the_record_does_not_admit_are_refused() -> None:
    scene, source, other = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.frame(source, "run.open", "source")
        await scene.frame(other, "run.open", "source")
        scene.allowed = False
        await scene.frame(other, "run.open", "target")

    asyncio.run(body())
    assert [frame["reason"] for frame in other.frames] == ["role_taken", "not_found"]
    assert list(scene.channels.transfers[(PLACEMENT, "workspace")].ends) == ["source"]


@pytest.mark.parametrize("granted", [0, 3])
def test_a_fragment_beyond_the_receivers_credit_ends_the_transfer(granted: int) -> None:
    """A sender can never put more into the hub than its receiver granted: the fragment beyond ends the transfer."""
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        if granted:
            await scene.frame(target, "run.credit", "target", n=granted)
        for _ in range(granted + 1):
            await scene.frame(source, "run.data", "source", **data())

    asyncio.run(body())
    assert target.kinds() == ["run.paired"] + ["run.data"] * granted + ["run.closed"]
    assert target.frames[-1]["reason"] == "flow"
    assert scene.channels.transfers == {}


@pytest.mark.parametrize("first", [stream.WINDOW, 1])
def test_a_grant_beyond_the_window_ends_the_transfer(first: int) -> None:
    """A receiver that grants more than `WINDOW` outstanding fragments - a faulty or hostile one - ends its own transfer
    (`flow`)."""
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        await scene.frame(target, "run.credit", "target", n=first)
        for _ in range(stream.WINDOW):  # keeps granting without any fragment taken
            await scene.frame(target, "run.credit", "target", n=1)

    asyncio.run(body())
    credits = [frame for frame in source.frames if frame["type"] == "run.credit"]
    assert sum(frame["n"] for frame in credits) == stream.WINDOW
    assert len(credits) <= stream.WINDOW
    assert source.frames[-1] == {**source.frames[-1], "type": "run.closed", "reason": "flow"}
    assert target.frames[-1] == {**target.frames[-1], "type": "run.closed", "reason": "flow"}
    assert scene.channels.transfers == {}


def test_credit_spent_by_fragments_may_be_granted_again() -> None:
    """A receiver that grants one more fragment for each it took stays within the window however long it runs."""
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        await scene.frame(target, "run.credit", "target", n=stream.WINDOW)
        for _ in range(3 * stream.WINDOW):
            await scene.frame(source, "run.data", "source", **data())
            await scene.frame(target, "run.credit", "target", n=1)

    asyncio.run(body())
    assert scene.channels.transfers[(PLACEMENT, "workspace")].ends["source"].credit == stream.WINDOW
    assert "run.closed" not in source.kinds() + target.kinds()


def test_a_socket_that_takes_no_frame_more_ends_the_transfer() -> None:
    scene, source, target = Scene(), Sink(A), Sink(B, limit=3)

    async def body() -> None:
        await scene.pair(source, target)
        await scene.frame(target, "run.credit", "target", n=stream.WINDOW)
        for _ in range(3):
            await scene.frame(source, "run.data", "source", **data())

    asyncio.run(body())
    assert source.frames[-1] == {**source.frames[-1], "type": "run.closed", "reason": "target_left"}


def test_data_before_the_pairing_and_frames_of_ends_that_left_change_nothing_but_the_transfer() -> None:
    scene, source, stranger = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.frame(stranger, "run.data", "source", **data())  # no transfer: dropped
        await scene.frame(source, "run.open", "source")
        await scene.frame(stranger, "run.credit", "source", n=1)  # not the socket of the end: dropped
        await scene.frame(source, "run.data", "source", **data())  # not paired yet

    asyncio.run(body())
    assert source.frames == [
        {"type": "run.closed", "placement": str(PLACEMENT), "phase": "workspace", "role": "source", "reason": "flow"}
    ]
    assert stranger.frames == []


def test_every_end_of_one_socket_spends_its_window_and_a_further_end_is_busy() -> None:
    """Four transfers into one receiving socket: each sender spends its whole window, and no transfer that kept to its
    credit is ended; a fifth end on that socket is refused `busy`."""
    scene, receiver = Scene(), Sink(B)
    senders = [Sink(f"0193002d-0000-7000-8000-0000000000a{index}") for index in range(1, 5)]
    placements = [UUID(f"0193002d-0000-7000-8000-0000000001d{index}") for index in range(1, 6)]

    async def body() -> None:
        for sender, placement in zip(senders, placements, strict=False):
            for sink, role in ((sender, "source"), (receiver, "target")):
                body = {"type": "run.open", "placement": str(placement), "phase": "workspace", "role": role}
                await scene.channels.frame(sink, body, admit=scene.admit, audit=scene.record)
            grant = {"type": "run.credit", "placement": str(placement), "phase": "workspace", "role": "target"}
            await scene.channels.frame(receiver, {**grant, "n": stream.WINDOW}, admit=scene.admit, audit=scene.record)
            for _ in range(stream.WINDOW):
                frame = {
                    "type": "run.data",
                    "placement": str(placement),
                    "phase": "workspace",
                    "role": "source",
                    **data(),
                }
                await scene.channels.frame(sender, frame, admit=scene.admit, audit=scene.record)
        fifth = {"type": "run.open", "placement": str(placements[4]), "phase": "workspace", "role": "target"}
        await scene.channels.frame(receiver, fifth, admit=scene.admit, audit=scene.record)

    asyncio.run(body())
    assert len(scene.channels.transfers) == 4
    assert all(frame["type"] != "run.closed" for frame in receiver.frames[:-1])
    assert receiver.frames[-1]["reason"] == "busy"


def test_an_end_whose_socket_ends_closes_its_transfers() -> None:
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        await scene.channels.left(target, audit=scene.record)

    asyncio.run(body())
    assert source.frames[-1]["reason"] == "target_left"
    assert scene.channels.transfers == {}


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
@pytest.mark.parametrize("role", ["source", "target"])
def test_the_end_that_left_hears_nothing_and_opens_the_phase_again_at_once(role: str, same_device: bool) -> None:
    """A `run.closed` for the end that left would reach the end it opened again under the same key: only the other end
    hears that it left, the new end takes the free role at once, and both pair again."""
    scene, source = Scene(), Sink(A)
    target = source if same_device else Sink(B)
    peer = stream.PEER[role]
    sinks = {"source": source, "target": target}

    async def body() -> None:
        await scene.pair(source, target)
        await scene.frame(sinks[role], "run.close", role)
        await scene.frame(sinks[role], "run.open", role)
        await scene.frame(sinks[peer], "run.open", peer)

    asyncio.run(body())

    def heard(end: str) -> list[tuple[str, str | None]]:
        return [(frame["type"], frame.get("reason")) for frame in sinks[end].frames if frame["role"] == end]

    assert heard(role) == [("run.paired", None), ("run.paired", None)]
    assert heard(peer) == [("run.paired", None), ("run.closed", f"{role}_left"), ("run.paired", None)]
    assert scene.channels.transfers[(PLACEMENT, "workspace")].paired


def test_the_hub_ends_an_unpaired_end_and_a_transfer_past_its_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stream, "PAIR_SECONDS", 0.01)
    monkeypatch.setattr(stream, "STREAM_SECONDS", 0.02)
    scene, source, target, lone = Scene(), Sink(A), Sink(B), Sink(A)

    async def body() -> None:
        await scene.frame(lone, "run.open", "source", phase="result")
        await asyncio.sleep(0.05)
        await scene.pair(source, target)
        await asyncio.sleep(0.1)

    asyncio.run(body())
    assert lone.frames[-1]["reason"] == "unpaired"
    assert (source.frames[-1]["reason"], target.frames[-1]["reason"]) == ("expired", "expired")
    assert scene.channels.transfers == {}


class Checked(Scene):
    """A paired stream of the phase `calls` whose checks after the pairing are recorded in `checks` and answered by
    `answer`."""

    def __init__(self) -> None:
        super().__init__()
        self.source, self.target = Sink(A), Sink(B)
        self.checks: list[tuple[UUID, UUID, str, str]] = []
        self.failing = False
        self.asked = asyncio.Event()
        self.going = asyncio.Event()
        self.going.set()

    async def admit(self, device: UUID, placement: UUID, phase: str, role: str) -> bool:
        self.checks.append((device, placement, phase, role))
        self.asked.set()
        await self.going.wait()
        if self.failing:
            raise ConnectionError("the database does not answer")
        return self.allowed

    async def open(self) -> stream.Transfer:
        for sink, role in ((self.source, "source"), (self.target, "target")):
            opening = {"type": "run.open", "placement": str(PLACEMENT), "phase": stream.CALLS, "role": role}
            await self.channels.frame(sink, opening, admit=self.admit, audit=self.record, calls=True)
        self.checks.clear()
        self.asked.clear()
        return self.channels.transfers[(PLACEMENT, stream.CALLS)]

    def heard(self) -> list[list[tuple[str, str | None]]]:
        return [[(frame["type"], frame.get("reason")) for frame in sink.frames] for sink in (self.source, self.target)]


CHECK = (UUID(B), PLACEMENT, stream.CALLS, "target")
OPEN: list[tuple[str, str | None]] = [("run.paired", None)]


def test_a_stream_of_calls_lasts_as_long_as_its_placement_runs() -> None:
    """The phase `calls` carries the relay of a job's SSH agent (ML-18): no fixed time ends it. Every hour the hub
    repeats the check of the target's end, once and without a frame; the first one that refuses ends the stream."""

    async def body() -> None:
        scene = Checked()
        found = await scene.open()
        for hour in range(1, 31):
            await forward(stream.STREAM_SECONDS - 60)
            assert len(scene.checks) == hour - 1
            await forward(60)
            assert scene.checks == [CHECK] * hour
        assert scene.heard() == [OPEN, OPEN]
        assert scene.channels.transfers == {(PLACEMENT, stream.CALLS): found}
        scene.allowed = False
        await forward(stream.STREAM_SECONDS)
        assert scene.heard() == [[*OPEN, ("run.closed", "expired")]] * 2
        assert [(action, detail.get("reason")) for action, detail in scene.audit] == [
            ("run_stream.connect", None),
            ("run_stream.close", "expired"),
        ]
        assert scene.channels.transfers == {}
        await forward(2 * stream.STREAM_SECONDS)
        assert len(scene.checks) == 31  # no timer is left

    run_forward(body())


def test_a_check_of_a_stream_of_calls_that_fails_ends_nothing_and_is_repeated() -> None:
    """The database does not answer: the stream goes on, the hub checks again after `CHECK_AGAIN_SECONDS`, and after an
    answer hourly again."""

    async def body() -> None:
        scene = Checked()
        await scene.open()
        scene.failing = True
        await forward(stream.STREAM_SECONDS)
        assert len(scene.checks) == 1
        await forward(stream.CHECK_AGAIN_SECONDS / 2)
        assert len(scene.checks) == 1
        await forward(stream.CHECK_AGAIN_SECONDS / 2)
        assert len(scene.checks) == 2
        scene.failing = False
        await forward(stream.CHECK_AGAIN_SECONDS)
        assert len(scene.checks) == 3
        await forward(stream.STREAM_SECONDS - 60)
        assert len(scene.checks) == 3
        await forward(60)
        assert scene.checks == [CHECK] * 4
        assert scene.heard() == [OPEN, OPEN]
        scene.failing = True
        await forward(stream.STREAM_SECONDS)
        scene.failing, scene.allowed = False, False
        await forward(stream.CHECK_AGAIN_SECONDS)
        assert scene.heard() == [[*OPEN, ("run.closed", "expired")]] * 2

    run_forward(body())


@pytest.mark.parametrize("answer", ["goes-on", "refused", "failed"])
def test_a_stream_of_calls_that_ends_during_its_check_is_left_alone(answer: str) -> None:
    """The source leaves while the check runs in its worker thread, and both ends open the phase again at once: whatever
    the check of the old stream answers changes nothing - no second close, no timer - and the new stream has only its
    own hourly check."""

    async def body() -> None:
        scene = Checked()
        await scene.open()
        scene.going.clear()
        await forward(stream.STREAM_SECONDS)
        assert scene.asked.is_set()
        leaving = {"type": "run.close", "placement": str(PLACEMENT), "phase": stream.CALLS, "role": "source"}
        await scene.channels.frame(scene.source, leaving, admit=scene.admit, audit=scene.record, calls=True)
        other = Checked()  # admits the new ends while the old check still waits
        other.channels, other.audit = scene.channels, scene.audit
        other.source, other.target = scene.source, scene.target
        new = await other.open()
        before = (scene.heard(), list(scene.audit), new.timer)
        scene.allowed, scene.failing = answer == "goes-on", answer == "failed"
        scene.going.set()
        await forward(0)
        assert (scene.heard(), scene.audit, new.timer) == before
        assert scene.channels.transfers == {(PLACEMENT, stream.CALLS): new}
        await forward(stream.STREAM_SECONDS)
        assert (len(scene.checks), other.checks) == (1, [CHECK])

    run_forward(body())


@pytest.mark.parametrize(
    "frame",
    [
        [],
        {"type": "run.dance", "placement": str(PLACEMENT), "phase": "workspace", "role": "source"},
        {"type": "run.open", "placement": "nope", "phase": "workspace", "role": "source"},
        {"type": "run.open", "placement": str(PLACEMENT), "phase": "other", "role": "source"},
        {"type": "run.open", "placement": str(PLACEMENT), "phase": "workspace", "role": "source", "extra": 1},
        {
            "type": "run.data",
            "placement": str(PLACEMENT),
            "phase": "workspace",
            "role": "source",
            "data": "!",
            "more": False,
        },
        {
            "type": "run.data",
            "placement": str(PLACEMENT),
            "phase": "workspace",
            "role": "source",
            "data": "A",
            "more": 1,
        },
        {
            "type": "run.credit",
            "placement": str(PLACEMENT),
            "phase": "workspace",
            "role": "source",
            "n": stream.WINDOW + 1,
        },
        {"type": "run.credit", "placement": str(PLACEMENT), "phase": "workspace", "role": "source", "n": True},
    ],
)
def test_a_frame_that_breaks_the_form_is_refused(frame: Any) -> None:
    with pytest.raises(stream.FrameInvalid):
        stream.parse(frame)


# -- the real hub with device sockets ----------------------------------------------------------------------------


@pytest.fixture
def scene(world: World, fleet: Fleet) -> Moves:
    desk = Desk(org_device_scene(world))
    desk.online(desk.scene.device, ROOMY)
    desk.online(desk.scene.other_device, ROOMY)
    moves = Moves(desk, fleet)
    placed(moves, moves.short, moves.room)
    return moves


def _key(scene: Moves, device: Actor) -> SigningKey:
    key = scene.fleet.client(device).key
    assert key is not None
    return key


def _socket(live: LiveHub, key: SigningKey) -> ClientConnection:
    """A device socket `GET /v1/device/ws` of the device of `key` (its `hello` read). It names a runner version that
    keeps the disks of placed VMs: the hub stores what each connection names, and none counts as below every minimum."""
    version = {VERSION_HEADER: str(KEPT_DISK_VERSION)}
    opener = ws_connect(
        f"ws://127.0.0.1:{live.port}/v1/device/ws",
        additional_headers=signed_headers(key, live.clock, "/v1/device/ws") | version,
        open_timeout=10,
    )
    socket = opener.__enter__()
    live.opened.append(socket.close)
    assert json.loads(socket.recv(timeout=10))["type"] == "hello"
    return socket


def _send(
    socket: ClientConnection, kind: str, placement: str, role: str, phase: str = "workspace", **extra: Any
) -> None:
    frame = {"type": kind, "placement": placement, "phase": phase, "role": role, **extra}
    socket.send(json.dumps(frame, separators=(",", ":")))


def _next(socket: ClientConnection, timeout: float = 10) -> dict[str, Any]:
    """The next `run.*` frame of the socket (hints in between are skipped)."""
    deadline = time.monotonic() + timeout
    while True:
        frame: dict[str, Any] = json.loads(socket.recv(timeout=max(deadline - time.monotonic(), 0.01)))
        if str(frame.get("type", "")).startswith("run."):
            return frame


def _placement(scene: Moves, *, same_device: bool) -> tuple[str, Actor]:
    """A placed run of a working session on `A`: on `A` itself (`same_device`) or on `B`."""
    _, session = scene.task(state="working")
    busy(scene, scene.room if same_device else scene.short, 3)
    answer: dict[str, Any] = (
        scene.fleet.client(scene.short).post(PATH, json=run(session, operation(scene, session))).json()
    )
    target = scene.short if same_device else scene.room
    assert answer["device_id"] == target.id
    return answer["placement_id"], target


@pytest.mark.parametrize("same_device", [True, False], ids=["one-device", "two-devices"])
def test_the_frames_pass_between_the_device_sockets_and_on_one_device(
    hub: HubHarness, live: LiveHub, scene: Moves, same_device: bool
) -> None:
    placement, target = _placement(scene, same_device=same_device)
    source_socket = _socket(live, _key(scene, scene.short))
    target_socket = source_socket if same_device else _socket(live, _key(scene, target))
    _send(source_socket, "run.open", placement, "source")
    _send(target_socket, "run.open", placement, "target")
    paired = [_next(source_socket), _next(target_socket)]
    assert sorted(frame["role"] for frame in paired) == ["source", "target"]
    assert {frame["type"] for frame in paired} == {"run.paired"}
    _send(target_socket, "run.credit", placement, "target", n=4)
    assert _next(source_socket)["n"] == 4
    _send(source_socket, "run.data", placement, "source", data="c2VhbGVk", more=False)
    received = _next(target_socket)
    assert (received["type"], received["role"], received["data"]) == ("run.data", "target", "c2VhbGVk")
    _send(source_socket, "run.close", placement, "source")
    assert _next(target_socket)["reason"] == "source_left"


def test_a_role_the_device_does_not_hold_and_a_closed_phase_are_refused(
    hub: HubHarness, live: LiveHub, scene: Moves
) -> None:
    placement, target = _placement(scene, same_device=False)
    target_socket = _socket(live, _key(scene, target))
    _send(target_socket, "run.open", placement, "source")  # B is the target, never the source
    assert _next(target_socket)["reason"] == "not_found"
    _send(target_socket, "run.open", placement, "target", phase="result")  # nothing runs yet
    assert _next(target_socket)["reason"] == "not_found"
    scene.fleet.client(target).post(REPORT, json={"placement_id": placement, "event": "accepted"})
    scene.fleet.client(target).post(REPORT, json={"placement_id": placement, "event": "started", "token": "a" * 32})
    _send(target_socket, "run.open", placement, "target")  # the workspace phase closed with the start
    assert _next(target_socket)["reason"] == "not_found"
    hub.clock.advance(int(store.ATTEMPT_LEASE.total_seconds()) + 1)
    _send(target_socket, "run.open", placement, "target", phase="result")  # the lease ran out
    assert _next(target_socket)["reason"] == "not_found"


def _timed_calls(live: LiveHub, key: SigningKey, count: int) -> list[float]:
    """`count` HTTP calls of the hub (`GET /v1/device/state` of a device), each answered and timed from the request to
    its last byte; the slowest is printed and judged by no test (ADR-3753)."""
    timings = []
    with httpx.Client(base_url=live.base, timeout=10) as client:
        for _ in range(count):
            started = time.perf_counter()
            answer = client.get("/v1/device/state", headers=signed_headers(key, live.clock, "/v1/device/state"))
            timings.append(time.perf_counter() - started)
            assert answer.status_code == 200
    print(f"{count} calls of the hub meanwhile, the slowest {max(timings) * 1000:.1f} ms")
    return timings


def test_a_receiver_that_reads_nothing_holds_up_no_call_of_the_hub(
    hub: HubHarness, live: LiveHub, scene: Moves
) -> None:
    """The target paired and granted its window, then reads nothing more from its socket: the source sends its window
    and stops; the hub queues no more than that for the receiver; a fragment beyond ends the transfer; and every HTTP
    call made meanwhile is answered."""
    placement, target = _placement(scene, same_device=False)
    source_socket = _socket(live, _key(scene, scene.short))
    target_socket = _socket(live, _key(scene, target))
    _send(source_socket, "run.open", placement, "source")
    _send(target_socket, "run.open", placement, "target")
    _next(source_socket)
    _next(target_socket)
    _send(target_socket, "run.credit", placement, "target", n=stream.WINDOW)
    assert _next(source_socket)["n"] == stream.WINDOW
    fragment = "A" * (4 * stream.FRAGMENT_BYTES // 3)
    for _ in range(stream.WINDOW):
        _send(source_socket, "run.data", placement, "source", data=fragment, more=True)
    timings = _timed_calls(live, _key(scene, scene.short), 20)
    queued = sum(len(lane) for lane in live.service.devices[UUID(target.id)]._lanes)
    assert queued <= stream.WINDOW
    _send(source_socket, "run.data", placement, "source", data=fragment, more=True)  # beyond the credit
    assert _next(source_socket)["reason"] == "flow"
    assert len(timings) == 20


def test_many_absent_receivers_hold_up_no_call_of_the_hub(
    hub: HubHarness, live: LiveHub, scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sources of many attempts open their ends and wait, their targets never join: the hub holds no frame for them,
    each end is told `unpaired` by the hub's own bound, and every HTTP call made meanwhile is answered."""
    monkeypatch.setattr(stream, "PAIR_SECONDS", 3.0)
    sessions = [scene.task(state="working")[1] for _ in range(8)]  # on `A`, before the other devices come
    placed(scene, *[scene.device(ROOMY) for _ in range(8)])  # a device holds one grant at a time
    placements = []
    for session in sessions:
        answer = scene.fleet.client(scene.short).post(PATH, json=run(session, operation(scene, session))).json()
        assert answer["state"] == "placed", answer
        placements.append(answer["placement_id"])
    source_socket = _socket(live, _key(scene, scene.short))
    for placement in placements:
        _send(source_socket, "run.open", placement, "source")
    timings = _timed_calls(live, _key(scene, scene.short), 30)
    assert len(stream.CHANNELS.transfers) >= stream.ENDS_PER_SOCKET
    reasons = sorted(_next(source_socket, 10)["reason"] for _ in placements)
    # one socket holds at most `ENDS_PER_SOCKET` ends; the others are refused `busy` and opened again later
    busy = len(placements) - stream.ENDS_PER_SOCKET
    assert reasons == ["busy"] * busy + ["unpaired"] * stream.ENDS_PER_SOCKET
    assert len(timings) == 30


def test_an_end_whose_socket_ended_while_it_was_checked_is_not_kept() -> None:
    """The check of an end runs in a worker thread; a socket that ended meanwhile was already passed by `left`, so its
    end must not stay behind holding the role."""
    scene, source = Scene(), Sink(A)

    async def admit(device: UUID, placement: UUID, phase: str, role: str) -> bool:
        source.close_code = 1000  # the socket ends during the check
        return True

    async def body() -> None:
        frame = {"type": "run.open", "placement": str(PLACEMENT), "phase": "workspace", "role": "source"}
        await scene.channels.frame(source, frame, admit=admit, audit=scene.record)

    asyncio.run(body())
    assert scene.channels.transfers == {}


def test_a_role_taken_while_the_end_was_checked_is_refused() -> None:
    """Two ends of one role: the second end's check runs while the first one joins (the check runs in a worker
    thread), so the role is found taken only after the check, and the second end is refused `role_taken`."""
    scene, first, second = Scene(), Sink(A), Sink(A)
    frame = {"type": "run.open", "placement": str(PLACEMENT), "phase": "workspace", "role": "source"}

    async def admit(device: UUID, placement: UUID, phase: str, role: str) -> bool:
        await scene.channels.frame(first, frame, admit=scene.admit, audit=scene.record)  # joins meanwhile
        return True

    async def body() -> None:
        await scene.channels.frame(second, frame, admit=admit, audit=scene.record)

    asyncio.run(body())
    assert first.kinds() == []
    assert [(item["type"], item["reason"]) for item in second.frames] == [("run.closed", "role_taken")]
    assert list(scene.channels.transfers[(PLACEMENT, "workspace")].ends) == ["source"]


@pytest.mark.parametrize("joined_first", [False, True])
def test_a_socket_that_filled_while_the_end_was_checked_refuses_it(joined_first: bool) -> None:
    """The socket's ends reach `ENDS_PER_SOCKET` while an end's check runs: the end is refused `busy`, and a transfer
    the check created for it alone closes again (`joined_first`: the other role had joined before, and the transfer
    stays for it)."""
    scene, sink, other = Scene(), Sink(A), Sink(B)
    filled = [UUID(f"0193002d-0000-7000-8000-0000000001{index:02d}") for index in range(stream.ENDS_PER_SOCKET)]

    async def admit(device: UUID, placement: UUID, phase: str, role: str) -> bool:
        if placement == PLACEMENT:
            for item in filled:  # the socket's other ends join while this check runs
                body = {"type": "run.open", "placement": str(item), "phase": "workspace", "role": "source"}
                await scene.channels.frame(sink, body, admit=scene.admit, audit=scene.record)
        return True

    async def body() -> None:
        if joined_first:
            await scene.frame(other, "run.open", "target")
        frame = {"type": "run.open", "placement": str(PLACEMENT), "phase": "workspace", "role": "source"}
        await scene.channels.frame(sink, frame, admit=admit, audit=scene.record)

    asyncio.run(body())
    assert ("run.closed", "busy") in [(item["type"], item.get("reason")) for item in sink.frames]
    kept = scene.channels.transfers.get((PLACEMENT, "workspace"))
    if joined_first:
        assert kept is not None
        assert list(kept.ends) == ["target"]
    else:
        assert kept is None


def test_a_transfer_closed_twice_is_closed_once() -> None:
    """A transfer that is no longer registered (closed by its other end, its time or its socket meanwhile) closes no
    second time: no frame and no audit row more."""
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        found = scene.channels.transfers[(PLACEMENT, "workspace")]
        await scene.channels.left(source, audit=scene.record)
        before = (len(target.frames), len(scene.audit))
        await scene.channels._close(found, "expired", audit=scene.record)
        assert (len(target.frames), len(scene.audit)) == before

    asyncio.run(body())


def test_the_pair_timer_that_fires_as_the_transfer_pairs_ends_nothing() -> None:
    """Review 2 of #1776 on ff37061: the pair timer's callback only schedules `_expire`, so the second end may pair the
    transfer before it runs. The late `unpaired` then ends nothing: no `run.closed` and no audit row with a reason the
    contract does not hold; the paired transfer stays with its own timer, and a later `expired` still ends it."""
    scene, source, target = Scene(), Sink(A), Sink(B)

    async def body() -> None:
        await scene.pair(source, target)
        found = scene.channels.transfers[(PLACEMENT, "workspace")]
        before = (source.kinds(), target.kinds(), list(scene.audit))
        await scene.channels._expire(found, "unpaired", scene.record)  # the pair timer's coroutine, run late
        assert (source.kinds(), target.kinds(), scene.audit) == before
        assert scene.channels.transfers[(PLACEMENT, "workspace")] is found
        await scene.channels._expire(found, "expired", scene.record)
        assert (PLACEMENT, "workspace") not in scene.channels.transfers
        assert target.frames[-1]["reason"] == "expired"

    asyncio.run(body())


@pytest.mark.parametrize(("role", "phase"), [("observer", "workspace"), ("source", "logs")])
def test_an_end_of_an_unknown_role_or_phase_is_not_found(role: str, phase: str) -> None:
    """`stream.admitted` refuses a role or phase outside its lists before it reads anything, whatever reached it."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from agent_hub.errors import HubError  # noqa: PLC0415

    with pytest.raises(HubError) as raised:
        stream.admitted(None, UUID(A), PLACEMENT, phase=phase, role=role, now=datetime.now(UTC))
    assert raised.value.code == "not_found"
