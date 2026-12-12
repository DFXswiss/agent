"""Fixtures of the MTProto double suites: a started double with one account, the Telethon client as the executor
configures it, and a raw transport client for protocol edge cases.

Telethon keeps its trusted RSA keys in a module-wide table; `telethon.crypto.rsa.add_key` registers the double's key
once per test process (the double's key is the same for every double of the process).
"""

from __future__ import annotations

import asyncio
import socket
import struct
import zlib
from collections.abc import Callable, Coroutine, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from telethon import TelegramClient
from telethon.crypto import rsa
from telethon.sessions import StringSession

from agent_doubles.mtproto.api import Account, Peer
from agent_doubles.mtproto.double import MtprotoDouble

PHONE = "+999 66 0000001"
CODE = "24680"
# Exactly the options of the executor of telegram.find and telegram.send.
CLIENT_OPTIONS: dict[str, Any] = {
    "receive_updates": False,
    "auto_reconnect": False,
    "connection_retries": 0,
    "request_retries": 1,
    "flood_sleep_threshold": 0,
    "timeout": 10,
}


def run[T](coroutine: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coroutine)


@dataclass
class World:
    """A started double, its account and the peers of that account."""

    double: MtprotoDouble
    account: Account
    bob: Peer
    group: Peer
    news: Peer
    team: Peer

    def client(self, session: str | None = None, *, api_id: int | None = None) -> Any:
        """A Telethon client with the executor's options (a new signed-in session unless `session` is given)."""
        text = self.double.session_string(self.account) if session is None else session
        app = self.double.api_id if api_id is None else api_id
        return TelegramClient(StringSession(text), app, self.double.api_hash, **CLIENT_OPTIONS)

    def fresh_client(self, *, api_hash: str | None = None) -> Any:
        """A client with an empty session pointed at the double (it creates a new auth key).

        Telethon points an empty session at Telegram's own data center, so the address is set first.
        """
        session = StringSession()
        session.set_dc(self.double.dc_id, self.double.host, self.double.port)
        app_hash = self.double.api_hash if api_hash is None else api_hash
        return TelegramClient(session, self.double.api_id, app_hash, **CLIENT_OPTIONS)


@pytest.fixture
def double() -> Iterator[MtprotoDouble]:
    with MtprotoDouble() as started:
        rsa.add_key(started.rsa_public_pem(), old=False)
        yield started


@pytest.fixture
def world(double: MtprotoDouble) -> World:
    account = double.add_account(user_id=4242, first_name="Alice", username="alice_example", phone=PHONE, code=CODE)
    bob = double.add_peer(account, "user", 501, "Bob", username="bob_example")
    group = double.add_peer(account, "chat", 601, "Book club")
    news = double.add_peer(account, "channel", 701, "News", username="news_example")
    team = double.add_peer(account, "supergroup", 801, "Team")
    return World(double, account, bob, group, news, team)


class Wire:
    """A raw client of the "full" transport."""

    def __init__(self, double: MtprotoDouble) -> None:
        self.sock = socket.create_connection((double.host, double.port), timeout=10)
        self.seq = 0

    def frame(self, payload: bytes, *, seq: int | None = None, crc: int | None = None) -> bytes:
        head = struct.pack("<ii", len(payload) + 12, self.seq if seq is None else seq)
        self.seq += 1
        return head + payload + struct.pack("<I", zlib.crc32(head + payload) if crc is None else crc)

    def send(self, payload: bytes, **kwargs: Any) -> None:
        self.sock.sendall(self.frame(payload, **kwargs))

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def plain(self, body: bytes) -> None:
        """An unencrypted message (auth key creation)."""
        self.send(bytes(8) + struct.pack("<qi", 1 << 40, len(body)) + body)

    def receive(self) -> bytes:
        head = self._exact(8)
        length = struct.unpack("<i", head[:4])[0]
        rest = self._exact(length - 8)
        assert zlib.crc32(head + rest[:-4]) == struct.unpack("<I", rest[-4:])[0]
        return rest[:-4]

    def _exact(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            assert chunk, "connection closed"
            data += chunk
        return data

    def closed(self) -> bool:
        """Whether the double ended the connection (orderly or with a reset)."""
        try:
            return self.sock.recv(1) == b""
        except ConnectionResetError:
            return True

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def wire(double: MtprotoDouble) -> Iterator[Callable[[], Wire]]:
    opened: list[Wire] = []

    def connect() -> Wire:
        client = Wire(double)
        opened.append(client)
        return client

    yield connect
    for client in opened:
        client.close()
