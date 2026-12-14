"""Copied from src/agent_hub/directmessages/vectors.py.

Vectors of the direct message (`contracts/vectors/direct-message.json`, 04-crypto.md section 4.19, ADR-1050 C2),
discovered by the generator of `agent_hub.crypto.vectors` through `SECTIONS`.

The message is written and read by three implementations: the reference `agent_hub.crypto.directmessage`, its runner
copy `agent_runner.crypto.directmessage` (the agent tool's `agent-platform message`) and the web client's
`web/src/core/crypto/direct.ts`. Each reproduces the positive part byte for byte - the same message key, salt, nonce and
HPKE ephemeral keys give the same wraps, `ct` and `sig` - every reader opens its wrap and the body, and every negative
vector is refused with exactly its code, so a message sealed by one opens in the others.

Positive part: a message of Ada to Bob, read by Ada, Bob and Bob's agent, and Bob's agent's reply in the same
conversation; per message the message key, `k_dm`, the readers with their X25519 private keys and the ephemeral key of
their wrap, the author's keys, the body JSON and the sealed message. Negative vectors name the operations of `OPS`; they
are executed while generating and must fail with exactly the stated code.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.crypto import directmessage as dm
from agent_runner.crypto import signed
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.keys import Identity, x25519_private
from agent_runner.crypto.vectors import Section, fixed, fixed_id

Json = dict[str, Any]
TS = "2026-12-12T15:30:00.000Z"
ORG = fixed_id("dm/org")
PEOPLE = {"ada": fixed_id("dm/ada"), "bob": fixed_id("dm/bob"), "bob-agent": fixed_id("dm/bob-agent")}


def _b(value: object) -> bytes:
    return b64u_decode(value)


OPS: dict[str, Callable[[Json], object]] = {
    "verify_direct_message": lambda a: dm.verify_message(a["message"], _b(a["author_sig_pk"])),
    "open_direct_message": lambda a: dm.open_message(
        x25519_private(_b(a["reader_kem_sk"])), a["reader"], a["message"], _b(a["author_sig_pk"])
    ),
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


def identity(label: str) -> Identity:
    return Identity.from_raw(fixed(f"dm/{label}/kem"), fixed(f"dm/{label}/sig"))


def _sealed(label: str, author: str, to: str, reply_to: str, text: str) -> Json:
    readers = sorted(("ada", "bob", "bob-agent"), key=lambda name: PEOPLE[name])
    ephemerals = {PEOPLE[name]: x25519_private(fixed(f"dm/{label}/ephemeral/{name}")) for name in readers}
    key, salt, nonce = fixed(f"dm/{label}/key"), fixed(f"dm/{label}/salt"), fixed(f"dm/{label}/nonce", 12)
    signer = identity(author)
    message = dm.seal_message(
        id=fixed_id(f"dm/{label}"),
        org=ORG,
        author=signer.sig,
        author_id=PEOPLE[author],
        to=PEOPLE[to],
        reply_to=reply_to,
        ts=TS,
        readers={PEOPLE[name]: identity(name).kem_public() for name in readers},
        text=text,
        fixed=(key, salt, nonce, ephemerals),
    )
    return {
        "label": label,
        "message_key": b64u_encode(key),
        "k_dm": b64u_encode(dm.content_key(key, salt)),
        "author": PEOPLE[author],
        "author_sig_sk": b64u_encode(fixed(f"dm/{author}/sig")),
        "author_sig_pk": b64u_encode(signer.sig_public()),
        "readers": [
            {
                "id": PEOPLE[name],
                "kem_sk": b64u_encode(fixed(f"dm/{name}/kem")),
                "kem_pk": b64u_encode(identity(name).kem_public()),
                "ephemeral_sk": b64u_encode(fixed(f"dm/{label}/ephemeral/{name}")),
            }
            for name in readers
        ],
        "body_json": dm.body_bytes(text).decode("utf-8"),
        "message": message,
    }


def _header(item: Json, **changes: object) -> Json:
    """The message with header fields changed (the `ct` and `sig` stay)."""
    message = item["message"]
    return {**message, "header": {**message["header"], **changes}}


def _body(item: Json, plaintext: bytes) -> Json:
    """A message of the same header sealed and signed over `plaintext` as it is (not checked as a body)."""
    message = item["message"]
    header = {key: value for key, value in message["header"].items() if key not in ("salt", "nonce")}
    fixed_salt_nonce = (_b(message["header"]["salt"]), _b(message["header"]["nonce"]))
    author = identity("ada").sig
    return signed.seal(dm.FORMAT, _b(item["message_key"]), header, plaintext, author, fixed_salt_nonce=fixed_salt_nonce)


def build() -> Json:
    """The section `direct-message` (module docstring)."""
    first = _sealed("first", "ada", "bob", "", "Hallo Bob,\nkannst du #12 anschauen? ✓")
    reply = _sealed("reply", "bob-agent", "ada", fixed_id("dm/first"), "Erledigt.")
    base = {"message": first["message"], "author_sig_pk": first["author_sig_pk"]}
    keys = first["message"]["header"]["keys"]
    ada_kem = b64u_encode(fixed("dm/ada/kem"))
    stranger = identity("stranger")
    one_key = {PEOPLE["ada"]: keys[PEOPLE["ada"]]}
    v4_reader = {**keys, "6f1c1a52-3b5e-4c8f-9a0d-2d6c1e7b9f10": keys[PEOPLE["ada"]]}
    short_wrap = {**keys, PEOPLE["ada"]: b64u_encode(bytes(79))}
    dropped = {name: wrap for name, wrap in keys.items() if name != PEOPLE["bob-agent"]}
    oversized = {**first["message"], "ct": b64u_encode(bytes(dm.MAX_CT_BYTES + 1))}
    opening = {**base, "reader": PEOPLE["ada"], "reader_kem_sk": ada_kem}
    return {
        "about": "Direct messages of 04-crypto.md section 4.19 (ADR-1050): a message key per message, wrapped to every "
        "reader (both persons and their active agents) with HPKE and info P||'dm-key\\0'||canonical({id,org,recipient})"
        ", k_dm = HKDF(message key, header.salt, P||'direct-message'), signed by the author over the header with the "
        "wraps; every reader ID in header.keys is a UUIDv7; shared by agent_hub.crypto.directmessage, "
        "agent_runner.crypto.directmessage and web/src/core/crypto/direct.ts.",
        "org": ORG,
        "messages": [first, reply],
        "limits": {"ct_max": dm.MAX_CT_BYTES, "readers_min": dm.MIN_READERS, "readers_max": dm.MAX_READERS},
        "invalid": [
            negative(
                "one_reader",
                "verify_direct_message",
                {**base, "message": _header(first, keys=one_key)},
                "header_invalid",
            ),
            negative(
                "reader_not_uuid7",
                "verify_direct_message",
                {**base, "message": _header(first, keys=v4_reader)},
                "header_invalid",
            ),
            negative(
                "wrap_too_short",
                "verify_direct_message",
                {**base, "message": _header(first, keys=short_wrap)},
                "header_invalid",
            ),
            negative(
                "to_not_uuid", "verify_direct_message", {**base, "message": _header(first, to="bob")}, "header_invalid"
            ),
            negative(
                "non_ascii_ts", "verify_direct_message", {**base, "message": _header(first, ts=TS + "é")}, "non_ascii"
            ),
            negative("ct_too_large", "verify_direct_message", {**base, "message": oversized}, "size_exceeded"),
            negative(
                "reader_dropped",
                "verify_direct_message",
                {**base, "message": _header(first, keys=dropped)},
                "signature_invalid",
            ),
            negative(
                "other_author_key",
                "verify_direct_message",
                {**base, "author_sig_pk": b64u_encode(stranger.sig_public())},
                "signature_invalid",
            ),
            negative(
                "no_wrap_for_reader",
                "open_direct_message",
                {**base, "reader": fixed_id("dm/stranger"), "reader_kem_sk": b64u_encode(fixed("dm/stranger/kem"))},
                "decrypt_failed",
            ),
            negative(
                "other_reader_key",
                "open_direct_message",
                {**opening, "reader_kem_sk": b64u_encode(fixed("dm/stranger/kem"))},
                "decrypt_failed",
            ),
            negative(
                "body_text_bidi",
                "open_direct_message",
                {**opening, "message": _body(first, b'{"text":"a\\u202eb","v":1}')},
                "header_invalid",
            ),
            negative(
                "body_extra_key",
                "open_direct_message",
                {**opening, "message": _body(first, b'{"name":"Ada","text":"x","v":1}')},
                "header_invalid",
            ),
        ],
    }


SECTIONS = (Section("direct-message", build),)
