"""U-HUB-vnc (relay): the pairing and copying of a VNC tunnel's two ends in memory (ADR-106 section 3) - one end per
side, `{"type":"paired"}` to both, binary records unchanged in both directions, the end reasons, the limits and the
audit rows without content."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from typing import Any

import pytest

from agent_hub.vnc import relay
from agent_hub.vnc.relay import CLIENT, DEVICE, PAIRED, RECORD_MAX, Tunnels

REQUEST = uuid.UUID("01930060-0000-7000-8000-000000000101")


class FakeEnd:
    """One WebSocket end: `incoming` is what its peer program sends, `sent` what the hub sent to it."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[Mapping[str, Any]] = asyncio.Queue()
        self.sent: list[object] = []
        self.accepted = False
        self.closed: int | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> Mapping[str, Any]:
        return await self.incoming.get()

    async def send_text(self, data: str) -> None:
        self.sent.append(data)

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)

    async def close(self, code: int = 1000) -> None:
        if self.closed is None:
            self.closed = code
        self.incoming.put_nowait({"type": "websocket.disconnect"})

    def push(self, data: bytes | str) -> None:
        key = "bytes" if isinstance(data, bytes) else "text"
        self.incoming.put_nowait({"type": "websocket.receive", key: data})


class Audits:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, object]]] = []

    async def __call__(self, action: str, detail: Mapping[str, int | str]) -> None:
        self.rows.append((action, dict(detail)))


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


async def _until(condition: Any) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("condition not reached")


def test_both_ends_are_paired_and_records_pass_unchanged() -> None:
    async def main() -> None:
        clock, audits = Clock(), Audits()
        tunnels = Tunnels(clock=clock)
        client, device = FakeEnd(), FakeEnd()
        first = asyncio.ensure_future(tunnels.run(CLIENT, client, REQUEST, seconds=60, audit=audits))
        await _until(lambda: client.accepted)
        assert client.sent == []
        assert audits.rows == []
        second = asyncio.ensure_future(tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits))
        await _until(lambda: client.sent == [PAIRED] and device.sent == [PAIRED])
        assert audits.rows == [("vnc.connect", {})]
        device.push(b"RFB 003.008\n")
        client.push(b"\x01" * RECORD_MAX)
        await _until(lambda: len(client.sent) == 2 and len(device.sent) == 2)
        assert client.sent[1] == b"RFB 003.008\n"
        assert device.sent[1] == b"\x01" * RECORD_MAX
        clock.now = 107.9
        client.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.gather(first, second)
        assert device.closed == 1000
        assert audits.rows[-1] == ("vnc.close", {"reason": "client_left", "seconds": 7, "bytes": 12 + RECORD_MAX})
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_the_close_of_a_tunnel_is_told_once_after_its_row() -> None:
    """With the detail of the connect row, also when the end that did not name it writes the close row; a tunnel that
    was never paired has no close."""

    async def main() -> None:
        tunnels, audits = Tunnels(pair_seconds=0.2), Audits()
        told: list[tuple[dict[str, object], str]] = []

        def closed(detail: Mapping[str, int | str]) -> None:
            told.append((dict(detail), audits.rows[-1][0]))

        async def held(side: str, end: FakeEnd, connect: Mapping[str, str] | None = None) -> None:
            await tunnels.run(side, end, REQUEST, seconds=60, audit=audits, connect=connect, closed=closed)

        await held(CLIENT, FakeEnd(), {"session_id": "alone"})
        assert told == []
        client, device = FakeEnd(), FakeEnd()
        ends = [
            asyncio.ensure_future(held(CLIENT, client, {"session_id": "named"})),
            asyncio.ensure_future(held(DEVICE, device)),
        ]
        await _until(lambda: device.sent == [PAIRED])
        client.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.gather(*ends)
        assert told == [({"session_id": "named"}, "vnc.close")]

    asyncio.run(main())


