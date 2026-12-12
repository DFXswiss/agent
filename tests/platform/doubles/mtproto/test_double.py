"""The test-facing API of the MTProto double: lifecycle, state, keys, hooks and the journal file."""

from __future__ import annotations

import base64
import json
import struct
from pathlib import Path

import pytest

from agent_doubles.mtproto.api import Store, key_id
from agent_doubles.mtproto.double import DEFAULT_API_HASH, DEFAULT_API_ID, MtprotoDouble

from .conftest import PHONE, World, run


def test_lifecycle_and_journal_file(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    with MtprotoDouble(journal_path=journal, dc_id=4) as double:
        assert (double.host, double.dc_id, double.api_id, double.api_hash) == (
            "127.0.0.1",
            4,
            DEFAULT_API_ID,
            DEFAULT_API_HASH,
        )
        assert double.port > 0
        account = double.add_account(user_id=1, first_name="Eve", phone=PHONE, code="1")
        text = double.session_string(account)
    assert text[0] == "1"
    dc_id, ip, port, key = struct.unpack(">B4sH256s", base64.urlsafe_b64decode(text[1:]))
    assert (dc_id, ip, port) == (4, bytes([127, 0, 0, 1]), double.port)
    assert double.store.keys[key_id(key)].auth.account is account
    assert not journal.exists()  # nothing was requested


def test_journal_records_name_status_and_no_content(world: World) -> None:
    async def scenario() -> None:
        client = world.client()
        await client.connect()
        await client.send_message("bob_example", "private words", link_preview=False, parse_mode=None)
        await client.disconnect()

    run(scenario())
    dump = json.dumps(world.double.records())
    assert "private words" not in dump
    assert "0000001" not in dump
    assert world.double.journal()[-2:] == ["contacts.resolveUsername", "messages.sendMessage"]


def test_state_helpers(world: World) -> None:
    double, account = world.double, world.account
    with pytest.raises(ValueError, match="kind must be one of"):
        double.add_peer(account, "bot", 1, "Bot")
    with pytest.raises(ValueError, match="at least 1"):
        double.fail("help.getConfig", "X", times=0)
    saved = double.add_message(account, "me", "note")
    assert (saved.peer, saved.id, saved.out) == (account.me, 1, False)
    copy = double.sent(account)
    copy.append({})
    assert double.sent(account) == []


def test_revoke_leaves_other_accounts_signed_in(world: World) -> None:
    double = world.double
    other = double.add_account(user_id=99, first_name="Finn", phone="+999 66 0000002", code="2")
    kept = double.store.register_key(bytes(range(256)), other)
    gone = double.store.register_key(bytes(255) + b"\x01", world.account)
    double.revoke(world.account)
    assert kept.auth.account is other
    assert gone.auth.account is None


def test_a_short_dh_key_is_also_known_zero_padded() -> None:
    store = Store(api_id=1, api_hash="h", dc_id=2)
    short = b"\x07" * 255
    registered = store.register_key(short)
    padded = store.keys[key_id(short + b"\0")]
    assert registered.key == short
    assert padded.key == short + b"\0"
    assert padded.auth is registered.auth
