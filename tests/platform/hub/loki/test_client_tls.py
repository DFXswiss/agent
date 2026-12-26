"""The hub's client at the log store over real TLS (ADR-775 section 4, ADR-1191): the certificate bundle is loaded once
per process, not once per query, and a store whose certificate is not trusted is still refused."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import certifi
import httpx
import pytest

from agent_doubles.mail.testca import DoubleCA
from agent_hub.config import LokiLogin
from agent_hub.loki import client

BODY = b'{"status":"success","data":{"resultType":"streams","result":[]}}'


@pytest.fixture
def ca(tmp_path: Path) -> DoubleCA:
    return DoubleCA.create(tmp_path / "ca", ["localhost"])


@pytest.fixture(autouse=True)
def fresh_context() -> Iterator[None]:
    """The context of another test's trust is neither used here nor left behind."""
    client.tls_context.cache_clear()
    yield
    client.tls_context.cache_clear()


async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(BODY) + BODY)
        await writer.drain()
    finally:
        writer.close()


def queries(ca: DoubleCA, count: int) -> list[tuple[int, bytes]]:
    """`count` queries, one after the other, at a store with the certificate of `ca`."""

    async def run() -> list[tuple[int, bytes]]:
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=ca.server_context())
        async with server:
            port = server.sockets[0].getsockname()[1]
            login = LokiLogin(f"https://localhost:{port}", "hub", "a-password-of-the-test")
            return [await client.fetch(login, {"query": "{}"}) for _ in range(count)]

    return asyncio.run(run())


def test_the_certificate_bundle_is_loaded_once_for_every_query(ca: DoubleCA, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(ca.ca_file))
    loaded: list[Any] = []
    real = ssl.SSLContext.load_verify_locations

    def load(self: ssl.SSLContext, *args: Any, **kwargs: Any) -> None:
        loaded.append((args, kwargs))
        real(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, "load_verify_locations", load)
    assert queries(ca, 3) == [(200, BODY)] * 3
    assert len(loaded) == 1


def test_a_store_with_a_certificate_nobody_trusts_is_refused(ca: DoubleCA, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", certifi.where())
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        queries(ca, 1)