def test_a_second_end_of_the_same_side_is_refused() -> None:
    async def main() -> None:
        tunnels, audits = Tunnels(pair_seconds=0.2), Audits()
        first, second = FakeEnd(), FakeEnd()
        waiting = asyncio.ensure_future(tunnels.run(CLIENT, first, REQUEST, seconds=60, audit=audits))
        await _until(lambda: first.accepted)
        await tunnels.run(CLIENT, second, REQUEST, seconds=60, audit=audits)
        assert (second.accepted, second.closed) == (False, relay.POLICY_VIOLATION)
        await waiting  # nobody joined: the end leaves after the pairing time
        assert first.sent == []
        assert first.closed == 1000
        assert audits.rows == []
        assert tunnels.pairs == {}

    asyncio.run(main())


def _broken(record: bytes | str, reason: str) -> None:
    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()
        client, device = FakeEnd(), FakeEnd()
        ends = [
            asyncio.ensure_future(tunnels.run(CLIENT, client, REQUEST, seconds=60, audit=audits)),
            asyncio.ensure_future(tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits)),
        ]
        await _until(lambda: device.sent == [PAIRED])
        device.push(record)
        await asyncio.gather(*ends)
        assert client.sent == [PAIRED]  # nothing of the broken record reached the client
        assert audits.rows[-1][1]["reason"] == reason

    asyncio.run(main())


def test_a_text_record_or_a_record_too_large_ends_the_tunnel() -> None:
    _broken("hello", "record_invalid")
    _broken(b"\x00" * (RECORD_MAX + 1), "record_too_large")


def test_the_tunnel_ends_at_the_requests_expiry() -> None:
    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()
        client, device = FakeEnd(), FakeEnd()
        await asyncio.gather(
            tunnels.run(CLIENT, client, REQUEST, seconds=0.2, audit=audits),
            tunnels.run(DEVICE, device, REQUEST, seconds=0.2, audit=audits),
        )
        assert audits.rows[-1][1]["reason"] == "expired"

    asyncio.run(main())


class Eager(FakeEnd):
    """A program that writes the moment it is told of the pairing (an SSH client's version line, ADR-544)."""

    async def send_text(self, data: str) -> None:
        await super().send_text(data)
        self.push(b"SSH-2.0-OpenSSH_9.6\r\n")
        await asyncio.sleep(0)


def test_a_record_sent_right_after_the_pairing_message_is_handed_on() -> None:
    """The waiting end is told of the pairing before the hub marks the pair ready; what it sends at once is no early
    record and reaches the other end, after that end's own pairing message."""

    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()
        client, device = Eager(), FakeEnd()
        texts = {CLIENT: '{"type":"paired","access":"write"}', DEVICE: '{"type":"paired","access":"write"}'}
        waiting = asyncio.ensure_future(
            tunnels.run(CLIENT, client, REQUEST, seconds=60, audit=audits, texts=texts, connect={"access": "write"},
                        prefix="terminal")
        )  # fmt: skip
        await _until(lambda: client.accepted)
        joining = asyncio.ensure_future(
            tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits, prefix="terminal")
        )
        await _until(lambda: len(device.sent) == 2)
        assert device.sent == [texts[DEVICE], b"SSH-2.0-OpenSSH_9.6\r\n"]
        assert client.sent == [texts[CLIENT]]
        client.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.gather(waiting, joining)
        assert [action for action, _ in audits.rows] == ["terminal.connect", "terminal.close"]
        assert audits.rows[0][1] == {"access": "write"}

    asyncio.run(main())


def test_two_ends_that_leave_at_once_write_one_close_row() -> None:
    """Closing an end takes time, so the clean-ups of both ends overlap; the tunnel still closes once in the audit."""

    class Closing(FakeEnd):
        async def close(self, code: int = 1000) -> None:
            await asyncio.sleep(0.01)
            await super().close(code)

    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()
        client, device = Closing(), Closing()
        ends = [
            asyncio.ensure_future(tunnels.run(side, end, REQUEST, seconds=60, audit=audits))
            for side, end in ((CLIENT, client), (DEVICE, device))
        ]
        await _until(lambda: client.sent == [PAIRED] and device.sent == [PAIRED])
        for end in (client, device):
            end.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(asyncio.gather(*ends), 5)
        assert [action for action, _ in audits.rows] == ["vnc.connect", "vnc.close"]
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_an_end_that_leaves_while_the_other_joins_or_whose_pairing_never_ends_is_let_go() -> None:
    async def main() -> None:
        tunnels = Tunnels()
        end = FakeEnd()
        pair = relay.Pair(REQUEST)
        pair.ends[CLIENT], pair.ends[DEVICE] = end, FakeEnd()
        end.incoming.put_nowait({"type": "websocket.disconnect"})
        assert await tunnels._paired(end, pair, 1) == (False, None)  # left, not a record
        end.push(b"data")
        assert await tunnels._paired(end, pair, 0.05) == (False, None)  # the pairing never completed
        alone = relay.Pair(REQUEST)
        alone.ends[CLIENT] = end
        end.push(b"early")
        assert await tunnels._paired(end, alone, 1) == (False, None)  # sent before anybody joined

    asyncio.run(main())


