"""The streams of several placements on one device socket (`agent_hub.runplace.stream`, "Lanes" and "Places";
`agent_hub.stream.ws.DeviceSocket`): `Channels` with real `DeviceSocket`s and their `send_loop`, each over a wire whose
device reads as many frames as the test lets it.

- A stalled placement beside a busy one: what waits for the first neither delays nor ends the second.
- The limits: each ends or refuses only what goes beyond it, and says so.
- A socket lost in the middle: the other ends hear it before the database is asked, the other placements go on.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.runplace import store, stream
from agent_hub.stream import ws
from agent_hub.stream.service import StreamService
from tests.platform.hub.conftest import FIXED_NOW

Frame = dict[str, Any]


def placement(number: int) -> UUID:
    return UUID(f"0193002d-0000-7000-8000-{number:012x}")


class Wire:
    """The network to one device: it takes a frame whenever the device reads one (`read`)."""

    def __init__(self) -> None:
        self.reads = asyncio.Semaphore(0)
        self.got: list[Frame] = []

    async def send_text(self, text: str) -> None:
        await self.reads.acquire()
        self.got.append(json.loads(text))

    async def read(self, count: int = 1000) -> None:
        for _ in range(count):
            self.reads.release()
        await settle()

    def of(self, number: int) -> list[Frame]:
        return [frame for frame in self.got if frame.get("placement") == str(placement(number))]


async def settle(turns: int = 1500) -> None:
    for _ in range(turns):  # by default more turns of the loop than frames that one test sends
        await asyncio.sleep(0)


class Net:
    """The hub's channels and the device sockets of one test."""

    def __init__(self) -> None:
        self.channels = stream.Channels()
        self.audit: list[tuple[str, str | None]] = []
        self.answering = asyncio.Event()
        self.answering.set()
        self.tasks: list[asyncio.Task[None]] = []

    async def admit(self, _device: UUID, _placement: UUID, _phase: str, _role: str) -> bool:
        return True

    async def record(self, action: str, _device: UUID, _placement: UUID, detail: Mapping[str, Any]) -> None:
        await self.answering.wait()
        self.audit.append((action, detail.get("reason")))

    def device(self, number: int) -> tuple[ws.DeviceSocket, Wire]:
        wire = Wire()
        socket = ws.DeviceSocket(placement(0xA00 + number), wire, FIXED_NOW)  # type: ignore[arg-type]
        self.tasks.append(asyncio.ensure_future(socket.send_loop()))
        return socket, wire

    async def send(
        self, socket: ws.DeviceSocket, kind: str, number: int, role: str, phase: str = "workspace", **extra: Any
    ) -> None:
        frame = {"type": kind, "placement": str(placement(number)), "phase": phase, "role": role, **extra}
        await self.channels.frame(socket, frame, admit=self.admit, audit=self.record, calls=True)

    async def pair(self, source: ws.DeviceSocket, target: ws.DeviceSocket, number: int, *, credit: int = 16) -> None:
        await self.send(source, "run.open", number, "source")
        await self.send(target, "run.open", number, "target")
        await self.send(target, "run.credit", number, "target", n=credit)

    async def fragments(self, source: ws.DeviceSocket, number: int, names: range) -> None:
        for name in names:
            await self.send(source, "run.data", number, "source", data=f"{name:04d}", more=False)


def run(body: Callable[[Net], Awaitable[None]]) -> None:
    async def scene() -> None:
        net = Net()
        try:
            await asyncio.wait_for(body(net), 30)
        finally:
            for task in net.tasks:
                task.cancel()
            await asyncio.gather(*net.tasks, return_exceptions=True)

    asyncio.run(scene())


def names(frames: list[Frame]) -> list[int]:
    return [int(frame["data"]) for frame in frames if frame["type"] == "run.data"]


def reasons(frames: list[Frame]) -> list[str]:
    return [frame["reason"] for frame in frames if frame["type"] == "run.closed"]


# -- a stalled placement beside a busy one ----------------------------------------------------------------------------


