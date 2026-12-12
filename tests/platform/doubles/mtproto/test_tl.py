"""The TL subset of the MTProto double, read and written against Telethon's generated layer-233 objects."""

from __future__ import annotations

import struct
from typing import Any

import pytest
from telethon.extensions import BinaryReader
from telethon.tl import functions, types
from telethon.tl.alltlobjects import tlobjects

from agent_doubles.mtproto.tl import BY_NAME, VECTOR, Field, Reader, TLError, encode, encode_value, parse_line


def _telethon(data: bytes) -> Any:
    with BinaryReader(data) as reader:
        return reader.tgread_object()


def test_schema_lines_are_parsed() -> None:
    constructor = parse_line("initConnection#c1cd5ea9 {X:Type} flags:# proxy:flags.0?InputClientProxy query:!X = X;")
    assert constructor.id == 0xC1CD5EA9
    assert constructor.fields == (
        Field("flags", "#"),
        Field("proxy", "InputClientProxy", "flags", 0),
        Field("query", "!X"),
    )


def test_every_constructor_id_is_telethons() -> None:
    for name, constructor in BY_NAME.items():
        assert constructor.id in tlobjects, name


def test_written_objects_read_back_in_telethon() -> None:
    user = _telethon(
        encode({"_": "user", "self": True, "id": 7, "access_hash": -5, "first_name": "Ann", "username": "ann_example"})
    )
    assert isinstance(user, types.User)
    assert (user.is_self, user.id, user.access_hash, user.first_name, user.username, user.phone) == (
        True,
        7,
        -5,
        "Ann",
        "ann_example",
        None,
    )
    secret = bytes(range(256))
    password = _telethon(
        encode(
            {
                "_": "account.password",
                "has_password": True,
                "current_algo": {"_": "passwordKdfAlgoUnknown"},
                "srp_B": secret,
                "srp_id": 9,
                "new_algo": {"_": "passwordKdfAlgoUnknown"},
                "new_secure_algo": {"_": "securePasswordKdfAlgoUnknown"},
                "secure_random": b"r",
            }
        )
    )
    assert (password.has_password, password.srp_B, password.srp_id) == (True, secret, 9)


def test_vectors_and_bools() -> None:
    data = encode_value("Vector<User>", [{"_": "user", "id": 1}, {"_": "user", "id": 2}])
    with BinaryReader(data) as reader:
        assert [u.id for u in reader.tgread_vector()] == [1, 2]
    assert Reader(encode_value("Bool", True)).value("Bool") is True
    assert Reader(encode_value("Bool", False)).value("Bool") is False
    assert Reader(encode_value("Vector<long>", [1, -2])).value("Vector<long>") == [1, -2]


def test_telethon_requests_are_read() -> None:
    settings = types.CodeSettings(allow_flashcall=True, token="t", app_sandbox=True)
    request = Reader(bytes(functions.auth.SendCodeRequest("+999660000001", 1, "h", settings))).object()
    assert request["_"] == "auth.sendCode"
    assert (request["phone_number"], request["api_id"], request["api_hash"]) == ("+999660000001", 1, "h")
    assert request["settings"]["allow_flashcall"] is True
    assert request["settings"]["current_number"] is False
    assert (request["settings"]["token"], request["settings"]["app_sandbox"]) == ("t", True)
    check = types.InputCheckPasswordSRP(5, bytes(range(256)), b"m" * 32)
    parsed = Reader(bytes(functions.auth.CheckPasswordRequest(check))).object()["password"]
    assert (parsed["srp_id"], parsed["A"], parsed["M1"]) == (5, bytes(range(256)), b"m" * 32)
    nonce = Reader(bytes(functions.ReqPqMultiRequest(nonce=-1))).object()["nonce"]
    assert nonce == b"\xff" * 16


def test_reading_stops_before_a_field() -> None:
    reader = Reader(bytes(functions.InvokeWithLayerRequest(233, functions.help.GetConfigRequest())))
    reader.read(4)
    assert reader.fields(BY_NAME["invokeWithLayer"], until="query") == {"_": "invokeWithLayer", "layer": 233}
    assert reader.object() == {"_": "help.getConfig"}


def test_malformed_data_is_refused() -> None:
    with pytest.raises(TLError) as unknown:
        Reader(struct.pack("<I", 0x12345678)).object()
    assert unknown.value.constructor == 0x12345678
    with pytest.raises(TLError, match="need 4 bytes"):
        Reader(b"\x01").object()
    flags_with_unknown_bit = struct.pack("<II", BY_NAME["codeSettings"].id, 1 << 2)
    with pytest.raises(TLError, match="unknown flags"):
        Reader(flags_with_unknown_bit).object()
    with pytest.raises(TLError, match="not a Bool"):
        Reader(struct.pack("<I", 1)).value("Bool")
    with pytest.raises(TLError, match="not a vector"):
        Reader(struct.pack("<I", 1)).value("Vector<long>")
    with pytest.raises(TLError, match="unknown constructor"):
        Reader(bytes(types.InputPeerUserFromMessage(types.InputPeerSelf(), 1, 2))).value("InputPeer")
    assert Reader(b"").peek_id() == 0
    assert struct.unpack("<I", encode_value("Vector<int>", [])[:4])[0] == VECTOR