def test_a_record_after_the_other_end_left_is_dropped() -> None:
    async def main() -> None:
        tunnels, _audits = Tunnels(), Audits()
        client, device = FakeEnd(), FakeEnd()
        pair = relay.Pair(REQUEST)
        tunnels.pairs[REQUEST] = pair
        pair.ends[DEVICE] = device
        pair.ready.set()
        device.push(b"late")
        pair.ends.pop(DEVICE)
        await tunnels._copy(DEVICE, device, pair)
        assert pair.reason == "client_left"
        assert client.sent == []

    asyncio.run(main())


def test_a_tunnel_ends_with_the_key_that_holds_its_client_end() -> None:
    """ADR-106 section 3b: a revoked agent keeps no open screen - both ends are closed, a record it still sends is not
    copied, and a tunnel of another key goes on."""

    async def main() -> None:
        tunnels, audits, kept = Tunnels(), Audits(), Audits()
        other = uuid.UUID("01930060-0000-7000-8000-000000000102")
        ends = {name: FakeEnd() for name in ("client", "device", "other_client", "other_device")}
        running = [
            asyncio.ensure_future(run)
            for run in (
                tunnels.run(CLIENT, ends["client"], REQUEST, seconds=60, audit=audits, key="agent-1"),
                tunnels.run(DEVICE, ends["device"], REQUEST, seconds=60, audit=audits),
                tunnels.run(CLIENT, ends["other_client"], other, seconds=60, audit=kept, key="agent-2"),
                tunnels.run(DEVICE, ends["other_device"], other, seconds=60, audit=kept),
            )
        ]
        await _until(lambda: all(end.sent == [PAIRED] for end in ends.values()))
        tunnels.close_keys({"agent-1", "agent-3"})
        ends["client"].push(b"input after the revocation")
        await asyncio.gather(*running[:2])
        assert (ends["client"].closed, ends["device"].closed) == (relay.POLICY_VIOLATION, relay.POLICY_VIOLATION)
        assert ends["device"].sent == [PAIRED]
        assert audits.rows[-1] == ("vnc.close", {"reason": "key_ended", "seconds": 0, "bytes": 0})
        ends["other_client"].push(b"input")
        await _until(lambda: ends["other_device"].sent == [PAIRED, b"input"])
        ends["other_client"].incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.gather(*running[2:])
        assert kept.rows[-1][1]["reason"] == "client_left"
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_a_key_that_ended_while_its_end_was_being_opened_or_waited_holds_nothing() -> None:
    async def main() -> None:
        clock, audits = Clock(), Audits()
        tunnels = Tunnels(clock=clock)
        waiting = FakeEnd()
        held = asyncio.ensure_future(tunnels.run(CLIENT, waiting, REQUEST, seconds=60, audit=audits, key="agent-1"))
        await _until(lambda: waiting.accepted)
        tunnels.close_keys(["agent-1"])
        await asyncio.wait_for(held, 5)
        late, device = FakeEnd(), FakeEnd()
        joining = asyncio.ensure_future(tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits))
        await _until(lambda: device.accepted)
        await asyncio.wait_for(tunnels.run(CLIENT, late, REQUEST, seconds=60, audit=audits, key="agent-1"), 5)
        await asyncio.wait_for(joining, 5)
        assert (waiting.sent, late.sent, device.sent) == ([], [], [])
        assert [end.closed for end in (waiting, late, device)] == [relay.POLICY_VIOLATION] * 3
        assert audits.rows == []
        assert tunnels.pairs == {}
        clock.now += relay.PAIR_SECONDS
        tunnels.close_keys(["agent-2"])
        assert set(tunnels.ended) == {"agent-2"}

    asyncio.run(main())


