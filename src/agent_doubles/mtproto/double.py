"""The MTProto double: a Telegram data center on loopback for Telethon 1.46.0 (layer 233, TCP "full" transport).

A test registers the double's RSA key with Telethon once (``telethon.crypto.rsa.add_key(double.rsa_public_pem(),
old=False)``), then either creates an auth key against the double (``StringSession()`` with
``session.set_dc(double.dc_id, double.host, double.port)``, then ``send_code_request`` and ``sign_in``) or connects
with ``StringSession(double.session_string(account))``, a key that is already signed in.

The state lives in memory: accounts (`add_account`), their peers (`add_peer`) and messages (`add_message`), the
messages sent through the API (`sent`) and the journal of requests (`journal`, method names only). The fault hooks
`fail`, `drop`, `drop_after`, `transport_error`, `refuse_connections` and `revoke` reproduce what the executor must
survive; `add_dc` names a further data centre for a client told to move (``PHONE_MIGRATE_<dc>``).
"""

from __future__ import annotations

import base64
import ipaddress
import secrets
import socket
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

from agent_doubles.common.journal import Journal
from agent_doubles.mail.tcp import Connection, LineServer
from agent_doubles.mtproto.api import PEER_KINDS, Account, Message, Peer, Store
from agent_doubles.mtproto.connection import Faults, MtprotoConnection, Rule
from agent_doubles.mtproto.crypto import RsaKey, SrpPassword, server_key

DOUBLE_NAME = "mtproto"
DEFAULT_API_ID = 1000001
DEFAULT_API_HASH = "0123456789abcdef0123456789abcdef"  # not a secret: a placeholder the double compares
DEFAULT_DC_ID = 2


