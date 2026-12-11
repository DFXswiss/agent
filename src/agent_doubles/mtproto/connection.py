"""One client connection of the MTProto double: the TCP "full" transport, auth key creation and MTProto 2.0 messages.

Packets are ``length, seq, payload, crc32`` (little endian, ``seq`` counted per direction from 0). A payload starts
with the auth key ID: zero for the unencrypted messages of auth key creation (``req_pq_multi``, ``req_DH_params``,
``set_client_DH_params``), else the ID of a key the double knows; for an unknown key it answers the transport error
-404, as Telegram does. Encrypted messages may be ``msg_container`` and ``gzip_packed``; ``msgs_ack`` is read and not
answered. Every request is unwrapped from ``invokeWithLayer``, ``invokeWithoutUpdates`` and ``initConnection`` (whose
``api_id`` must be the double's) and answered with ``rpc_result``; ``ping`` and ``ping_delay_disconnect`` with
``pong``.

A malformed packet or message (bad checksum, sequence, msg_key, padding or TL) ends the connection. A drop (see
`Faults`) ends it with a TCP reset, so the client sees a reset connection rather than an orderly close; a transport
fault sends Telegram's transport error code (``-404``, ``-429``, ``-444``) first and then closes it.

The journal (`agent_doubles.common.journal`) gets one record per request: ``method`` ``MTPROTO``, ``path`` the TL
name of the innermost request (``#xxxxxxxx`` for an unknown constructor), ``status`` the error code (0 for an
answer), ``note`` the error message or the drop, ``wrappers`` the wrapping requests. No request content is kept.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import secrets
import socket
import struct
import threading
import time
import zlib
from dataclasses import dataclass
from typing import Any

from agent_doubles.common.journal import Entry, Journal
from agent_doubles.mail.tcp import Connection, LineServer
from agent_doubles.mtproto.api import AuthKey, RpcError, Store
from agent_doubles.mtproto.crypto import (
    DH_G,
    DH_PRIME,
    big_endian,
    ige_decrypt,
    ige_encrypt,
    message_keys,
    nonce_keys,
    server_key,
)
from agent_doubles.mtproto.tl import BY_ID, BY_NAME, Reader, TLError, encode

MAX_PACKET = 1 << 20
MSG_CONTAINER = 0x73F1F8DC
GZIP_PACKED = 0x3072CFA1
RPC_RESULT = 0xF35C6D01
MSGS_ACK = BY_NAME["msgs_ack"].id
WRAPPERS = ("invokeWithLayer", "invokeWithoutUpdates", "initConnection")
PINGS = ("ping", "ping_delay_disconnect")
# pq of auth key creation: the product of two primes below 2^31, as Telegram sends it (the client factorises it).
PQ_PRIMES = (1_000_000_007, 2_147_483_647)


class ProtocolError(ValueError):
    """The client broke the protocol; the connection ends."""


class Dropped(Exception):
    """A fault hook drops the connection: with a reset, or with a clean close (`clean`, a FIN); with `transport` the
    transport error code is sent first (`Rule.framed`), then the connection is closed cleanly."""

    def __init__(self, name: str, *, clean: bool = False, transport: int = 0, framed: bool = False) -> None:
        super().__init__(name)
        self.clean = clean or bool(transport)
        self.transport = transport
        self.framed = framed


@dataclass
class Rule:
    method: str
    action: str  # "fail", "drop", "drop_after", "transport" or "transport_after"
    left: int
    code: int = 0
    message: str = ""
    clean: bool = False
    """For "drop" and "drop_after": close the connection cleanly (FIN) instead of resetting it."""
    framed: bool = False
    """For "transport" and "transport_after": the code as a packet of the transport (length, seq, the 4 bytes, crc)
    instead of the 12 raw bytes ``-code`` three times, as Telegram has been seen to send them."""


class Faults:
    """The fault hooks of one double: rules per method, applied in the order they were added, and connection refusal."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rules: list[Rule] = []
        self.refusing = False

    def add(self, rule: Rule) -> None:
        if rule.left < 1:
            raise ValueError("times must be at least 1")
        with self._lock:
            self._rules.append(rule)

    def take(self, method: str) -> Rule | None:
        """The next rule for `method`, counted as used."""
        with self._lock:
            for rule in self._rules:
                if rule.method == method:
                    rule.left -= 1
                    if not rule.left:
                        self._rules.remove(rule)
                    return rule
        return None