def test_after_a_gap_a_tunnel_is_paired_only_when_its_key_is_confirmed() -> None:
    """The word of a revocation may be lost in a gap of the live bus while an end is still on its way or waits: the key
    is looked up again before the pairing, whichever end comes last, and once more when a gap falls into the lookup."""

    async def main() -> None:
        clock, asked = Clock(), [0]
        tunnels = Tunnels(clock=clock)
        answers: list[Any] = []

        async def valid() -> bool:
            asked[0] += 1
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if callable(answer):
                answer()
                await asyncio.sleep(0.02)
                return True
            return bool(answer)

        async def pair(first: str, *found: Any) -> tuple[bool, list[int | None]]:
            """Whether both ends were told of their pairing, and the codes both were closed with then."""
            answers[:] = found
            audits, ends = Audits(), {CLIENT: FakeEnd(), DEVICE: FakeEnd()}
            running = []
            for side in (first, relay.OTHER[first]):
                named: dict[str, Any] = {"key": "agent-1", "valid": valid} if side == CLIENT else {}
                run = tunnels.run(side, ends[side], REQUEST, seconds=60, audit=audits, **named)
                running.append(asyncio.ensure_future(run))
                await _until(lambda side=side: ends[side].accepted)
            await _until(lambda: all(end.sent for end in ends.values()) or all(run.done() for run in running))
            told = [end.sent for end in ends.values()] == [[PAIRED], [PAIRED]]
            assert told or [end.sent for end in ends.values()] == [[], []]
            codes = [end.closed for end in ends.values()]
            ends[CLIENT].incoming.put_nowait({"type": "websocket.disconnect"})
            await asyncio.wait_for(asyncio.gather(*running), 5)
            assert answers == []
            assert tunnels.pairs == {}
            assert bool(audits.rows) == told
            return told, codes

        refused = (False, [relay.POLICY_VIOLATION] * 2)
        assert await pair(CLIENT) == (True, [None, None])  # no gap: nothing is looked up
        tunnels.gap()
        for first in (CLIENT, DEVICE):
            assert await pair(first, False) == refused
            assert await pair(first, RuntimeError("no connection")) == refused
            assert await pair(first, True) == (True, [None, None])
        assert await pair(CLIENT, tunnels.gap, True) == (True, [None, None])
        assert await pair(CLIENT, tunnels.gap, False) == refused
        assert await pair(CLIENT, lambda: tunnels.close_keys(["agent-1"])) == refused
        tunnels.ended.clear()

        def leave() -> None:
            waiting: Any = tunnels.pairs[REQUEST].ends[CLIENT]
            waiting.incoming.put_nowait({"type": "websocket.disconnect"})

        # the waiting end leaves during the lookup: the other one is let go
        assert not (await pair(CLIENT, leave))[0]
        before = asked[0]
        clock.now += 2 * relay.PAIR_SECONDS
        assert await pair(CLIENT) == (True, [None, None])  # every end of before the gap has left by now
        assert asked[0] == before

    asyncio.run(main())


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("first", [CLIENT, DEVICE])
def test_an_end_that_comes_back_during_the_lookup_of_the_old_one_is_paired_anew(first: str, answer: bool) -> None:
    """The waiting end leaves while the key is looked up, and a new one of its side comes at once: whatever the old
    lookup answers, it neither pairs nor closes the new end, which waits for a new other end."""

    async def main() -> None:
        tunnels, audits, second = Tunnels(), Audits(), relay.OTHER[first]
        tunnels.gap()
        asked, release = [0], asyncio.Event()

        async def blocked() -> bool:
            asked[0] += 1
            await release.wait()
            return answer

        async def confirmed() -> bool:
            return True

        def run(side: str, end: FakeEnd, valid: relay.Valid) -> asyncio.Future[None]:
            named: dict[str, Any] = {"key": "agent-1", "valid": valid} if side == CLIENT else {}
            return asyncio.ensure_future(tunnels.run(side, end, REQUEST, seconds=60, audit=audits, **named))

        left, joining, back, other = FakeEnd(), FakeEnd(), FakeEnd(), FakeEnd()
        old = [run(first, left, blocked)]
        await _until(lambda: left.accepted)
        old.append(run(second, joining, blocked))
        await _until(lambda: asked == [1])
        left.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(old[0], 5)
        assert joining.closed == 1000  # let go with the end that left
        new = [run(first, back, confirmed)]
        await _until(lambda: back.accepted)
        release.set()
        await asyncio.wait_for(old[1], 5)
        assert (joining.sent, back.sent, back.closed, audits.rows) == ([], [], None, [])
        new.append(run(second, other, confirmed))
        await _until(lambda: back.sent == [PAIRED] and other.sent == [PAIRED])
        back.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(asyncio.gather(*new), 5)
        assert [action for action, _ in audits.rows] == ["vnc.connect", "vnc.close"]
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_an_end_accepted_while_the_other_leaves_or_beside_one_of_its_side_joins_the_pair_of_then() -> None:
    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()

        class Slow(FakeEnd):
            def __init__(self) -> None:
                super().__init__()
                self.release = asyncio.Event()
                self.asked = False

            async def accept(self) -> None:
                self.asked = True
                await self.release.wait()
                await super().accept()

        def run(side: str, end: FakeEnd) -> asyncio.Future[None]:
            return asyncio.ensure_future(tunnels.run(side, end, REQUEST, seconds=60, audit=audits))

        left, slow, client, beside = FakeEnd(), Slow(), Slow(), Slow()
        gone = run(CLIENT, left)
        await _until(lambda: left.accepted)
        # the device's end is being accepted while the client's leaves
        joining = run(DEVICE, slow)
        await _until(lambda: slow.asked)
        left.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(gone, 5)
        slow.release.set()
        await _until(lambda: slow.accepted)
        # two clients come at once: the first accepted one is paired, the other one refused
        clients = [run(CLIENT, client), run(CLIENT, beside)]
        await _until(lambda: client.asked and beside.asked)
        client.release.set()
        await _until(lambda: client.sent == [PAIRED] and slow.sent == [PAIRED])
        beside.release.set()
        await asyncio.wait_for(clients[1], 5)
        assert (beside.sent, beside.closed) == ([], relay.POLICY_VIOLATION)
        assert (client.closed, slow.closed) == (None, None)
        client.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(asyncio.gather(clients[0], joining), 5)
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_a_device_that_joins_a_client_whose_key_just_ended_is_not_paired() -> None:
    """The revoked client end is still registered when the device's end arrives, which names no key of its own."""

    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()
        client, device = FakeEnd(), FakeEnd()
        held = asyncio.ensure_future(tunnels.run(CLIENT, client, REQUEST, seconds=60, audit=audits, key="agent-1"))
        await _until(lambda: client.accepted)
        tunnels.close_keys(["agent-1"])
        assert CLIENT in tunnels.pairs[REQUEST].ends
        await asyncio.wait_for(tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits), 5)
        await asyncio.wait_for(held, 5)
        assert (client.sent, device.sent) == ([], [])
        assert (client.closed, device.closed) == (relay.POLICY_VIOLATION, relay.POLICY_VIOLATION)
        assert audits.rows == []
        assert tunnels.pairs == {}

    asyncio.run(main())


def test_a_key_that_ends_while_the_waiting_end_is_told_of_the_pairing_pairs_nothing() -> None:
    async def main() -> None:
        tunnels, audits = Tunnels(), Audits()

        class Told(FakeEnd):
            async def send_text(self, data: str) -> None:
                await super().send_text(data)
                tunnels.close_keys(["agent-1"])

        client, device = Told(), FakeEnd()
        held = asyncio.ensure_future(tunnels.run(CLIENT, client, REQUEST, seconds=60, audit=audits, key="agent-1"))
        await _until(lambda: client.accepted)
        await asyncio.wait_for(tunnels.run(DEVICE, device, REQUEST, seconds=60, audit=audits), 5)
        await asyncio.wait_for(held, 5)
        assert device.sent == []
        assert audits.rows == []
        assert tunnels.pairs == {}

    asyncio.run(main())