def test_a_placement_whose_window_waits_does_not_delay_the_next_one() -> None:
    """The interleaving of #3341: placement 1 has its whole window waiting on a slow socket when one small frame of
    placement 2 comes. It is sent in its turn, after one frame of placement 1 at most, and not after all sixteen; the
    frames of each placement keep their order, and a hint goes before all that wait."""

    async def body(net: Net) -> None:
        source, fast = net.device(1)
        target, slow = net.device(2)
        await fast.read()
        await net.pair(source, target, 1)
        await net.pair(source, target, 2)
        await slow.read(2)  # both ends are paired, then the device reads nothing for a while
        assert [frame["type"] for frame in slow.got] == ["run.paired"] * 2
        await net.fragments(source, 1, range(16))
        await settle()
        await net.fragments(source, 2, range(100, 103))
        await slow.read(7)
        sent = names(slow.got)
        assert [name for name in sent if name >= 100] == [100, 101, 102]
        assert sent.index(100) <= 2
        target.offer("reconcile", {})
        await slow.read(2)  # the frame whose sending had begun, then the hint
        assert slow.got[-1] == {"type": "reconcile"}
        await slow.read()
        assert names(slow.of(1)) == list(range(16))
        assert names(slow.of(2)) == [100, 101, 102]
        assert reasons(slow.got) == []

    run(body)


def test_a_placement_that_leaves_and_returns_never_ends_another_one() -> None:
    """The target of placement 1 leaves and opens its end again and again while its socket sends nothing: what waited
    for each old end goes with it, so placement 2, which kept to its credit, is not ended by a full socket."""

    async def body(net: Net) -> None:
        source, fast = net.device(1)
        target, slow = net.device(2)
        await fast.read()
        await net.pair(source, target, 2)
        for _ in range(12):
            await net.pair(source, target, 1)
            await net.fragments(source, 1, range(16))
            await net.send(target, "run.close", 1, "target")
        await net.fragments(source, 2, range(16))
        await slow.read()
        assert reasons(fast.of(2)) == []
        assert names(slow.of(2)) == list(range(16))
        assert reasons(slow.of(2)) == []
        await net.pair(source, target, 1)  # and its place is free again
        await slow.read()
        assert slow.of(1)[-1]["type"] == "run.paired"

    run(body)


# -- the limits -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("faulty", ["receiver", "sender"])
def test_an_end_beyond_its_lane_ends_its_own_transfer_alone(faulty: str) -> None:
    """A device that breaks the flow control reaches the bound of its own lane: the receiver that grants again what it
    never read, or the sender that spends credit it never read. That transfer ends `flow` at both ends, the last frame
    included, and the other one on the same stalled socket goes on."""

    async def body(net: Net) -> None:
        source, at_source = net.device(1)
        target, at_target = net.device(2)
        stalled, reading = (at_target, at_source) if faulty == "receiver" else (at_source, at_target)
        await reading.read()
        await net.pair(source, target, 1)
        await net.pair(source, target, 2)
        for name in range(16 if faulty == "receiver" else 100):
            if (placement(1), "workspace") not in net.channels.transfers:
                break
            await net.fragments(source, 1, range(name, name + 1))
            if faulty == "sender":
                await settle(5)  # the target reads the fragment before it grants the next one
                await net.send(target, "run.credit", 1, "target", n=1)
        if faulty == "receiver":
            await net.send(target, "run.credit", 1, "target", n=1)
        assert list(net.channels.transfers) == [(placement(2), "workspace")]
        assert max(len(end.lane) for end in net.channels.ends) <= stream.LANE_FRAMES
        await net.fragments(source, 2, range(16))
        await stalled.read()
        await settle()
        assert reasons(at_source.of(1)) == reasons(at_target.of(1)) == ["flow"]
        assert names(at_target.of(2)) == list(range(16))
        assert reasons(at_source.of(2)) == reasons(at_target.of(2)) == []

    run(body)


def test_the_calls_have_places_of_their_own_and_leave_room_for_the_other_role() -> None:
    """48 sources of calls - the VMs in use of one device's sessions - fill their role; the socket still joins 16
    streams as a target and still holds the four ends of placed runs, and each further end is refused `busy`."""

    async def body(net: Net) -> None:
        device, wire = net.device(1)
        await wire.read()
        for number in range(1, 50):
            await net.send(device, "run.open", number, "source", stream.CALLS)
        for number in range(101, 118):
            await net.send(device, "run.open", number, "target", stream.CALLS)
        for number in range(201, 206):
            await net.send(device, "run.open", number, "source")
        await settle()
        assert [(frame["placement"], frame["reason"]) for frame in wire.got] == [
            (str(placement(number)), "busy") for number in (49, 117, 205)
        ]
        await net.send(device, "run.close", 1, "source", stream.CALLS)  # a place that is free is given again
        await net.send(device, "run.open", 49, "source", stream.CALLS)
        await settle()
        assert len(wire.got) == 3
        assert len(net.channels.ends) == 68

    run(body)


