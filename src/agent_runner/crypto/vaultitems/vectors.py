"""Copied from src/agent_hub/vault/vectors.py.

Vectors of the vault item record (`contracts/vectors/vault.json`, 04-crypto.md section 4.4a, ADR-101 decision 1,
ADR-904 stage S1e), discovered by the generator of `agent_hub.crypto.vectors` through `SECTIONS`.

The record is written and read by three implementations: the reference `agent_hub.crypto.vault`, its runner copy
`agent_runner.crypto.vault` (the agent tool's `agent-platform vault`) and the web client's
`web/src/core/crypto/vault.ts` (the vault view). Each reproduces the positive part byte for byte - the same header,
scope key, salt and nonce give the same `ct` and `sig` - and refuses every negative vector with exactly its code, so an
item sealed by one opens in the others.

Positive part: one item of each collection - a personal one (`cred`, sealed under the owner's `CK`), a workgroup's
(`wg`, under `WK`, with a non-ASCII body) and an organization's (`org`, under `OK`) - with the scope key, `k_vault`, the
author's keys, the body JSON (a body of `contracts/vault/<kind>.json`) and the sealed record (salt and nonce in the
header). The bodies hold no real secret. Negative vectors name the operations of `OPS`; they are executed while
generating and must fail with exactly the stated code, as in `agent_hub.crypto.vectors.negative`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.crypto import vault
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.vectors import Section, fixed, fixed_id

Json = dict[str, Any]
TS = "2026-12-11T12:00:00.000Z"


def _b(value: object) -> bytes:
    return b64u_decode(value)


OPS: dict[str, Callable[[Json], object]] = {
    "verify_vault_item": lambda a: vault.verify_item(a["record"], _b(a["author_sig_pk"])),
    "open_vault_item": lambda a: vault.open_item(_b(a["scope_key"]), a["record"], _b(a["author_sig_pk"])),
}


def negative(name: str, op: str, args: Json, error: str) -> Json:
    """A negative vector; `op(args)` must fail with exactly `error`."""
    try:
        OPS[op](args)
    except CryptoError as refused:
        if refused.code == error:
            return {"name": name, "op": op, "args": args, "error": error}
        raise RuntimeError(f"vector {name}: {refused.code} instead of {error}") from None
    raise RuntimeError(f"vector {name}: no error instead of {error}")


def _author(label: str) -> Identity:
    return Identity.from_raw(fixed(f"vault/{label}/kem"), fixed(f"vault/{label}/sig"))


def _items() -> list[tuple[str, str, str, str, Json]]:
    """`(label, scope, scope_id, kind, body)` of the three positive items."""
    owner = fixed_id("vault/owner")
    return [
        (
            "personal",
            "cred",
            owner,
            "login",
            {
                "name": "Example tracker",
                "purpose": "sign-in of the example tracker",
                "tags": ["tracker"],
                "fields": {
                    "password": "not-a-real-password",
                    "username": "agent",
                    "url": "https://tracker.example.com",
                },
            },
        ),
        (
            "workgroup",
            "wg",
            fixed_id("vault/wg"),
            "api_key",
            {
                "name": "Example API",
                "purpose": "Schlüssel für die Ablage, nur für Tests ✓",
                "fields": {"key": "not-a-real-key-0001", "header": "X-Api-Key", "url": "https://api.example.com"},
            },
        ),
        (
            "organization",
            "org",
            fixed_id("vault/org"),
            "secure_note",
            {"name": "Example note", "tags": ["notes", "test"], "fields": {"text": "line one\nline two ✓"}},
        ),
    ]


def _sealed(author: Identity, item: tuple[str, str, str, str, Json], epoch: int) -> Json:
    label, scope, scope_id, kind, body = item
    scope_key = fixed(f"vault/key/{label}")
    salt, nonce = fixed(f"vault/salt/{label}"), fixed(f"vault/nonce/{label}", 12)
    header = vault.new_header(
        id=fixed_id(f"vault/item/{label}"),
        scope=scope,
        scope_id=scope_id,
        kind=kind,
        version=2,
        epoch=epoch,
        author=fixed_id("vault/owner") if scope == "cred" else fixed_id("vault/writer"),
        ts=TS,
    )
    text = body_json(body)
    record = vault.seal_item(scope_key, header, text, author.sig, fixed_salt_nonce=(salt, nonce))
    return {
        "label": label,
        "scope_key": b64u_encode(scope_key),
        "k_vault": b64u_encode(vault.vault_key(scope_key, salt)),
        "author_sig_sk": b64u_encode(fixed("vault/owner/sig")),
        "author_sig_pk": b64u_encode(author.sig_public()),
        "body_json": text.decode("utf-8"),
        "record": record,
    }


def _header(item: Json, **changes: object) -> Json:
    """The item's record with header fields changed (the `ct` and `sig` stay)."""
    record = item["record"]
    return {**record, "header": {**record["header"], **changes}}