@dataclass
class _Exchange:
    nonce: bytes
    server_nonce: bytes
    new_nonce: bytes = b""
    a: int = 0


class MtprotoConnection(Connection):
    """One client: reads packets until the client closes, a fault drops it or the protocol breaks."""

    def __init__(
        self, sock: socket.socket, server: LineServer, *, store: Store, faults: Faults, journal: Journal
    ) -> None:
        super().__init__(sock, server)
        self.store = store
        self.faults = faults
        self.journal = journal
        self._in_seq = 0
        self._out_seq = 0
        self._last_msg_id = 0
        self._content_seq = 0
        self._exchange: _Exchange | None = None
        self._key: AuthKey | None = None
        self._salt = bytes(8)
        self._session = bytes(8)

    def serve(self) -> None:
        if self.faults.refusing:
            self.abort()
            return
        try:
            while (payload := self.read_packet()) is not None:
                self.handle(payload)
        except Dropped as dropped:
            if dropped.transport:
                self.transport_error(dropped.transport, framed=dropped.framed)
            if dropped.clean:
                self.finish()
            else:
                self.abort()
        except ValueError:
            # A protocol error (ProtocolError, TLError, short IGE data): the connection ends.
            return

    def finish(self) -> None:
        """Close cleanly: shut both directions down (the client reads the end of the stream, a FIN), then close."""
        self.sock.shutdown(socket.SHUT_RDWR)
        self.reader.close()
        self.sock.close()

    def abort(self) -> None:
        """Close with a TCP reset (SO_LINGER 0)."""
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        self.reader.close()
        self.sock.close()

    # --- transport ------------------------------------------------------------------------------------------

    def read_packet(self) -> bytes | None:
        """The next payload, or None at the end of the stream."""
        head = self.read_exact(8)
        if len(head) < 8:
            return None
        length, seq = struct.unpack("<ii", head)
        if not 12 <= length <= MAX_PACKET or seq != self._in_seq:
            raise ProtocolError(f"bad packet header (length {length}, seq {seq})")
        rest = self.read_exact(length - 8)
        if len(rest) < length - 8:
            return None
        body = rest[:-4]
        if zlib.crc32(head + body) != struct.unpack("<I", rest[-4:])[0]:
            raise ProtocolError("bad checksum")
        self._in_seq += 1
        return body

    def send_packet(self, payload: bytes) -> None:
        head = struct.pack("<ii", len(payload) + 12, self._out_seq)
        self._out_seq += 1
        self.write(head + payload + struct.pack("<I", zlib.crc32(head + payload)))

    def transport_error(self, code: int, *, framed: bool) -> None:
        """Telegram's transport error `code` (404, 429, 444): ``-code`` as 4 bytes in a packet of the transport
        (`framed`), or raw in place of length, sequence and payload."""
        error = struct.pack("<i", -code)
        if framed:
            self.send_packet(error)
        else:
            self.write(error * 3)

    def _msg_id(self) -> int:
        now = time.time()
        msg_id = (int(now) << 32) | (int(now % 1 * 2**32) & ~3) | 1
        msg_id = max(msg_id, self._last_msg_id + 4)
        self._last_msg_id = msg_id
        return msg_id

    # --- messages -------------------------------------------------------------------------------------------

    def handle(self, payload: bytes) -> None:
        reader = Reader(payload)
        auth_key_id = reader.read(8)
        if auth_key_id == bytes(8):
            reader.read(8)  # msg_id
            body = reader.read(reader.unpack("<i"))
            obj = Reader(body).object()
            self.journal.close(self._record(obj["_"]))
            answer = encode(self.exchange(obj))
            self.send_packet(bytes(8) + struct.pack("<qi", self._msg_id(), len(answer)) + answer)
            return
        key = self.store.keys.get(auth_key_id)
        if key is None:
            self.send_packet(struct.pack("<i", -404))
            return
        msg_key = reader.read(16)
        aes_key, aes_iv = message_keys(key.key, msg_key, 0)
        plain = ige_decrypt(payload[24:], aes_key, aes_iv)
        if hashlib.sha256(key.key[88:120] + plain).digest()[8:24] != msg_key:
            raise ProtocolError("msg_key does not match")
        inner = Reader(plain)
        self._salt, self._session = inner.read(8), inner.read(8)
        msg_id = inner.unpack("<q")
        inner.read(4)  # seq_no
        self._key = key
        self.process(msg_id, inner.read(inner.unpack("<i")))

    def process(self, msg_id: int, body: bytes) -> None:
        reader = Reader(body)
        number = reader.peek_id()
        if number == MSG_CONTAINER:
            reader.read(4)
            for _ in range(reader.unpack("<i")):
                inner_id = reader.unpack("<q")
                reader.read(4)  # seq_no
                self.process(inner_id, reader.read(reader.unpack("<i")))
        elif number == GZIP_PACKED:
            reader.read(4)
            try:
                unpacked = gzip.decompress(reader.tl_bytes())
            except (OSError, EOFError, zlib.error) as exc:
                raise ProtocolError("bad gzip_packed") from exc
            self.process(msg_id, unpacked)
        elif number != MSGS_ACK:
            self.call(msg_id, reader)

    def send_message(self, body: bytes) -> None:
        """One encrypted, content-related message to the client."""
        assert self._key is not None  # only after a client message with this key
        auth_key = self._key.key
        seq = self._content_seq * 2 + 1
        self._content_seq += 1
        plain = self._salt + self._session + struct.pack("<qii", self._msg_id(), seq, len(body)) + body
        plain += os.urandom(-(len(plain) + 12) % 16 + 12)
        msg_key = hashlib.sha256(auth_key[96:128] + plain).digest()[8:24]
        aes_key, aes_iv = message_keys(auth_key, msg_key, 8)
        self.send_packet(self._key.key_id + msg_key + ige_encrypt(plain, aes_key, aes_iv))

    def _record(self, name: str, wrappers: list[str] | None = None) -> Entry:
        entry = self.journal.open("MTPROTO", name, "", {}, None)
        entry.extra["wrappers"] = wrappers or []
        return entry

    def call(self, msg_id: int, reader: Reader) -> None:
        """Answer one request (`reader` at its first constructor ID)."""
        name, wrappers, api_id = "#invalid", [], None
        args: dict[str, Any] = {}
        error: RpcError | None = None
        try:
            while True:
                number = reader.unpack("<I")
                constructor = BY_ID.get(number)
                if constructor is None:
                    name = f"#{number:08x}"
                    raise RpcError(400, "METHOD_INVALID")
                name = constructor.name
                if name not in WRAPPERS:
                    break
                fields = reader.fields(constructor, until="query")
                wrappers.append(name)
                api_id = fields.get("api_id", api_id)
            args = reader.fields(constructor)
        except RpcError as exc:
            error = exc
        except TLError:
            error = RpcError(400, "INPUT_REQUEST_INVALID")
        entry = self._record(name, wrappers)
        try:
            self._answer(msg_id, name, args=args, api_id=api_id, error=error, entry=entry)
        finally:
            self.journal.close(entry)

    def _answer(
        self,
        msg_id: int,
        name: str,
        *,
        args: dict[str, Any],
        api_id: int | None,
        error: RpcError | None,
        entry: Entry,
    ) -> None:
        assert self._key is not None
        rule = None if error is not None else self.faults.take(name)
        try:
            if error is not None:
                raise error
            if rule is not None and rule.action == "drop":
                entry.note = "closed" if rule.clean else "dropped"
                raise Dropped(name, clean=rule.clean)
            if rule is not None and rule.action == "transport":
                entry.note = f"transport error -{rule.code}"
                raise Dropped(name, transport=rule.code, framed=rule.framed)
            if rule is not None and rule.action == "fail":
                raise RpcError(rule.code, rule.message)
            if name in PINGS:
                reply = encode({"_": "pong", "msg_id": msg_id, "ping_id": args["ping_id"]})
            elif api_id is not None and api_id != self.store.api_id:
                raise RpcError(400, "API_ID_INVALID")
            else:
                with self.store.lock:
                    reply = struct.pack("<Iq", RPC_RESULT, msg_id) + self.store.call(name, args, self._key)
            if rule is not None and rule.action == "transport_after":  # executed, a transport error instead
                entry.note = f"transport error -{rule.code} after executing"
                raise Dropped(name, transport=rule.code, framed=rule.framed)
            if rule is not None:  # drop_after: executed, the answer is withheld
                entry.note = "closed after executing" if rule.clean else "dropped after executing"
                raise Dropped(name, clean=rule.clean)
            self.send_message(reply)
        except RpcError as exc:
            entry.status, entry.note = exc.code, exc.message
            failure = encode({"_": "rpc_error", "error_code": exc.code, "error_message": exc.message})
            self.send_message(struct.pack("<Iq", RPC_RESULT, msg_id) + failure)

    # --- auth key creation ----------------------------------------------------------------------------------

    def exchange(self, obj: dict[str, Any]) -> dict[str, Any]:
        """The answer to one unencrypted message of auth key creation."""
        if obj["_"] == "req_pq_multi":
            self._exchange = _Exchange(obj["nonce"], secrets.token_bytes(16))
            return {
                "_": "resPQ",
                "nonce": obj["nonce"],
                "server_nonce": self._exchange.server_nonce,
                "pq": big_endian(PQ_PRIMES[0] * PQ_PRIMES[1]),
                "server_public_key_fingerprints": [server_key().fingerprint],
            }
        state = self._exchange
        if state is None or obj.get("nonce") != state.nonce or obj.get("server_nonce") != state.server_nonce:
            raise ProtocolError(f"{obj['_']} outside of auth key creation")
        if obj["_"] == "req_DH_params":
            return self._dh_params(obj, state)
        if obj["_"] == "set_client_DH_params":
            return self._dh_gen(obj, state)
        raise ProtocolError(f"{obj['_']} is no message of auth key creation")

    @staticmethod
    def _inner(data: bytes, name: str, state: _Exchange) -> dict[str, Any]:
        """The object after a SHA-1 of it in `data`, checked to be `name` with the nonces of `state`."""
        reader = Reader(data[20:])
        inner = reader.object()
        if (
            hashlib.sha1(data[20 : 20 + reader.pos]).digest() != data[:20]
            or inner["_"] != name
            or inner["nonce"] != state.nonce
            or inner["server_nonce"] != state.server_nonce
        ):
            raise ProtocolError(f"bad {name}")
        return inner

    def _dh_params(self, obj: dict[str, Any], state: _Exchange) -> dict[str, Any]:
        rsa = server_key()
        value = rsa.decrypt(obj["encrypted_data"])
        if obj["public_key_fingerprint"] != rsa.fingerprint or value >> (255 * 8):
            raise ProtocolError("req_DH_params is not for the double's key")
        inner = self._inner(value.to_bytes(255, "big"), "p_q_inner_data", state)
        if sorted((int.from_bytes(inner["p"], "big"), int.from_bytes(inner["q"], "big"))) != list(PQ_PRIMES):
            raise ProtocolError("wrong p and q")
        state.new_nonce = inner["new_nonce"]
        state.a = secrets.randbits(2048)
        answer = encode(
            {
                "_": "server_DH_inner_data",
                "nonce": state.nonce,
                "server_nonce": state.server_nonce,
                "g": DH_G,
                "dh_prime": big_endian(DH_PRIME),
                "g_a": big_endian(pow(DH_G, state.a, DH_PRIME)),
                "server_time": int(time.time()),
            }
        )
        plain = hashlib.sha1(answer).digest() + answer
        plain += os.urandom(-len(plain) % 16)
        aes_key, aes_iv = nonce_keys(state.server_nonce, state.new_nonce)
        return {
            "_": "server_DH_params_ok",
            "nonce": state.nonce,
            "server_nonce": state.server_nonce,
            "encrypted_answer": ige_encrypt(plain, aes_key, aes_iv),
        }

    def _dh_gen(self, obj: dict[str, Any], state: _Exchange) -> dict[str, Any]:
        aes_key, aes_iv = nonce_keys(state.server_nonce, state.new_nonce)
        inner = self._inner(ige_decrypt(obj["encrypted_data"], aes_key, aes_iv), "client_DH_inner_data", state)
        g_b = int.from_bytes(inner["g_b"], "big")
        if not 1 < g_b < DH_PRIME - 1:
            raise ProtocolError("g_b out of range")
        # Telethon keeps the key as the shortest big-endian bytes; the store also accepts it zero-padded.
        auth_key = big_endian(pow(g_b, state.a, DH_PRIME))
        with self.store.lock:
            self.store.register_key(auth_key)
        self._exchange = None
        aux = hashlib.sha1(auth_key).digest()[:8]
        return {
            "_": "dh_gen_ok",
            "nonce": state.nonce,
            "server_nonce": state.server_nonce,
            "new_nonce_hash1": hashlib.sha1(state.new_nonce + b"\x01" + aux).digest()[4:20],
        }
