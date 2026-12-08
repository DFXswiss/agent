"""Copied from src/agent_hub/methods/vectors.py.

Test vectors of the sign-in methods (04-crypto.md sections 3, 4.1, 4.16-4.18 and 10; ADR-563).

- `opaque.json`: the OPAQUE profile (`agent_hub.crypto.opaque`) with fixed randomness - a server setup, a password
  registration and login and a passphrase registration and login (requests, responses, records, the client states,
  `KE1`-`KE3`, session and export keys), the fake answer for an unknown identity, the KSF output for fixed inputs
  (computed by the binding and cross-checked here with pyca `Argon2id`), `KEK_pw`, `KEK_pp`, the password and
  passphrase slots, `bind_key` and `bind`, and the handle normalisation with valid and refused inputs; negative
  vectors for every client step with an empty password or one with a lone surrogate, for each bound field of `bind`
  and for slots opened with a KEK derived for another user or credential.
- `access-key.json`: the key file, fingerprint and request key ID, the slot `key:<key_id>` (HPKE with fixed ephemeral
  key), the registration text with its three signatures and the login text, with a negative vector per bound field.
- `method.json`: `method_sig` of every kind (and the `pop` of an access key), with a negative vector per bound field,
  and the proof text of an access key.

Negative vectors name an operation of `OPS` (this module), its arguments and the expected error code; the generator
refuses a vector whose code differs.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable
from typing import Any

from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from agent_runner.crypto import accesskey, bundle, invite, kdf, keys, method, opaque, recovery
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vectors import ACTORS, Section, fixed, fixed_id, identity

Json = dict[str, Any]
SIG = "signature_invalid"
HEADER = "header_invalid"
USER = ACTORS["alice"]
OTHER_USER = ACTORS["bob"]
PASSWORD = "Gr\u00fcne Wiese am See, 7 Birken und 1 Uhu"
PASSPHRASE = "korb-ufer-nebel-kamin-stern"
HANDLE_TEXT = "  Alice.Example@Example.ORG\u3000"
CREDENTIAL_ID = fixed("methods/credential-id", 16)
OTHER_CREDENTIAL_ID = fixed("methods/other-credential-id", 16)
# Passwords every client step refuses (`header_invalid`): the empty text and one with a lone surrogate (no UTF-8 form;
# given as UTF-16 code units, see `_password`).
BAD_PASSWORDS: tuple[tuple[str, Json], ...] = (
    ("empty_password", {"password": ""}),
    ("lone_surrogate_password", {"password_utf16": [0x70, 0x77, 0xD800, 0x21]}),
)
PASSKEY_PUB = keys.p256_public_raw(keys.p256_private(fixed("methods/passkey-p256")))
SESSION_PUB = keys.p256_public_raw(keys.p256_private(fixed("methods/session-p256")))


def _b(value: object) -> bytes:
    return b64u_decode(value)


def _e(raw: bytes) -> str:
    return b64u_encode(raw)


def pyca_ksf(stretch_input: bytes) -> bytes:
    """The KSF of the profile computed independently with pyca `Argon2id` (04-crypto.md sections 1 and 4.17)."""
    params = opaque.KSF
    return Argon2id(
        salt=bytes(16), length=64, iterations=params["t"], lanes=params["p"], memory_cost=params["m"]
    ).derive(stretch_input)


def _password(a: Json) -> Any:
    """The password of a vector: `password`, or `password_utf16` (UTF-16 code units) for a text without a UTF-8 form
    such as one with a lone surrogate, which the UTF-8 vector file cannot hold."""
    if "password_utf16" in a:
        return "".join(chr(unit) for unit in a["password_utf16"])
    return a["password"]


def _client_registration_start(a: Json) -> object:
    return opaque.client_registration_start(_password(a))


def _client_registration_finish(a: Json) -> object:
    return opaque.client_registration_finish(_b(a["state"]), _password(a), _b(a["response"]), _b(a["client_identity"]))


def _client_login_start(a: Json) -> object:
    return opaque.client_login_start(_password(a))


def _client_login(a: Json) -> object:
    return opaque.client_login_finish(_b(a["state"]), _password(a), _b(a["ke2"]), _b(a["client_identity"]))


def _verify_bind(a: Json) -> None:
    opaque.verify_bind(_b(a["session_key"]), a["ceremony_id"], _b(a["session_pub"]), a["bind"])


def _verify_register(a: Json) -> None:
    text = accesskey.register_text(
        invite_id=a["invite_id"],
        key_id=a["key"]["id"],
        key_kem=_b(a["key"]["kem"]),
        key_sig=_b(a["key"]["sig"]),
        user_id=a["user_id"],
        user_kem=_b(a["pub"]["kem"]),
        user_sig=_b(a["pub"]["sig"]),
    )
    accesskey.verify_text(_b(a["signer"]), a["signature"], text)


def _verify_login(a: Json) -> None:
    text = accesskey.login_text(
        ceremony_id=a["ceremony_id"],
        challenge=_b(a["challenge"]),
        key_id=a["key_id"],
        session_pub=_b(a["session_pub"]),
        user_id=a["user_id"],
    )
    accesskey.verify_text(_b(a["signer"]), a["signature"], text)


def _verify_method(a: Json) -> None:
    text = method.method_text(
        kind=a["kind"],
        method_id=a["method_id"],
        material_hash=a["material_hash"],
        slot=a["slot"],
        bundle_hash=a["bundle_hash"],
        user_id=a["user_id"],
    )
    method.verify_method(_b(a["signer"]), a["signature"], text)


def _verify_proof(a: Json) -> None:
    text = method.proof_text(
        ceremony_id=a["ceremony_id"], challenge=_b(a["challenge"]), key_id=a["key_id"], user_id=a["user_id"]
    )
    accesskey.verify_text(_b(a["signer"]), a["signature"], text)


OPS: dict[str, Callable[[Json], object]] = {
    "normalize_handle": lambda a: opaque.normalize_handle(a["text"]),
    "opaque_message": lambda a: opaque.message(a["kind"], a["text"]),
    "client_registration_start": _client_registration_start,
    "client_registration_finish": _client_registration_finish,
    "client_login_start": _client_login_start,
    "client_login_finish": _client_login,
    "verify_bind": _verify_bind,
    "kek_password": lambda a: kdf.kek_password(_b(a["export_key"]), a["user_id"]),
    "kek_passphrase": lambda a: kdf.kek_passphrase(_b(a["export_key"]), a["user_id"], _b(a["credential_id"])),
    "open_bundle": lambda a: bundle.open_bundle(_b(a["kek"]), a["user_id"], a["slot"], a["sealed"]),
    "parse_key_file": lambda a: accesskey.parse_key_file(a["text"].encode("utf-8")),
    "open_key_slot": lambda a: accesskey.open_slot(
        keys.x25519_private(_b(a["kem_sk"])), a["user_id"], a["key_id"], a["sealed"]
    ),
    "verify_key_register": _verify_register,
    "verify_key_login": _verify_login,
    "material_hash": lambda a: method.material_hash(a["kind"], _b(a["material"])),
    "verify_method": _verify_method,
    "verify_method_proof": _verify_proof,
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


# --- opaque.json ---


def _register(setup: bytes, label: str, secret: str, client_identity: bytes) -> tuple[Json, bytes, bytes]:
    """A registration with fixed randomness: `(vector, record, export key)`."""
    record_id = fixed_id(f"opaque/{label}/record")
    identifier = opaque.record_identifier(record_id)
    started = opaque.client_registration_start(secret, fixed(f"opaque/{label}/registration-start"))
    response = opaque.server_registration(setup, started.message, identifier)
    finish_seed = fixed(f"opaque/{label}/registration-finish")
    registered = opaque.client_registration_finish(started.state, secret, response, client_identity, finish_seed)
    vector = {
        "record_id": record_id,
        "record_identifier": _e(identifier),
        "start_seed": _e(fixed(f"opaque/{label}/registration-start")),
        "state": _e(started.state),
        "request": _e(started.message),
        "response": _e(response),
        "finish_seed": _e(finish_seed),
        "record": _e(registered.record),
        "export_key": _e(registered.export_key),
    }
    return vector, registered.record, registered.export_key


def _login(setup: bytes, label: str, secret: str, *, client_identity: bytes, record: bytes, identifier: bytes) -> Json:
    """A login with fixed randomness against `record`."""
    client_seed, server_seed = fixed(f"opaque/{label}/login-client"), fixed(f"opaque/{label}/login-server")
    started = opaque.client_login_start(secret, client_seed)
    server = opaque.server_login_start(
        setup,
        record,
        started.message,
        credential_identifier=identifier,
        client_identity=client_identity,
        seed=server_seed,
    )
    logged_in = opaque.client_login_finish(started.state, secret, server.message, client_identity)
    session_key = opaque.server_login_finish(server.state, logged_in.ke3, client_identity)
    if session_key != logged_in.session_key:
        raise RuntimeError(f"vector {label}: the session keys differ")
    return {
        "client_seed": _e(client_seed),
        "state": _e(started.state),
        "ke1": _e(started.message),
        "server_seed": _e(server_seed),
        "server_state": _e(server.state),
        "ke2": _e(server.message),
        "ke3": _e(logged_in.ke3),
        "session_key": _e(logged_in.session_key),
        "export_key": _e(logged_in.export_key),
    }


def _slot(kek: bytes, slot: str, label: str) -> Json:
    nonce = fixed(f"opaque/{label}/slot-nonce", 12)
    return {
        "slot": slot,
        "kek": _e(kek),
        "nonce": _e(nonce),
        "sealed": bundle.seal_bundle(kek, USER, slot, identity("alice"), nonce),
    }


HANDLES = (
    HANDLE_TEXT,
    "\tBOB@Example.COM\n",
    "\ufeffcafe\u0301@b\u00fccher.example",
    "a@b.c",
    "x" * 64 + "@example.org",
    # only A-Z are lowered: the handle keeps the capital A with diaeresis (section 4.17)
    "Ärger@EXAMPLE.org",
    # the longest valid handle: 1 + 1 + 248 + 4 = 254 bytes (HANDLE_MAX_BYTES)
    "a@" + "b" * 248 + ".org",
)
REFUSED_HANDLES = (
    ("empty", ""),
    ("only_space", " \u00a0\u3000"),
    ("no_at", "alice.example.org"),
    ("two_at", "a@b@example.org"),
    ("empty_local", "@example.org"),
    ("local_65_bytes", "x" * 65 + "@example.org"),
    ("domain_too_short", "a@b."),
    ("domain_without_dot", "a@example"),
    ("domain_dot_first", "a@.example"),
    ("domain_dot_last", "a@example."),
    ("inner_space", "alice @example.org"),
    ("inner_no_break_space", "alice\u00a0x@example.org"),
    ("control_char", "ali\u0001ce@example.org"),
    ("delete_char", "ali\u007fce@example.org"),
    ("handle_255_bytes", "a@" + "b" * 249 + ".org"),
    ("not_text", 7),
)


def _decomposed(registration: Json, login: Json, client_identity: bytes) -> Json:
    """The password in its decomposed form (NFD, not NFC): the recorded registration finish (same seed) and the recorded
    login finish give the same record, `KE3`, session key and export key, because the password enters as its NFC form
    (spec-deviations, section 4.17)."""
    password = unicodedata.normalize("NFD", PASSWORD)
    state, response, seed = (_b(registration[k]) for k in ("state", "response", "finish_seed"))
    registered = opaque.client_registration_finish(state, password, response, client_identity, seed)
    logged_in = opaque.client_login_finish(_b(login["state"]), password, _b(login["ke2"]), client_identity)
    vector = {
        "password": password,
        "registration": {"record": _e(registered.record), "export_key": _e(registered.export_key)},
        "login": {
            "ke3": _e(logged_in.ke3),
            "session_key": _e(logged_in.session_key),
            "export_key": _e(logged_in.export_key),
        },
    }
    same = vector["registration"] == {
        "record": registration["record"],
        "export_key": registration["export_key"],
    } and vector["login"] == {k: login[k] for k in ("ke3", "session_key", "export_key")}
    if password == PASSWORD or not same:
        raise RuntimeError("vector password nfd: the decomposed spelling does not give the recorded messages and keys")
    return vector


def build_opaque() -> Json:
    """The OPAQUE profile with fixed randomness (section 4.17), its derivations (section 3) and the handles."""
    setup_seed = fixed("opaque/setup")
    setup = opaque.server_setup(setup_seed)
    handle = opaque.normalize_handle(HANDLE_TEXT)
    password_identity = opaque.password_identity(HANDLE_TEXT)
    registration, record, export_key = _register(setup, "password", PASSWORD, password_identity)
    identifier = opaque.record_identifier(registration["record_id"])
    login = _login(setup, "password", PASSWORD, client_identity=password_identity, record=record, identifier=identifier)
    nfd = _decomposed(registration, login, password_identity)
    pp_identity = opaque.passphrase_identity(CREDENTIAL_ID)
    pp_registration, pp_record, pp_export = _register(setup, "passphrase", PASSPHRASE, pp_identity)
    pp_identifier = opaque.record_identifier(pp_registration["record_id"])
    pp_login = _login(
        setup, "passphrase", PASSPHRASE, client_identity=pp_identity, record=pp_record, identifier=pp_identifier
    )
    unknown = opaque.password_identity("nobody@example.org")
    fake_client = opaque.client_login_start(PASSWORD, fixed("opaque/fake/login-client"))
    fake = opaque.server_login_start(
        setup,
        None,
        fake_client.message,
        credential_identifier=unknown,
        client_identity=unknown,
        seed=fixed("opaque/fake/server"),
    )
    kek_pw = kdf.kek_password(export_key, USER)
    kek_pp = kdf.kek_passphrase(pp_export, USER, CREDENTIAL_ID)
    ceremony = fixed_id("opaque/ceremony")
    session_key = _b(login["session_key"])
    ksf_cases = []
    for label in ("ksf/zero", "ksf/fixed"):
        stretch_input = bytes(64) if label == "ksf/zero" else fixed(label) + fixed(label + "/2")
        output = opaque.ksf(stretch_input)
        if output != pyca_ksf(stretch_input):
            raise RuntimeError(f"vector {label}: the binding's KSF differs from pyca Argon2id")
        ksf_cases.append({"input": _e(stretch_input), "output": _e(output)})
    login_args = {"state": login["state"], "ke2": login["ke2"], "client_identity": _e(password_identity)}
    pw_slot = _slot(kek_pw, bundle.PASSWORD_SLOT, "password")
    pp_slot = _slot(kek_pp, bundle.passphrase_slot(CREDENTIAL_ID), "passphrase")
    client_steps: dict[str, Json] = {
        "registration_start": {},
        "registration_finish": {
            "state": registration["state"],
            "response": registration["response"],
            "client_identity": _e(password_identity),
        },
        "login_start": {},
        "login_finish": login_args,
    }
    bind_args = {
        "session_key": login["session_key"],
        "ceremony_id": ceremony,
        "session_pub": _e(SESSION_PUB),
        "bind": opaque.bind(session_key, ceremony, SESSION_PUB),
    }
    return {
        "about": "OPAQUE-3DH (RFC 9807) of 04-crypto.md section 4.17 with fixed randomness (seeds of ChaCha20 in the "
        "binding): states and messages in the serialisation of opaque-ke; the KSF cross-checked with pyca Argon2id; "
        "KEK_pw, KEK_pp, the password and passphrase slots, bind_key and bind of section 3; the handle normalisation. "
        "Passwords enter OPAQUE as the UTF-8 of their NFC form.",
        "profile": {
            "ksf": opaque.KSF,
            "server_identity": opaque.SERVER_IDENTITY.decode("ascii"),
            "context": "",
            "wire_bytes": opaque.WIRE_BYTES,
        },
        "setup": {
            "seed": _e(setup_seed),
            "setup": _e(setup),
            "public_key": _e(opaque.server_public_key(setup)),
        },
        "ksf": ksf_cases,
        "password": {
            "password": PASSWORD,
            "handle_text": HANDLE_TEXT,
            "handle": handle,
            "client_identity": _e(password_identity),
            "registration": registration,
            "login": login,
            "nfd": nfd,
            "user_id": USER,
            "kek": _e(kek_pw),
            "bundle": pw_slot,
        },
        "passphrase": {
            "passphrase": PASSPHRASE,
            "credential_id": _e(CREDENTIAL_ID),
            "client_identity": _e(pp_identity),
            "registration": pp_registration,
            "login": pp_login,
            "user_id": USER,
            "kek": _e(kek_pp),
            "bundle": pp_slot,
        },
        "fake": {
            "client_identity": _e(unknown),
            "credential_identifier": _e(unknown),
            "client_seed": _e(fixed("opaque/fake/login-client")),
            "state": _e(fake_client.state),
            "ke1": _e(fake_client.message),
            "server_seed": _e(fixed("opaque/fake/server")),
            "ke2": _e(fake.message),
        },
        "bind": {
            "session_key": login["session_key"],
            "ceremony_id": ceremony,
            "session_pub": _e(SESSION_PUB),
            "bind_key": _e(kdf.bind_key(session_key, ceremony)),
            "text": _e(opaque.bind_text(ceremony, SESSION_PUB)),
            "bind": opaque.bind(session_key, ceremony, SESSION_PUB),
        },
        "handles": [{"text": text, "handle": opaque.normalize_handle(text)} for text in HANDLES],
        "invalid": [
            *(negative(f"handle_{name}", "normalize_handle", {"text": text}, HEADER) for name, text in REFUSED_HANDLES),
            *(
                negative(
                    f"message_{kind}_short",
                    "opaque_message",
                    {"kind": kind, "text": _e(bytes(size - 1))},
                    HEADER,
                )
                for kind, size in opaque.WIRE_BYTES.items()
            ),
            negative("message_ke2_padded", "opaque_message", {"kind": "ke2", "text": login["ke2"] + "="}, HEADER),
            negative(
                "login_wrong_password",
                "client_login_finish",
                {**login_args, "password": PASSWORD + "!"},
                "decrypt_failed",
            ),
            negative(
                "login_password_not_nfc_equal",
                "client_login_finish",
                {**login_args, "password": PASSWORD.replace(chr(0xFC), "u")},
                "decrypt_failed",
            ),
            negative(
                "login_other_client_identity",
                "client_login_finish",
                {
                    **login_args,
                    "password": PASSWORD,
                    "client_identity": _e(opaque.password_identity("eve@example.org")),
                },
                "decrypt_failed",
            ),
            negative(
                "login_unknown_identity_fake_answer",
                "client_login_finish",
                {
                    "state": _e(fake_client.state),
                    "ke2": _e(fake.message),
                    "client_identity": _e(unknown),
                    "password": PASSWORD,
                },
                "decrypt_failed",
            ),
            *(
                negative(f"{step}_{name}", f"client_{step}", {**args, **password}, HEADER)
                for step, args in client_steps.items()
                for name, password in BAD_PASSWORDS
            ),
            negative(
                "login_ke2_truncated",
                "client_login_finish",
                {**login_args, "password": PASSWORD, "ke2": login["ke2"][:-4]},
                HEADER,
            ),
            negative(
                "login_ke2_padded",
                "client_login_finish",
                {**login_args, "password": PASSWORD, "ke2": _e(_b(login["ke2"]) + b"\x00")},
                HEADER,
            ),
            negative(
                "registration_finish_response_padded",
                "client_registration_finish",
                {
                    **client_steps["registration_finish"],
                    "password": PASSWORD,
                    "response": _e(_b(registration["response"]) + b"\x00"),
                },
                HEADER,
            ),
            negative(
                "kek_password_short_export_key",
                "kek_password",
                {"export_key": _e(export_key[:32]), "user_id": USER},
                HEADER,
            ),
            negative(
                "kek_passphrase_empty_credential",
                "kek_passphrase",
                {"export_key": _e(pp_export), "user_id": USER, "credential_id": ""},
                HEADER,
            ),
            negative(
                "password_slot_other_user",
                "open_bundle",
                {"kek": _e(kek_pw), "user_id": OTHER_USER, "slot": pw_slot["slot"], "sealed": pw_slot["sealed"]},
                "decrypt_failed",
            ),
            negative(
                "password_slot_as_passphrase_slot",
                "open_bundle",
                {"kek": _e(kek_pw), "user_id": USER, "slot": pp_slot["slot"], "sealed": pw_slot["sealed"]},
                "decrypt_failed",
            ),
            negative(
                "passphrase_slot_other_kek",
                "open_bundle",
                {"kek": _e(kek_pw), "user_id": USER, "slot": pp_slot["slot"], "sealed": pp_slot["sealed"]},
                "decrypt_failed",
            ),
            negative(
                "password_slot_kek_of_other_user",
                "open_bundle",
                {
                    "kek": _e(kdf.kek_password(export_key, OTHER_USER)),
                    "user_id": USER,
                    "slot": pw_slot["slot"],
                    "sealed": pw_slot["sealed"],
                },
                "decrypt_failed",
            ),
            negative(
                "passphrase_slot_kek_of_other_user",
                "open_bundle",
                {
                    "kek": _e(kdf.kek_passphrase(pp_export, OTHER_USER, CREDENTIAL_ID)),
                    "user_id": USER,
                    "slot": pp_slot["slot"],
                    "sealed": pp_slot["sealed"],
                },
                "decrypt_failed",
            ),
            negative(
                "passphrase_slot_kek_of_other_credential",
                "open_bundle",
                {
                    "kek": _e(kdf.kek_passphrase(pp_export, USER, OTHER_CREDENTIAL_ID)),
                    "user_id": USER,
                    "slot": pp_slot["slot"],
                    "sealed": pp_slot["sealed"],
                },
                "decrypt_failed",
            ),
            negative("bind_other_ceremony", "verify_bind", {**bind_args, "ceremony_id": fixed_id("opaque/other")}, SIG),
            negative("bind_other_session_pub", "verify_bind", {**bind_args, "session_pub": _e(PASSKEY_PUB)}, SIG),
            negative(
                "bind_other_session_key", "verify_bind", {**bind_args, "session_key": pp_login["session_key"]}, SIG
            ),
        ],
    }


# --- access-key.json ---


def _key() -> keys.Identity:
    return identity("access-key")


def build_access_key() -> Json:
    """The access key of section 4.16: key file, fingerprint, slot, registration and login texts."""
    key, alice, key_id = _key(), identity("alice"), fixed_id("access-key/key")
    secrets = invite.invite_secrets(fixed("access-key/invite-code", 16))
    eph = fixed("access-key/slot-ephemeral")
    slot = bundle.key_slot(key_id)
    sealed = accesskey.seal_slot(key.kem_public(), USER, key_id, alice, keys.x25519_private(eph))
    file_text = accesskey.key_file(key_id, USER, key).decode("ascii")
    register: Json = {
        "invite_id": secrets.invite_id,
        "key": {"id": key_id, **key.public()},
        "pub": alice.public(),
        "user_id": USER,
    }
    register_text = accesskey.register_text(
        invite_id=secrets.invite_id,
        key_id=key_id,
        key_kem=key.kem_public(),
        key_sig=key.sig_public(),
        user_id=USER,
        user_kem=alice.kem_public(),
        user_sig=alice.sig_public(),
    )
    key_sig = accesskey.sign_text(key, register_text)
    login: Json = {
        "ceremony_id": fixed_id("access-key/ceremony"),
        "challenge": _e(fixed("access-key/challenge")),
        "key_id": key_id,
        "session_pub": _e(SESSION_PUB),
        "user_id": USER,
    }
    login_text = accesskey.login_text(
        ceremony_id=login["ceremony_id"],
        challenge=fixed("access-key/challenge"),
        key_id=key_id,
        session_pub=SESSION_PUB,
        user_id=USER,
    )
    login_sig = accesskey.sign_text(key, login_text)
    other = identity("bob")
    register_args = {**register, "signer": _e(key.sig_public()), "signature": key_sig}
    login_args = {**login, "signer": _e(key.sig_public()), "signature": login_sig}
    slot_args = {"kem_sk": _e(fixed("access-key/kem")), "user_id": USER, "key_id": key_id, "sealed": sealed}

    def file_variant(**changes: object) -> str:
        """The key file with changed fields (`None` drops a field), in canonical form."""
        content = {**json.loads(file_text), **changes}
        return json.dumps({k: v for k, v in content.items() if v is not None}, sort_keys=True, separators=(",", ":"))

    return {
        "about": "The access key of 04-crypto.md section 4.16: an X25519 + Ed25519 key pair with a UUIDv7 key_id, "
        "its key file, fingerprint and request key ID, the slot key:<key_id> HPKE-sealed to it (info bundle-key, AAD "
        "bundle), the registration text (signed by sk_inv, the identity and the key) and the login text.",
        "user": {"id": USER, **alice.public()},
        "key": {
            "id": key_id,
            "kem_sk": _e(fixed("access-key/kem")),
            "sig_sk": _e(fixed("access-key/sig")),
            **key.public(),
        },
        "fingerprint": accesskey.fingerprint(key.kem_public(), key.sig_public()),
        "request_key_id": accesskey.request_key_id(key_id),
        "key_file": file_text,
        "slot": {
            "slot": slot,
            "info": _e(accesskey.slot_info(USER, key_id)),
            "aad": _e(bundle.bundle_aad(USER, slot)),
            "ephemeral_sk": _e(eph),
            "plaintext": bundle.bundle_plaintext(alice).decode("ascii"),
            "sealed": sealed,
        },
        "register": {
            **register,
            "invite_code": _e(fixed("access-key/invite-code", 16)),
            "pk_inv": secrets.pk_inv,
            "text": _e(register_text),
            "inv_sig": b64u_encode(secrets.signing.sign(register_text)),
            "id_sig": accesskey.sign_text(alice, register_text),
            "key_sig": key_sig,
        },
        "login": {**login, "text": _e(login_text), "sig": login_sig},
        "invalid": [
            negative("file_missing_user", "parse_key_file", {"text": file_variant(user=None)}, HEADER),
            negative("file_extra_key", "parse_key_file", {"text": file_variant(label="laptop")}, HEADER),
            negative("file_version_2", "parse_key_file", {"text": file_variant(v=2)}, HEADER),
            negative("file_short_seed", "parse_key_file", {"text": file_variant(sig=_e(fixed("x", 31)))}, HEADER),
            negative("file_key_id_not_uuid7", "parse_key_file", {"text": file_variant(key_id="k")}, HEADER),
            negative("file_whitespace", "parse_key_file", {"text": file_text.replace(",", ", ")}, HEADER),
            negative("file_trailing_newline", "parse_key_file", {"text": file_text + "\n"}, HEADER),
            negative("slot_other_user", "open_key_slot", {**slot_args, "user_id": OTHER_USER}, "decrypt_failed"),
            negative(
                "slot_other_key_id",
                "open_key_slot",
                {**slot_args, "key_id": fixed_id("access-key/other")},
                "decrypt_failed",
            ),
            negative(
                "slot_other_kem", "open_key_slot", {**slot_args, "kem_sk": _e(fixed("bob/kem"))}, "decrypt_failed"
            ),
            negative("slot_short", "open_key_slot", {**slot_args, "sealed": sealed[:40]}, "hpke_short"),
            negative(
                "register_other_invite",
                "verify_key_register",
                {**register_args, "invite_id": invite.invite_secrets(fixed("other-code", 16)).invite_id},
                SIG,
            ),
            negative(
                "register_other_key_id",
                "verify_key_register",
                {**register_args, "key": {**register["key"], "id": fixed_id("access-key/other")}},
                SIG,
            ),
            negative(
                "register_other_key_kem",
                "verify_key_register",
                {**register_args, "key": {**register["key"], "kem": other.public()["kem"]}},
                SIG,
            ),
            negative(
                "register_other_key_sig",
                "verify_key_register",
                {**register_args, "key": {**register["key"], "sig": other.public()["sig"]}},
                SIG,
            ),
            negative(
                "register_other_pub_kem",
                "verify_key_register",
                {**register_args, "pub": {**register["pub"], "kem": other.public()["kem"]}},
                SIG,
            ),
            negative(
                "register_other_pub_sig",
                "verify_key_register",
                {**register_args, "pub": {**register["pub"], "sig": other.public()["sig"]}},
                SIG,
            ),
            negative("register_other_user", "verify_key_register", {**register_args, "user_id": OTHER_USER}, SIG),
            negative(
                "register_signed_by_identity",
                "verify_key_register",
                {**register_args, "signature": accesskey.sign_text(alice, register_text)},
                SIG,
            ),
            negative("register_short_invite_id", "verify_key_register", {**register_args, "invite_id": "AAAA"}, HEADER),
            negative(
                "login_other_ceremony",
                "verify_key_login",
                {**login_args, "ceremony_id": fixed_id("access-key/ceremony-2")},
                SIG,
            ),
            negative(
                "login_other_challenge",
                "verify_key_login",
                {**login_args, "challenge": _e(fixed("access-key/challenge-2"))},
                SIG,
            ),
            negative(
                "login_other_key_id", "verify_key_login", {**login_args, "key_id": fixed_id("access-key/other")}, SIG
            ),
            negative(
                "login_other_session_pub", "verify_key_login", {**login_args, "session_pub": _e(PASSKEY_PUB)}, SIG
            ),
            negative("login_other_user", "verify_key_login", {**login_args, "user_id": OTHER_USER}, SIG),
            negative(
                "login_short_challenge",
                "verify_key_login",
                {**login_args, "challenge": _e(fixed("access-key/challenge", 16))},
                HEADER,
            ),
            negative(
                "login_compressed_session_pub",
                "verify_key_login",
                {**login_args, "session_pub": _e(SESSION_PUB[:33])},
                HEADER,
            ),
        ],
    }


# --- method.json ---


def _methods() -> list[Json]:
    """One method-add signature per kind, over the slot of that kind."""
    alice = identity("alice")
    key, key_id = _key(), fixed_id("access-key/key")
    pw_record = opaque_record("password")
    pp_record = opaque_record("passphrase")
    rec_code = fixed("recovery-code", 16)
    kinds: list[tuple[str, str, bytes, str, str]] = [
        ("passkey", fixed_id("method/passkey"), PASSKEY_PUB, bundle.passkey_slot(CREDENTIAL_ID), "passkey"),
        (
            "passphrase",
            fixed_id("method/passkey"),
            PASSKEY_PUB + pp_record,
            bundle.passphrase_slot(CREDENTIAL_ID),
            "passphrase",
        ),
        ("password", fixed_id("method/password"), pw_record, bundle.PASSWORD_SLOT, "password"),
        ("key", key_id, key.kem_public() + key.sig_public(), bundle.key_slot(key_id), "key"),
        ("recovery", "", kdf.recovery_id_raw(rec_code), bundle.RECOVERY_SLOT, "recovery"),
    ]
    found = []
    for kind, method_id, material, slot, label in kinds:
        if kind == "key":
            bundle_ct = accesskey.seal_slot(
                key.kem_public(), USER, key_id, alice, keys.x25519_private(fixed("access-key/slot-ephemeral"))
            )
        else:
            kek = fixed(f"method/{label}/kek")
            bundle_ct = bundle.seal_bundle(kek, USER, slot, alice, fixed(f"method/{label}/nonce", 12))
        text = method.method_add_text(
            kind=kind, method_id=method_id, material=material, slot=slot, bundle_ct=bundle_ct, user_id=USER
        )
        entry: Json = {
            "kind": kind,
            "method_id": method_id,
            "material": _e(material),
            "material_hash": method.material_hash(kind, material),
            "slot": slot,
            "bundle_ct": bundle_ct,
            "bundle_hash": method.bundle_hash(bundle_ct),
            "user_id": USER,
            "text": _e(text),
            "method_sig": method.sign_method(alice.sig, text),
        }
        if kind == "key":
            entry["pop"] = accesskey.sign_text(key, text)
        found.append(entry)
    return found


def opaque_record(label: str) -> bytes:
    """The 192-byte record of the `opaque.json` registration `label` (fixed randomness)."""
    setup = opaque.server_setup(fixed("opaque/setup"))
    secret = PASSWORD if label == "password" else PASSPHRASE
    identity_bytes = (
        opaque.password_identity(HANDLE_TEXT) if label == "password" else opaque.passphrase_identity(CREDENTIAL_ID)
    )
    return _register(setup, label, secret, identity_bytes)[1]


def build_method() -> Json:
    """`method_sig` of every kind and the proof text of section 4.18."""
    alice, key = identity("alice"), _key()
    methods = _methods()
    password = next(entry for entry in methods if entry["kind"] == "password")
    base = {k: password[k] for k in ("kind", "method_id", "material_hash", "slot", "bundle_hash", "user_id")} | {
        "signer": alice.public()["sig"],
        "signature": password["method_sig"],
    }
    recovery_entry = next(entry for entry in methods if entry["kind"] == "recovery")
    recovery_args = {
        k: recovery_entry[k] for k in ("kind", "method_id", "material_hash", "slot", "bundle_hash", "user_id")
    } | {"signer": alice.public()["sig"], "signature": recovery_entry["method_sig"]}
    key_entry = next(entry for entry in methods if entry["kind"] == "key")
    key_args = {k: key_entry[k] for k in ("kind", "method_id", "material_hash", "slot", "bundle_hash", "user_id")} | {
        "signer": alice.public()["sig"],
        "signature": key_entry["method_sig"],
    }
    other_hash = method.bundle_hash(_e(fixed("method/other-bundle")))
    proof: Json = {
        "ceremony_id": fixed_id("method/ceremony"),
        "challenge": _e(fixed("method/challenge")),
        "key_id": fixed_id("access-key/key"),
        "user_id": USER,
    }
    proof_text = method.proof_text(
        ceremony_id=proof["ceremony_id"],
        challenge=fixed("method/challenge"),
        key_id=proof["key_id"],
        user_id=USER,
    )
    proof_sig = accesskey.sign_text(key, proof_text)
    proof_args = {**proof, "signer": key.public()["sig"], "signature": proof_sig}
    return {
        "about": "The method-add signature of 04-crypto.md section 4.18: method_sig of the identity over "
        "P||'method-add\\0'||canonical({bundle, kind, material, method, slot, user}) for every kind (with the pop of "
        "an access key), one negative vector per bound field, and the proof text of an access key.",
        "identity": {"user_id": USER, **alice.public()},
        "access_key": key.public(),
        "recovery_code": _e(fixed("recovery-code", 16)),
        "recovery_id": recovery.recovery_id(fixed("recovery-code", 16)),
        "material_bytes": method.MATERIAL_BYTES,
        "methods": methods,
        "proof": {**proof, "text": _e(proof_text), "sig": proof_sig},
        "invalid": [
            negative("method_other_bundle", "verify_method", {**base, "bundle_hash": other_hash}, SIG),
            negative(
                "method_other_kind_key",
                "verify_method",
                {**base, "kind": "key", "slot": bundle.key_slot(fixed_id("access-key/key"))},
                SIG,
            ),
            negative(
                "method_other_kind_passphrase",
                "verify_method",
                {**base, "kind": "passphrase", "slot": bundle.passphrase_slot(CREDENTIAL_ID)},
                SIG,
            ),
            negative("method_other_material", "verify_method", {**base, "material_hash": other_hash}, SIG),
            negative("method_other_method", "verify_method", {**base, "method_id": fixed_id("method/other")}, SIG),
            negative(
                "method_other_slot",
                "verify_method",
                {**key_args, "slot": bundle.key_slot(fixed_id("access-key/other"))},
                SIG,
            ),
            negative("method_other_user", "verify_method", {**base, "user_id": OTHER_USER}, SIG),
            negative(
                "method_signed_by_other_identity",
                "verify_method",
                {**base, "signer": identity("bob").public()["sig"]},
                SIG,
            ),
            negative("method_slot_of_other_kind", "verify_method", {**base, "slot": bundle.RECOVERY_SLOT}, HEADER),
            negative("method_unknown_kind", "verify_method", {**base, "kind": "email"}, HEADER),
            negative("method_kind_not_text", "verify_method", {**base, "kind": ["password"]}, HEADER),
            negative(
                "material_kind_not_text", "material_hash", {"kind": {"password": 1}, "material": _e(bytes(192))}, HEADER
            ),
            negative(
                "method_recovery_with_method_id",
                "verify_method",
                {**recovery_args, "method_id": fixed_id("method/other")},
                HEADER,
            ),
            negative("method_password_without_method_id", "verify_method", {**base, "method_id": ""}, HEADER),
            negative("method_short_bundle_hash", "verify_method", {**base, "bundle_hash": "AAAA"}, HEADER),
            negative(
                "material_password_record_191_bytes",
                "material_hash",
                {"kind": "password", "material": _e(bytes(191))},
                HEADER,
            ),
            negative(
                "material_passphrase_without_passkey",
                "material_hash",
                {"kind": "passphrase", "material": _e(bytes(192))},
                HEADER,
            ),
            negative(
                "proof_other_ceremony",
                "verify_method_proof",
                {**proof_args, "ceremony_id": fixed_id("method/ceremony-2")},
                SIG,
            ),
            negative(
                "proof_other_challenge",
                "verify_method_proof",
                {**proof_args, "challenge": _e(fixed("method/challenge-2"))},
                SIG,
            ),
            negative(
                "proof_other_key_id", "verify_method_proof", {**proof_args, "key_id": fixed_id("access-key/other")}, SIG
            ),
            negative("proof_other_user", "verify_method_proof", {**proof_args, "user_id": OTHER_USER}, SIG),
            negative(
                "proof_signed_by_identity",
                "verify_method_proof",
                {**proof_args, "signer": alice.public()["sig"]},
                SIG,
            ),
        ],
    }


SECTIONS = (
    Section("opaque", build_opaque),
    Section("access-key", build_access_key),
    Section("method", build_method),
)
