"""Messages over an encrypted tunnel (ADR-5285): what the person's tool and the device say to each other for
`browser.operate`, on the records of `agent_runner.vnc.tunnel`.

A message is a 4-byte big-endian length, that many bytes of one JSON object (at most `MESSAGE_MAX`) and then the raw
bytes the message announces, which the receiver reads with `Channel.read`. An empty record ends a direction
(`ChannelEnded`). Both ends use this module; nothing of a message is stored or logged by either.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping
from typing import Any

from agent_runner.vnc.tunnel import CHUNK, Socket, Tunnel, TunnelBroken

LENGTH_BYTES = 4
MESSAGE_MAX = 4 * 1024 * 1024
"""The largest JSON part of a message: an answer holds a snapshot and a result of 24000 characters each and the tabs;
a batch of steps comes as one message per step."""


class ChannelEnded(Exception):
    """The other side ended its direction (an empty record)."""


class Channel:
    """One end of the conversation over `socket` with the records of `tunnel`."""

    def __init__(self, socket: Socket, tunnel: Tunnel) -> None:
        self.socket = socket
        self.tunnel = tunnel
        self.held = bytearray()

    async def write(self, data: bytes) -> None:
        """Send raw bytes (those a message announced)."""
        for start in range(0, len(data), CHUNK):
            await self.socket.send(self.tunnel.seal(data[start : start + CHUNK]))

    async def send(self, message: Mapping[str, Any]) -> None:
        body = json.dumps(dict(message), ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace")
        if len(body) > MESSAGE_MAX:
            raise ValueError("message too large")
        await self.write(len(body).to_bytes(LENGTH_BYTES, "big") + body)

    async def end(self) -> None:
        """End this direction."""
        await self.socket.send(self.tunnel.seal(b""))

    async def _more(self) -> None:
        chunk = self.tunnel.open(await self.socket.recv())
        if not chunk:
            raise ChannelEnded
        self.held += chunk

    async def _take(self, size: int) -> bytes:
        while len(self.held) < size:
            await self._more()
        taken = bytes(self.held[:size])
        del self.held[:size]
        return taken

    async def receive(self) -> dict[str, Any]:
        """The next message (`TunnelBroken` for one that is no JSON object or too large)."""
        size = int.from_bytes(await self._take(LENGTH_BYTES), "big")
        if size > MESSAGE_MAX:
            raise TunnelBroken("message_invalid")
        try:
            message = json.loads(await self._take(size))
        except (ValueError, RecursionError):
            raise TunnelBroken("message_invalid") from None
        if not isinstance(message, dict):
            raise TunnelBroken("message_invalid")
        return message

    async def read(self, size: int) -> AsyncGenerator[bytes]:
        """The next `size` raw bytes in pieces."""
        left = size
        while left:
            if not self.held:
                await self._more()
            piece = bytes(self.held[:left])
            del self.held[:left]
            left -= len(piece)
            yield piece
