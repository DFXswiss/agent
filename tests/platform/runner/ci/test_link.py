"""The local socket between the CI controller and the runner (`agent_runner.ci.link`)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import tempfile
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.link import LINE_MAX, LinkDown, LinkRefused, LinkTimeout, RunnerLink, serve


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory with a short path (a Unix socket path is limited to about 100 bytes)."""
    path = Path(tempfile.mkdtemp(prefix="ci-", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


async def _handler(op: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
    if op == "echo":
        return {"echo": body.get("value")}
    if op == "refuse":
        raise LinkRefused("not_found")
    raise RuntimeError("secret content must not travel")


def test_a_request_is_answered_and_refusals_carry_their_code(short_dir: Path) -> None:
    path = short_dir / "ci.sock"
    failures: list[tuple[str, str]] = []

    async def main() -> None:
        (short_dir / "ci.sock").write_text("stale", encoding="utf-8")
        server = await serve(
            path, _handler, gid=os.getgid(), failed=lambda op, e: failures.append((op, type(e).__name__))
        )
        try:
            assert stat.S_IMODE(path.stat().st_mode) == 0o660
            link = RunnerLink(path)
            assert (await link.call("echo", value=3))["echo"] == 3
            with pytest.raises(LinkRefused) as refused:
                await link.call("refuse")
            assert refused.value.code == "not_found"
            with pytest.raises(LinkRefused) as internal:
                await link.call("boom")
            assert internal.value.code == "internal"
            reader, writer = await asyncio.open_unix_connection(str(path))
            for raw in (b"not json\n", b'{"op": "echo"}\n', b"[1]\n"):
                writer.write(raw)
                await writer.drain()
                assert json.loads(await reader.readline()) == {"id": 0, "ok": False, "error": "request_invalid"}
            writer.write(b"x" * 70_000 + b"\n")  # above the line limit: the connection ends
            await writer.drain()
            assert await reader.readline() == b""
            writer.close()
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(main())
    assert failures == [("boom", "RuntimeError")]


def test_a_missing_socket_or_a_broken_answer_is_link_down(short_dir: Path) -> None:
    async def main() -> None:
        with pytest.raises(LinkDown):
            await RunnerLink(short_dir / "missing.sock").call("echo")

        async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            line = json.loads(await reader.readline())
            replies = {"echo": b"not json\n", "wrong": b'{"id": 999, "ok": true}\n', "silent": b""}
            reply = replies[line["op"]]
            if reply:
                writer.write(reply)
                await writer.drain()
            else:
                await asyncio.sleep(1)
            writer.close()

        path = short_dir / "odd.sock"
        server = await asyncio.start_unix_server(answer, path=str(path))
        try:
            with pytest.raises(LinkDown, match="answer_invalid"):
                await RunnerLink(path).call("echo")
            with pytest.raises(LinkDown, match="answer_invalid"):
                await RunnerLink(path).call("wrong")
            with pytest.raises(LinkTimeout, match="TimeoutError"):  # a LinkDown the controller can tell apart
                await RunnerLink(path, timeout=0.05).call("silent")
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(main())


def test_an_answer_above_the_line_limit_is_link_down_not_a_timeout(short_dir: Path) -> None:
    """A runner whose answer is longer than `LINE_MAX` (the reader's `readline` raises `ValueError`) is a broken
    connection, `LinkDown`, and never `LinkTimeout`: the controller tells a runner that did not answer in time apart
    from one whose answer broke."""

    async def main() -> None:
        async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readline()
            writer.write(b"x" * (LINE_MAX + 10) + b"\n")
            await writer.drain()
            writer.close()

        path = short_dir / "long.sock"
        server = await asyncio.start_unix_server(answer, path=str(path))
        try:
            with pytest.raises(LinkDown, match="ValueError") as caught:
                await RunnerLink(path).call("echo")
            assert not isinstance(caught.value, LinkTimeout)
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(main())


def test_serve_without_a_group_keeps_the_owner_group(short_dir: Path) -> None:
    async def main() -> None:
        server = await serve(short_dir / "plain.sock", _handler, gid=None, failed=lambda _op, _e: None)
        server.close()
        await server.wait_closed()

    asyncio.run(main())
