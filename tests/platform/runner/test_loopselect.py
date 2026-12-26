"""The daemon's event loop never formats a socket to wait for it, and a guest socket takes a whole piece at once."""

from __future__ import annotations

import asyncio
import contextlib
import selectors
import shutil
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_runner import bulkio, httpshare, loopselect
from agent_runner.guestlink.client import GuestClient

SID = "01930005-0000-7000-8000-000000000001"


class Loud(socket.socket):
    """A socket that notes when it is formatted."""

    formatted = 0

    def __repr__(self) -> str:
        Loud.formatted += 1
        return super().__repr__()


@pytest.fixture
def pair() -> Iterator[tuple[Loud, socket.socket]]:
    ours, theirs = socket.socketpair()
    loud = Loud(fileno=ours.detach())
    loud.setblocking(False)
    Loud.formatted = 0
    with loud, theirs:
        yield loud, theirs


async def _wait_once(ours: socket.socket, theirs: socket.socket) -> bytes:
    loop = asyncio.get_running_loop()
    ready = loop.create_future()
    loop.add_reader(ours, ready.set_result, None)
    try:
        theirs.send(b"x")
        await asyncio.wait_for(ready, 5)
    finally:
        assert loop.remove_reader(ours)
    assert not loop.remove_reader(ours)
    return ours.recv(1)


def test_a_wait_for_a_socket_object_does_not_format_it(pair: tuple[Loud, socket.socket]) -> None:
    ours, theirs = pair
    with asyncio.Runner(loop_factory=loopselect.new_loop) as runner:
        assert runner.run(_wait_once(ours, theirs)) == b"x"
    assert Loud.formatted == 0


def test_the_selector_answers_like_the_one_it_replaces(pair: tuple[Loud, socket.socket]) -> None:
    ours, theirs = pair
    selector = loopselect.QuietSelector()
    with pytest.raises(KeyError):
        selector.get_key(ours)
    key = selector.register(ours, selectors.EVENT_READ, "data")
    number = ours.fileno()
    found = selector.get_map()
    assert (len(found), list(found), found[ours], found[number], found.get(theirs)) == (1, [number], key, key, None)
    assert selector.get_key(ours) == selector.get_key(number) == key
    ours.close()  # a closed socket is still found by the object, as before
    assert selector.get_key(ours) == key
    assert selector.unregister(ours) == key
    selector.close()
    assert selector.get_map() is None
    with pytest.raises(RuntimeError):
        selector.get_key(number)


def test_a_guest_socket_gets_large_buffers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every connection to a guest asks for buffers of one piece; the system may give less, never the default."""
    seen: list[tuple[int, int]] = []
    real = socket.socket.setsockopt

    class Noted(socket.socket):
        def setsockopt(self, *args: Any) -> None:
            seen.append((args[1], args[2]))
            real(self, *args)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError):
            await reader.readuntil(b"\r\n\r\n")
            await reader.readexactly(3 * bulkio.PIECE_BYTES)
            body = b'{"files":1,"bytes":3}'
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
        writer.close()

    async def pieces() -> Any:
        for _ in range(3):
            yield bytes(bulkio.PIECE_BYTES)

    async def body(path: str) -> dict[str, Any]:
        server = await asyncio.start_unix_server(answer, path)
        async with server:
            monkeypatch.setattr(socket, "socket", Noted)
            async with GuestClient(path, "token") as guest:
                return await guest.import_files(SID, "repos/a/b", pieces(), size=3 * bulkio.PIECE_BYTES)

    directory = Path(tempfile.mkdtemp(prefix="gb", dir="/tmp"))
    try:
        with asyncio.Runner(loop_factory=loopselect.new_loop) as runner:
            found = runner.run(body(str(directory / "g.sock")))
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    assert found == {"files": 1, "bytes": 3}
    assert httpshare.GUEST_BUFFER_BYTES == bulkio.PIECE_BYTES
    assert (socket.SO_SNDBUF, httpshare.GUEST_BUFFER_BYTES) in seen
    assert (socket.SO_RCVBUF, httpshare.GUEST_BUFFER_BYTES) in seen