class MtprotoDouble:
    """A running MTProto double (see the module documentation)."""

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        api_id: int = DEFAULT_API_ID,
        api_hash: str = DEFAULT_API_HASH,
        dc_id: int = DEFAULT_DC_ID,
        clock: Callable[[], float] = time.time,
        journal_path: str | Path | None = None,
    ) -> None:
        self.store = Store(api_id=api_id, api_hash=api_hash, dc_id=dc_id, clock=clock)
        self.faults = Faults()
        self.journal_log = Journal(DOUBLE_NAME, journal_path)
        self.rsa: RsaKey = server_key()
        self._server = LineServer(self._connection, host, port)
        self.store.address = (self.host, self.port)

    def _connection(self, sock: socket.socket, server: LineServer) -> Connection:
        return MtprotoConnection(sock, server, store=self.store, faults=self.faults, journal=self.journal_log)

    # --- lifecycle --------------------------------------------------------------------------------------------

    @property
    def host(self) -> str:
        return self._server.host

    @property
    def port(self) -> int:
        return self._server.port

    @property
    def dc_id(self) -> int:
        return self.store.dc_id

    @property
    def api_id(self) -> int:
        return self.store.api_id

    @property
    def api_hash(self) -> str:
        return self.store.api_hash

    def start(self) -> Self:
        self._server.start()
        return self

    def stop(self) -> None:
        self._server.stop()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # --- keys -------------------------------------------------------------------------------------------------

    def rsa_public_pem(self) -> str:
        """The server key as PKCS#1 PEM, for ``telethon.crypto.rsa.add_key(pem, old=False)``."""
        return self.rsa.public_pem()

    def session_string(self, account: Account) -> str:
        """A Telethon StringSession (version 1) with a new auth key signed in as `account`."""
        key = secrets.token_bytes(256)
        with self.store.lock:
            self.store.register_key(key, account)
        ip = ipaddress.ip_address(self.host).packed
        packed = struct.pack(f">B{len(ip)}sH256s", self.dc_id, ip, self.port, key)
        return "1" + base64.urlsafe_b64encode(packed).decode("ascii")

    # --- accounts, peers, messages ----------------------------------------------------------------------------

    def add_account(
        self,
        *,
        user_id: int,
        first_name: str,
        phone: str,
        code: str,
        username: str | None = None,
        password: str | None = None,
    ) -> Account:
        """A new account; with `password` it has 2FA (the SRP verifier takes a PBKDF2 of 100000 rounds)."""
        account = Account(
            user_id, first_name, username, phone, code, None if password is None else SrpPassword(password)
        )
        with self.store.lock:
            self.store.accounts.append(account)
        return account

    def add_peer(self, account: Account, kind: str, peer_id: int, title: str, username: str | None = None) -> Peer:
        """A user (`title` is the first name), basic group (``chat``), ``channel`` or ``supergroup`` of `account`."""
        if kind not in PEER_KINDS:
            raise ValueError(f"kind must be one of {', '.join(PEER_KINDS)}")
        peer = Peer(kind, peer_id, title, username, 0 if kind == "chat" else secrets.randbits(63))
        with self.store.lock:
            account.peers[peer.key] = peer
        return peer

    def add_message(
        self,
        account: Account,
        peer: Peer | str,
        text: str,
        *,
        date: int | None = None,
        out: bool = False,
        from_id: int | None = None,
        reply_to: int | None = None,
        media: bool = False,
        service: bool = False,
    ) -> Message:
        """A message in the chat with `peer` (``"me"``: Saved Messages); `date` in seconds, default now.

        `reply_to` answers that message ID (``messageReplyHeader``), `media` attaches ``messageMediaUnsupported``,
        `service` stores a ``messageService`` that renames the chat to `text`. Without `from_id` a channel message is
        a post of the channel itself.
        """
        target = account.me if peer == "me" else peer
        assert isinstance(target, Peer)
        with self.store.lock:
            when = self.store.now() if date is None else date
            return self.store.add_message(
                account,
                target,
                text,
                date=when,
                out=out,
                from_id=from_id,
                reply_to=reply_to,
                media=media,
                service=service,
            )

    @staticmethod
    def peer_id(peer: Peer) -> int:
        """The marked ID Telethon's ``utils.get_peer_id`` gives: user ``id``, basic group ``-id``, channel and
        supergroup ``-(10**12 + id)``."""
        return peer.marked_id

    def sent(self, account: Account) -> list[dict[str, Any]]:
        """The messages sent through ``messages.sendMessage``, oldest first:
        ``{"peer": Peer, "text": str, "random_id": int, "reply_to": int | None}``."""
        with self.store.lock:
            return [dict(item) for item in account.sent]

    # --- fault hooks ------------------------------------------------------------------------------------------

    def fail(self, method: str, error_message: str, code: int = 400, times: int = 1) -> None:
        """The next `times` requests `method` (a TL name) answer ``rpc_error`` `code` `error_message`."""
        self.faults.add(Rule(method, "fail", times, code, error_message))

    def drop(self, method: str, times: int = 1, *, clean: bool = False) -> None:
        """The next `times` requests `method` reset the connection, unanswered and not executed; with `clean` the
        connection is closed cleanly instead (a FIN: the client reads the end of the stream)."""
        self.faults.add(Rule(method, "drop", times, clean=clean))

    def drop_after(self, method: str, times: int = 1, *, clean: bool = False) -> None:
        """The next `times` requests `method` are executed, then the connection is reset without the answer; with
        `clean` it is closed cleanly instead (a FIN)."""
        self.faults.add(Rule(method, "drop_after", times, clean=clean))

    def transport_error(
        self, method: str, code: int, times: int = 1, *, after: bool = False, framed: bool = False
    ) -> None:
        """The next `times` requests `method` answer Telegram's transport error ``-code`` (404 an unknown auth key,
        429 too many requests, 444 a refused connection) and the connection is closed - not executed, or executed
        first with `after`. The code goes as 12 raw bytes, or with `framed` as the 4 bytes of a transport packet."""
        action = "transport_after" if after else "transport"
        self.faults.add(Rule(method, action, times, code, framed=framed))

    def add_dc(self, dc_id: int) -> None:
        """``help.getConfig`` also names data centre `dc_id`, at the double's own address: a client told to move
        there (``PHONE_MIGRATE_<dc_id>``) reaches the double again."""
        with self.store.lock:
            self.store.other_dcs.append(dc_id)

    def refuse_connections(self, refuse: bool = True) -> None:
        """While on, every new TCP connection is reset at once."""
        self.faults.refusing = refuse

    def revoke(self, account: Account) -> None:
        """Every auth key signed in as `account` answers ``AUTH_KEY_UNREGISTERED`` until it signs in again."""
        with self.store.lock:
            self.store.revoke(account)

    # --- journal ----------------------------------------------------------------------------------------------

    def journal(self) -> list[str]:
        """The TL names of the requests in arrival order (``#xxxxxxxx`` for an unknown constructor)."""
        return [record["path"] for record in self.journal_log.records()]

    def records(self) -> list[dict[str, Any]]:
        """The journal in the common format (`agent_doubles.common.journal`); no request content."""
        return self.journal_log.records()
