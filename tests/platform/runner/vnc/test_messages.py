"""U-RUN-vnc (messages): the messages of `agent_runner.vnc.messages` over the records of a tunnel (ADR-5285) - a message
with its bytes, also when one record carries both, the end of a direction, and every form that is refused."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from agent_runner.vnc import messages
from agent_runner.vnc.messages import Channel, ChannelEnded
from agent_runner.vnc.tunnel import CLIENT, DEVICE, Tunnel, TunnelBroken, new_key

REQUEST = "01930060-0000-7000-8000-000000000311"


class Line:
    """A socket whose records the other end reads."""

    def __init__(self) -> None:
        self.records: list[bytes] = []

    async def send(self, record: bytes) -> None:
        self.records.append(record)

    async def recv(self) -> bytes:
        return self.records.pop(0)


def ends() -> tuple[Line, Tunnel, Channel]:
    """The line, the sealing end of the tool and the channel of the device that reads it."""
    key, line = new_key(), Line()
    return line, Tunnel(key, REQUEST, CLIENT), Channel(line, Tunnel(key, REQUEST, DEVICE))


def framed(body: bytes) -> bytes:
    return len(body).to_bytes(messages.LENGTH_BYTES, "big") + body


async def rest(channel: Channel, size: int) -> bytes:
    return b"".join([piece async for piece in channel.read(size)])


def test_a_record_may_carry_a_message_and_its_bytes() -> None:
    async def main() -> None:
        line, tool, channel = ends()
        line.records = [tool.seal(framed(b'{"a":1}') + b"AB"), tool.seal(b"C" + framed(b"{}")), tool.seal(b"")]
        assert await channel.receive() == {"a": 1}
        assert await rest(channel, 3) == b"ABC"
        assert await channel.receive() == {}
        with pytest.raises(ChannelEnded):
            await channel.receive()

    asyncio.run(main())


def test_a_message_and_its_bytes_arrive_as_they_were_sent() -> None:
    async def main() -> None:
        key, line = new_key(), Line()
        tool, device = Channel(line, Tunnel(key, REQUEST, CLIENT)), Channel(line, Tunnel(key, REQUEST, DEVICE))
        message: dict[str, Any] = {"text": "ü" * 50_000}
        data = bytes(range(256)) * 700
        await tool.send(message)
        await tool.write(data)
        await tool.end()
        assert await device.receive() == message
        assert await rest(device, len(data)) == data
        with pytest.raises(ChannelEnded):
            await device.receive()

    asyncio.run(main())


@pytest.mark.parametrize(
    "record",
    [framed(b"no json"), framed(b"[1]"), (messages.MESSAGE_MAX + 1).to_bytes(messages.LENGTH_BYTES, "big")],
)
def test_what_is_no_message_breaks_the_tunnel(record: bytes) -> None:
    async def main() -> None:
        line, tool, channel = ends()
        line.records = [tool.seal(record)]
        with pytest.raises(TunnelBroken):
            await channel.receive()

    asyncio.run(main())


def test_a_message_over_the_limit_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages, "MESSAGE_MAX", 8)
    line, _tool, channel = ends()
    with pytest.raises(ValueError, match="too large"):
        asyncio.run(channel.send(json.loads('{"long": "text"}')))
    assert line.records == []