def test_an_ended_transfer_keeps_its_place_until_its_frames_are_sent() -> None:
    """The peer ends the transfers of a stalled socket: their last frames still arrive, in order, and until then their
    places are taken - otherwise each round would add a window to the hub's memory."""

    async def body(net: Net) -> None:
        source, fast = net.device(1)
        target, slow = net.device(2)
        await fast.read()
        for number in range(1, 5):
            await net.pair(source, target, number)
            await net.fragments(source, number, range(16))
            await net.send(source, "run.close", number, "source")
        await net.send(target, "run.open", 5, "target")
        await slow.read()
        assert reasons(slow.of(5)) == ["busy"]
        for number in range(1, 5):
            assert names(slow.of(number)) == list(range(16))
            assert slow.of(number)[-1]["reason"] == "source_left"
        await net.pair(source, target, 5)
        await settle()
        assert slow.of(5)[-1]["type"] == "run.paired"

    run(body)


@pytest.mark.parametrize("leaves", [True, False], ids=["leaves", "opens-again"])
def test_an_ended_end_given_up_drops_its_frames_and_its_place(leaves: bool) -> None:
    """All four places of a stalled socket wait for the last frames of ended transfers. The device leaves the first end,
    or opens it again: its old frames never come, and its place is free at once."""

    async def body(net: Net) -> None:
        source, fast = net.device(1)
        target, slow = net.device(2)
        await fast.read()
        for number in range(1, 5):
            await net.pair(source, target, number)
            await net.fragments(source, number, range(16))
            await net.send(source, "run.close", number, "source")
        if leaves:
            await net.send(target, "run.close", 1, "target")
        opened = 5 if leaves else 1
        await net.send(target, "run.open", opened, "target")
        assert list(net.channels.transfers) == [(placement(opened), "workspace")]
        await slow.read()
        assert names(slow.of(1)) == []
        assert reasons(slow.of(1)) == reasons(slow.of(5)) == []
        for number in range(2, 5):
            assert names(slow.of(number)) == list(range(16))

    run(body)


def test_the_hub_begins_no_more_streams_of_calls_than_its_memory_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond `CALLS_PER_HUB` the end that would begin a stream is `busy`, on whatever device; the one that joins a
    stream is not, and a placed run is not counted."""
    monkeypatch.setattr(stream, "CALLS_PER_HUB", 2)

    async def body(net: Net) -> None:
        source, at_source = net.device(1)
        target, at_target = net.device(2)
        await at_source.read()
        await at_target.read()
        for number in (1, 2, 3):
            await net.send(source, "run.open", number, "source", stream.CALLS)
        await net.send(target, "run.open", 2, "target", stream.CALLS)
        await net.pair(source, target, 4)
        await settle()
        assert reasons(at_source.of(3)) == ["busy"]
        assert at_target.of(2)[0]["type"] == at_target.of(4)[0]["type"] == "run.paired"

    run(body)


def test_an_ended_stream_that_still_waits_counts_before_a_new_one_begins(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream takes two lanes: with one stream open and one lane of an ended one unsent, a further stream would be the
    fifth lane of a process that holds four."""
    monkeypatch.setattr(stream, "CALLS_PER_HUB", 2)

    async def body(net: Net) -> None:
        source, at_source = net.device(1)
        target, at_target = net.device(2)
        await at_source.read()
        await net.send(source, "run.open", 1, "source", stream.CALLS)
        await net.send(target, "run.open", 1, "target", stream.CALLS)
        await settle()
        await net.send(source, "run.close", 1, "source", stream.CALLS)
        await net.send(source, "run.open", 2, "source", stream.CALLS)
        await net.send(source, "run.open", 3, "source", stream.CALLS)
        await settle()
        assert reasons(at_source.of(2)) == []
        assert reasons(at_source.of(3)) == ["busy"]
        await at_target.read()  # the ended one's last frame is sent
        await net.send(source, "run.open", 3, "source", stream.CALLS)
        assert (placement(3), stream.CALLS) in net.channels.transfers

    run(body)


