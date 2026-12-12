"""Protocol edge cases of the MTProto double over a raw transport client: every broken packet ends the connection."""

from __future__ import annotations

import hashlib
import os
import socket
import struct
from collections.abc import Callable
from typing import Any

import pytest

from agent_doubles.mtproto.api import key_id
from agent_doubles.mtproto.connection import GZIP_PACKED, PQ_PRIMES
from agent_doubles.mtproto.crypto import RSA_E, big_endian, ige_encrypt, message_keys, nonce_keys, server_key
from agent_doubles.mtproto.double import MtprotoDouble
from agent_doubles.mtproto.tl import Reader, encode, tl_bytes

from .conftest import Wire

Connect = Callable[[], Wire]


def _reply(wire: Wire) -> dict[str, Any]:
    reader = Reader(wire.receive())
    assert reader.read(8) == bytes(8)
    reader.read(8)
    return Reader(reader.read(reader.unpack("<i"))).object()


def _start(wire: Wire) -> dict[str, Any]:
    wire.plain(encode({"_": "req_pq_multi", "nonce": os.urandom(16)}))
    answer = _reply(wire)
    assert answer["_"] == "resPQ"
    return answer


def _req_dh(res: dict[str, Any], new_nonce: bytes, *, p: int = PQ_PRIMES[0], sha: bytes | None = None) -> bytes:
    inner = encode(
        {
            "_": "p_q_inner_data",
            "pq": res["pq"],
            "p": big_endian(p),
            "q": big_endian(PQ_PRIMES[1]),
            "nonce": res["nonce"],
            "server_nonce": res["server_nonce"],
            "new_nonce": new_nonce,
        }
    )
    block = (sha or hashlib.sha1(inner).digest()) + inner + os.urandom(235 - len(inner))
    key = server_key()
    cipher = pow(int.from_bytes(block, "big"), RSA_E, key.n).to_bytes(256, "big")
    return _req_dh_message(res, cipher, key.fingerprint)


def _req_dh_message(res: dict[str, Any], cipher: bytes, fingerprint: int) -> bytes:
    return encode(
        {
            "_": "req_DH_params",
            "nonce": res["nonce"],
            "server_nonce": res["server_nonce"],
            "p": big_endian(PQ_PRIMES[0]),
            "q": big_endian(PQ_PRIMES[1]),
            "public_key_fingerprint": fingerprint,
            "encrypted_data": cipher,
        }
    )


def _client_dh(res: dict[str, Any], new_nonce: bytes, g_b: int) -> bytes:
    inner = encode(
        {
            "_": "client_DH_inner_data",
            "nonce": res["nonce"],
            "server_nonce": res["server_nonce"],
            "retry_id": 0,
            "g_b": big_endian(g_b),
        }
    )
    plain = hashlib.sha1(inner).digest() + inner
    plain += bytes(-len(plain) % 16)
    aes_key, aes_iv = nonce_keys(res["server_nonce"], new_nonce)
    return encode(
        {
            "_": "set_client_DH_params",
            "nonce": res["nonce"],
            "server_nonce": res["server_nonce"],
            "encrypted_data": ige_encrypt(plain, aes_key, aes_iv),
        }
    )


def test_an_unknown_auth_key_answers_transport_error_404(wire: Connect) -> None:
    client = wire()
    client.send(os.urandom(8) + bytes(48))
    assert client.receive() == struct.pack("<i", -404)


@pytest.mark.parametrize("broken", ["short length", "sequence", "checksum", "truncated"])
def test_broken_frames_end_the_connection(wire: Connect, broken: str) -> None:
    client = wire()
    payload = bytes(8) + struct.pack("<qi", 1, 0)
    if broken == "short length":
        client.send_raw(struct.pack("<ii", 4, 0))
    elif broken == "sequence":
        client.send(payload, seq=5)
    elif broken == "checksum":
        client.send(payload, crc=0)
    else:
        client.send_raw(struct.pack("<ii", 100, 0) + b"x" * 10)
        client.sock.shutdown(socket.SHUT_WR)
    assert client.closed()


def test_messages_out_of_the_key_exchange_order_end_the_connection(wire: Connect) -> None:
    lonely = wire()
    lonely.plain(encode({"_": "ping", "ping_id": 1}))
    assert lonely.closed()
    echo = wire()
    res = _start(echo)
    echo.plain(encode(res))  # the right nonces, but no message of auth key creation
    assert echo.closed()
    early = wire()
    res = _start(early)
    early.plain(_client_dh(res, os.urandom(32), 5))  # set_client_DH_params before req_DH_params
    assert early.closed()


def test_bad_req_dh_params_end_the_connection(wire: Connect) -> None:
    key = server_key()
    cases: list[Callable[[dict[str, Any]], bytes]] = [
        lambda res: _req_dh_message(res, bytes(256), key.fingerprint + 1),
        lambda res: _req_dh_message(res, pow(1 << 2047, RSA_E, key.n).to_bytes(256, "big"), key.fingerprint),
        lambda res: _req_dh(res, os.urandom(32), sha=bytes(20)),
        lambda res: _req_dh(res, os.urandom(32), p=3),
    ]
    for case in cases:
        client = wire()
        client.plain(case(_start(client)))
        assert client.closed()


def test_a_g_b_out_of_range_ends_the_connection(wire: Connect) -> None:
    client = wire()
    res = _start(client)
    new_nonce = os.urandom(32)
    client.plain(_req_dh(res, new_nonce))
    assert _reply(client)["_"] == "server_DH_params_ok"
    client.plain(_client_dh(res, new_nonce, 1))
    assert client.closed()


def _encrypted(key: bytes, body: bytes) -> bytes:
    plain = os.urandom(16) + struct.pack("<qii", 1 << 40, 1, len(body)) + body
    plain += os.urandom(-(len(plain) + 12) % 16 + 12)
    msg_key = hashlib.sha256(key[88:120] + plain).digest()[8:24]
    aes_key, aes_iv = message_keys(key, msg_key, 0)
    return key_id(key) + msg_key + ige_encrypt(plain, aes_key, aes_iv)


@pytest.mark.parametrize("broken", ["msg_key", "blocks", "gzip"])
def test_broken_encrypted_messages_end_the_connection(double: MtprotoDouble, wire: Connect, broken: str) -> None:
    key = os.urandom(256)
    double.store.register_key(key)
    body = struct.pack("<I", 0xC4F9186B)  # help.getConfig
    if broken == "gzip":
        body = struct.pack("<I", GZIP_PACKED) + tl_bytes(b"not gzip data")
    payload = _encrypted(key, body)
    if broken == "msg_key":
        payload = payload[:8] + bytes(16) + payload[24:]
    elif broken == "blocks":
        payload = payload[:-1]
    client = wire()
    client.send(payload)
    assert client.closed()