def build() -> Json:
    """The section `vault` (module docstring)."""
    author = _author("owner")
    items = [_sealed(author, item, epoch) for item, epoch in zip(_items(), (3, 1, 2), strict=True)]
    personal, workgroup, _organization = items
    base = {"record": personal["record"], "author_sig_pk": personal["author_sig_pk"]}
    header = personal["record"]["header"]
    credential_like = {key: value for key, value in header.items() if key not in ("scope", "scope_id")}
    credential_like["owner"] = fixed_id("vault/owner")
    oversized = {**personal["record"], "ct": b64u_encode(bytes(vault.MAX_CT_BYTES + 1))}
    return {
        "about": "Vault item records of 04-crypto.md section 4.4a (ADR-101 decision 1, ADR-904): k_vault from the "
        "collection's scope key (CK personal, WK workgroup, OK organization) and header.salt, sealed and signed by "
        "the author; shared by agent_hub.crypto.vault, agent_runner.crypto.vault and web/src/core/crypto/vault.ts.",
        "items": items,
        "limits": {"ct_max": vault.MAX_CT_BYTES},
        "invalid": [
            negative(
                "credential_kind",
                "verify_vault_item",
                {**base, "record": _header(personal, kind="github")},
                "header_invalid",
            ),
            negative(
                "unknown_scope",
                "verify_vault_item",
                {**base, "record": _header(personal, scope="user")},
                "header_invalid",
            ),
            negative(
                "credential_header",
                "verify_vault_item",
                {**base, "record": {**personal["record"], "header": credential_like}},
                "header_invalid",
            ),
            negative(
                "version_zero",
                "verify_vault_item",
                {**base, "record": _header(personal, version=0)},
                "header_invalid",
            ),
            negative(
                "epoch_zero",
                "verify_vault_item",
                {**base, "record": _header(personal, epoch=0)},
                "header_invalid",
            ),
            negative(
                "scope_id_not_uuid",
                "verify_vault_item",
                {**base, "record": _header(personal, scope_id="owner")},
                "header_invalid",
            ),
            negative(
                "non_ascii_ts",
                "verify_vault_item",
                {**base, "record": _header(personal, ts="2026-12-11T12:00:00.000Zé")},
                "non_ascii",
            ),
            negative(
                "ct_too_large",
                "verify_vault_item",
                {**base, "record": oversized},
                "size_exceeded",
            ),
            negative(
                "other_collection",
                "verify_vault_item",
                {**base, "record": _header(personal, scope_id=fixed_id("vault/other-owner"))},
                "signature_invalid",
            ),
            negative(
                "other_scope",
                "verify_vault_item",
                {"record": _header(workgroup, scope="org"), "author_sig_pk": workgroup["author_sig_pk"]},
                "signature_invalid",
            ),
            negative(
                "other_kind",
                "verify_vault_item",
                {**base, "record": _header(personal, kind="api_key")},
                "signature_invalid",
            ),
            negative(
                "version_bumped",
                "verify_vault_item",
                {**base, "record": _header(personal, version=3)},
                "signature_invalid",
            ),
            negative(
                "other_author_key",
                "verify_vault_item",
                {**base, "author_sig_pk": b64u_encode(_author("stranger").sig_public())},
                "signature_invalid",
            ),
            negative(
                "other_scope_key",
                "open_vault_item",
                {**base, "scope_key": workgroup["scope_key"]},
                "decrypt_failed",
            ),
        ],
    }


SECTIONS = (Section("vault", build),)