def test_streams_of_calls_checked_at_once_stay_within_the_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two ends begin a stream each while one place is left, and the checks of both run at once: the one that finds the
    place taken after its check is `busy`, and nothing of its stream stays."""
    monkeypatch.setattr(stream, "CALLS_PER_HUB", 1)

    async def body(net: Net) -> None:
        checked = asyncio.Event()

        async def admit(_device: UUID, _placement: UUID, _phase: str, _role: str) -> bool:
            await checked.wait()
            return True

        net.admit = admit  # type: ignore[method-assign]
        source, wire = net.device(1)
        await wire.read()
        opening = [
            asyncio.ensure_future(net.send(source, "run.open", number, "source", stream.CALLS)) for number in (1, 2)
        ]
        await settle(5)
        checked.set()
        await asyncio.gather(*opening)
        await settle()
        assert [(frame["placement"], frame["reason"]) for frame in wire.got] == [(str(placement(2)), "busy")]
        assert list(net.channels.transfers) == [(placement(1), stream.CALLS)]

    run(body)


def test_a_stalled_socket_gathers_no_emptied_lanes() -> None:
    """A device whose socket is blocked in one send opens, pairs and leaves again and again: each round's lane is
    emptied, and none of them stays."""

    async def body(net: Net) -> None:
        source, fast = net.device(1)
        target, slow = net.device(2)
        await fast.read()
        await net.pair(source, target, 9)
        await settle(5)  # the socket is blocked sending this end's `run.paired`, so it takes no lane off any more
        most = 0
        for _ in range(100):
            await net.pair(source, target, 1)
            await net.send(target, "run.close", 1, "target")
            await settle(5)
            most = max(most, len(target._lanes))
        assert most <= 2
        await net.pair(source, target, 2)
        await net.fragments(source, 2, range(3))
        await slow.read()
        assert names(slow.of(2)) == [0, 1, 2]

    run(body)


@pytest.mark.parametrize("leaves", [True, False], ids=["leaves-first", "opens-again-at-once"])
def test_a_waiting_refusal_never_ends_the_next_end_of_its_key(leaves: bool) -> None:
    """The device gives up an attempt whose refusal still waits and opens the same end again, which joins: the refusal
    carries the same key, so it is dropped, and the refusal of another end is not."""

    async def body(net: Net) -> None:
        known: set[UUID] = set()

        async def admit(_device: UUID, _placement: UUID, _phase: str, _role: str) -> bool:
            return _placement in known

        net.admit = admit  # type: ignore[method-assign]
        device, wire = net.device(1)
        await net.send(device, "run.open", 1, "source")
        await settle(5)  # its refusal is in the blocked send, the next ones wait
        await net.send(device, "run.open", 2, "source")
        await net.send(device, "run.open", 3, "source")
        known.add(placement(2))
        if leaves:
            await net.send(device, "run.close", 2, "source")
        await net.send(device, "run.open", 2, "source")
        await wire.read()
        assert reasons(wire.of(2)) == []
        assert reasons(wire.of(1)) == reasons(wire.of(3)) == ["not_found"]
        assert list(net.channels.transfers) == [(placement(2), "workspace")]

    run(body)


def test_a_device_that_reads_no_refusal_loses_its_socket() -> None:
    """Refusals cost no credit: the bound is reached only by a device that opens ends and reads nothing. The hub then
    ends its socket like for a broken frame instead of dropping a refusal silently. On a socket that ends already, a
    refusal has nobody to tell and breaks nothing."""

    async def body(net: Net) -> None:
        async def refuse(*_args: Any) -> bool:
            return False

        net.admit = refuse  # type: ignore[assignment,method-assign]
        device, _wire = net.device(1)
        for number in range(ws.REFUSAL_BUFFER):
            await net.send(device, "run.open", number, "source")
        with pytest.raises(stream.FrameInvalid):
            await net.send(device, "run.open", 999, "source")
        device.close(ws.POLICY)
        await net.send(device, "run.open", 999, "source")
        assert net.channels.transfers == {}

    run(body)


# -- a socket lost in the middle --------------------------------------------------------------------------------------


def test_a_lost_socket_ends_its_transfers_at_once_and_no_other() -> None:
    """The target's socket ends with full lanes while the database answers nothing: every other end hears it before the
    first audit row, the transfer of another device goes on in order, and nothing of the lost socket is kept, also of
    an end whose transfer the source had ended before."""

    async def body(net: Net) -> None:
        source, at_source = net.device(1)
        lost, _silent = net.device(2)
        other, at_other = net.device(3)
        await at_source.read()
        for number in (1, 2, 3):
            await net.pair(source, lost, number)
            await net.fragments(source, number, range(16))
        await net.pair(source, lost, 5)
        await net.fragments(source, 5, range(16))
        await net.send(source, "run.close", 5, "source")
        await net.pair(source, other, 4)
        await net.fragments(source, 4, range(8))
        net.answering.clear()
        leaving = asyncio.ensure_future(net.channels.left(lost, audit=net.record))
        await settle()
        for number in (1, 2, 3):
            assert reasons(at_source.of(number)) == ["target_left"]
        await net.fragments(source, 4, range(8, 16))
        await at_other.read()
        assert names(at_other.got) == list(range(16))
        assert reasons(at_other.got) == []
        assert not leaving.done()
        net.answering.set()
        await leaving
        closed = [reason for action, reason in net.audit if action == "run_stream.close"]
        assert closed == ["source_left"] + ["target_left"] * 3
        assert [end.sink for end in net.channels.ends if end.joined] == [source, other]
        assert all(end.sink is not lost for end in net.channels.ends)
        assert sum(len(lane) for lane in lost._lanes) == 0

    run(body)


def test_a_slow_audit_row_adds_nothing_to_the_duration_of_the_next_transfer() -> None:
    """Two transfers end with one lost socket, and the audit row of the first takes 40 seconds to write: each row names
    how long its transfer lasted, not how long it waited for the row before."""

    async def body(net: Net) -> None:
        now = [1000.0]
        net.channels.clock = lambda: now[0]
        rows: list[tuple[UUID, int]] = []

        async def slow(_action: str, _device: UUID, number: UUID, detail: Mapping[str, Any]) -> None:
            rows.append((number, detail["seconds"]))
            now[0] += 40

        source, _at_source = net.device(1)
        lost, _silent = net.device(2)
        await net.pair(source, lost, 1)
        now[0] += 5
        await net.pair(source, lost, 2)
        now[0] += 7
        await net.channels.left(lost, audit=slow)
        assert rows == [(placement(1), 12), (placement(2), 7)]

    run(body)


def test_no_end_joins_a_socket_whose_sending_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The sending of a socket fails first, and while its audit rows wait for the database the device's next `run.open`
    is still read (`StreamService._serve`): that end does not join, since nothing would ever end it."""

    class Failing:
        """A device's connection that still brings frames and takes none."""

        def __init__(self) -> None:
            self.coming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        def opens(self, number: int) -> None:
            frame = {"type": "run.open", "placement": str(placement(number)), "phase": "workspace", "role": "target"}
            text = json.dumps(frame, separators=(",", ":"))
            self.coming.put_nowait({"type": "websocket.receive", "text": text})

        async def receive(self) -> dict[str, Any]:
            return await self.coming.get()

        async def send_text(self, _text: str) -> None:
            raise RuntimeError("the connection broke")

        async def close(self, _code: int) -> None:
            return None

    async def body(net: Net) -> None:
        monkeypatch.setattr(stream, "CHANNELS", net.channels)
        monkeypatch.setattr(store, "served", lambda _now: None)
        features = SimpleNamespace(enabled=lambda _name: True)
        context = SimpleNamespace(clock=lambda: FIXED_NOW, config=SimpleNamespace(features=features))

        async def relayed(_socket: Any, _frame: Any) -> bool:
            return False

        async def room() -> None:
            return None

        hub = SimpleNamespace(
            context=context,
            _admit_run_end=net.admit,
            _audit_run_stream=net.record,
            _record=lambda _socket, *row: net.record(*row),
            _relayed=relayed,
            _rows=SimpleNamespace(room=room),
            _beats=set(),
        )
        source, at_source = net.device(1)
        await at_source.read()
        wire = Failing()
        broken = ws.DeviceSocket(placement(0xA02), wire, FIXED_NOW)  # type: ignore[arg-type]
        serving = asyncio.ensure_future(StreamService._serve(hub, broken, 30.0))  # type: ignore[arg-type]
        net.tasks.append(serving)
        wire.opens(1)
        await settle(50)
        await net.send(source, "run.open", 1, "source")  # its `run.paired` is the frame that cannot be sent
        net.answering.clear()
        await settle()
        assert reasons(at_source.of(1)) == ["target_left"]
        assert not serving.done()
        wire.opens(2)
        await settle()
        net.answering.set()
        await serving
        assert net.channels.transfers == {}
        assert all(end.sink is not broken for end in net.channels.ends)
        assert broken.close_code == ws.INTERNAL

    run(body)
