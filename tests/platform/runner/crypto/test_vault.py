"""Copied from tests/platform/hub/crypto/test_vault.py.

U-HUB-crypto (vault): the vault item records of `agent_hub.crypto.vault` (04-crypto.md section 4.4a, ADR-101
decision 1, ADR-904 decision 2): sealed under the scope key of their collection, signed by their author, refused with
the codes of the shared check order."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto import vault
from agent_runner.crypto.encoding import P, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import hkdf
from agent_runner.crypto.keys import Identity

KEY = bytes(range(32))
TS = "2026-12-10T12:00:00.000Z"
ITEM = "01930043-0000-7000-8000-000000000001"
SCOPE_ID = "01930043-0000-7000-8000-000000000002"
AUTHOR = "01930043-0000-7000-8000-000000000003"


def fields(**changes: Any) -> dict[str, object]:
    found: dict[str, Any] = {
        "id": ITEM,
        "scope": "wg",
        "scope_id": SCOPE_ID,
        "kind": "login",
        "version": 1,
        "epoch": 1,
        "author": AUTHOR,
        "ts": TS,
    }
    found.update(changes)
    return vault.new_header(**found)


def code(call: Any) -> str:
    with pytest.raises(CryptoError) as refused:
        call()
    return refused.value.code


@pytest.mark.parametrize("scope", vault.SCOPES)
@pytest.mark.parametrize("kind", vault.KINDS)
def test_an_item_of_every_scope_and_kind_seals_and_opens(scope: str, kind: str) -> None:
    author = Identity.generate()
    record = vault.seal_item(KEY, fields(scope=scope, kind=kind), b'{"name":"x"}', author.sig)
    assert vault.verify_item(record, author.sig_public())["scope"] == scope
    assert vault.open_item(KEY, record, author.sig_public()) == b'{"name":"x"}'


def test_the_key_is_derived_with_the_vault_label() -> None:
    salt = bytes(32)
    assert vault.vault_key(KEY, salt) == hkdf(KEY, P + b"vault-item", salt=salt)
    assert code(lambda: vault.vault_key(KEY[:31], salt)) == "header_invalid"
    assert code(lambda: vault.vault_key(KEY, salt[:31])) == "header_invalid"


def test_a_fixed_salt_and_nonce_give_the_same_record() -> None:
    author = Identity.generate()
    fixed = (bytes(32), bytes(12))
    first = vault.seal_item(KEY, fields(), b"{}", author.sig, fixed_salt_nonce=fixed)
    assert vault.seal_item(KEY, fields(), b"{}", author.sig, fixed_salt_nonce=fixed) == first
    assert first["header"]["salt"] == b64u_encode(bytes(32))  # type: ignore[index]


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": "task"},
        {"kind": "github"},
        {"scope_id": "not-a-uuid"},
        {"id": "x"},
        {"author": "x"},
        {"version": 0},
        {"epoch": 0},
        {"ts": "yesterday"},
    ],
)
def test_a_header_outside_the_form_is_refused(changes: dict[str, Any]) -> None:
    assert code(lambda: fields(**changes)) == "header_invalid"


def test_the_shared_check_order_refuses_with_one_code() -> None:
    author, other = Identity.generate(), Identity.generate()
    record = vault.seal_item(KEY, fields(), b"{}", author.sig)
    assert code(lambda: vault.verify_item({**record, "extra": 1}, author.sig_public())) == "header_invalid"
    header = dict(record["header"])  # type: ignore[call-overload]
    for key, value in (("v", 2), ("alg", "other"), ("salt", "AA")):
        broken = {**record, "header": {**header, key: value}}
        assert code(lambda b=broken: vault.verify_item(b, author.sig_public())) == "header_invalid"
    assert code(lambda: vault.verify_item({**record, "header": {**header, "x": 1}}, author.sig_public())) == (
        "header_invalid"
    )
    too_long = {**record, "ct": b64u_encode(bytes(vault.MAX_CT_BYTES + 1))}
    assert code(lambda: vault.verify_item(too_long, author.sig_public())) == "size_exceeded"
    assert code(lambda: vault.seal_item(KEY, fields(), bytes(vault.MAX_CT_BYTES), author.sig)) == "size_exceeded"
    assert code(lambda: vault.verify_item(record, other.sig_public())) == "signature_invalid"
    assert code(lambda: vault.open_item(bytes(32), record, author.sig_public())) == "decrypt_failed"
    assert code(lambda: vault.seal_item(KEY, {**fields(), "salt": "x"}, b"{}", author.sig)) == "header_invalid"
