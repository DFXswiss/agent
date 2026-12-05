"""Copied from tests/platform/hub/crypto/test_opaque.py.

The OPAQUE profile of the one account model (04-crypto.md sections 3 and 4.17, ADR-563 sections 3 and 4) through
the repository's own binding: full registrations and logins, the fake answer, the refusals, the KSF against pyca
`Argon2id`, the handles, the identities and the session binding."""

from __future__ import annotations

import hashlib
import hmac as std_hmac
import unicodedata
from collections.abc import Callable

import agent_opaque
import pytest
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from agent_runner.crypto import kdf, opaque
from agent_runner.crypto.encoding import P, b64u_encode
from agent_runner.crypto.errors import CryptoError

SETUP = opaque.server_setup(bytes(32))
HANDLE = "alice@example.org"
RECORD_ID = "0192f3a0-0000-7000-8000-000000000001"
CEREMONY = "0192f3a0-0000-7000-8000-000000000002"
USER = "0192f3a0-0000-7000-8000-000000000003"
SESSION_PUB = b"\x04" + bytes(range(64))
NBSP, IDEOGRAPHIC_SPACE, BOM, OGHAM_SPACE = chr(0xA0), chr(0x3000), chr(0xFEFF), chr(0x1680)
U_UMLAUT, A_UMLAUT, E_ACUTE, COMBINING_ACUTE = chr(0xFC), chr(0xC4), chr(0xE9), chr(0x301)
GREEN = "Gr" + U_UMLAUT + "ne Wiese"


def refused(code: str) -> pytest.RaisesExc[CryptoError]:
    return pytest.raises(CryptoError, match=f"^{code}$")


def register(password: str, client_identity: bytes, record_id: str = RECORD_ID) -> tuple[bytes, bytes]:
    identifier = opaque.record_identifier(record_id)
    started = opaque.client_registration_start(password)
    response = opaque.server_registration(SETUP, started.message, identifier)
    done = opaque.client_registration_finish(started.state, password, response, client_identity)
    return done.record, done.export_key


def test_registration_and_login_agree_on_the_keys() -> None:
    identity = opaque.password_identity(HANDLE)
    record, export_key = register("correct horse battery staple", identity)
    assert len(record) == opaque.WIRE_BYTES["registration_record"]
    assert len(export_key) == kdf.EXPORT_KEY_BYTES
    started = opaque.client_login_start("correct horse battery staple")
    assert len(started.message) == opaque.WIRE_BYTES["ke1"]
    identifier = opaque.record_identifier(RECORD_ID)
    server = opaque.server_login_start(
        SETUP, record, started.message, credential_identifier=identifier, client_identity=identity
    )
    assert len(server.message) == opaque.WIRE_BYTES["ke2"]
    client = opaque.client_login_finish(started.state, "correct horse battery staple", server.message, identity)
    assert len(client.ke3) == opaque.WIRE_BYTES["ke3"]
    assert client.export_key == export_key
    assert opaque.server_login_finish(server.state, client.ke3, identity) == client.session_key


def test_the_password_enters_as_its_nfc_form() -> None:
    identity = opaque.passphrase_identity(b"credential")
    record, export_key = register(GREEN, identity)
    decomposed = unicodedata.normalize("NFD", GREEN)
    assert decomposed != GREEN
    started = opaque.client_login_start(decomposed)
    server = opaque.server_login_start(
        SETUP,
        record,
        started.message,
        credential_identifier=opaque.record_identifier(RECORD_ID),
        client_identity=identity,
    )
    assert opaque.client_login_finish(started.state, decomposed, server.message, identity).export_key == export_key
    assert opaque.password_bytes(decomposed) == GREEN.encode()


def test_a_wrong_password_fails_both_sides() -> None:
    identity = opaque.password_identity(HANDLE)
    record, _ = register("right", identity)
    identifier = opaque.record_identifier(RECORD_ID)
    started = opaque.client_login_start("wrong")
    server = opaque.server_login_start(
        SETUP, record, started.message, credential_identifier=identifier, client_identity=identity
    )
    with refused("decrypt_failed"):
        opaque.client_login_finish(started.state, "wrong", server.message, identity)
    with refused("signature_invalid"):
        opaque.server_login_finish(server.state, bytes(64), identity)


def test_an_unknown_identity_gets_a_fake_answer_of_the_same_form() -> None:
    unknown = opaque.password_identity("nobody@example.org")
    started = opaque.client_login_start("anything", bytes(32))
    first = opaque.server_login_start(
        SETUP, None, started.message, credential_identifier=unknown, client_identity=unknown, seed=bytes(32)
    )
    again = opaque.server_login_start(
        SETUP, None, started.message, credential_identifier=unknown, client_identity=unknown, seed=bytes(32)
    )
    assert first.message == again.message
    assert len(first.message) == opaque.WIRE_BYTES["ke2"]
    with refused("decrypt_failed"):
        opaque.client_login_finish(started.state, "anything", first.message, unknown)


def test_seeds_make_every_step_deterministic() -> None:
    identity = opaque.password_identity(HANDLE)
    seed = hashlib.sha256(b"seed").digest()
    one = opaque.client_registration_start("pw", seed)
    two = opaque.client_registration_start("pw", seed)
    assert (one.state, one.message) == (two.state, two.message)
    response = opaque.server_registration(SETUP, one.message, b"id")
    assert response == opaque.server_registration(SETUP, two.message, b"id")
    assert len(response) == opaque.WIRE_BYTES["registration_response"]
    first = opaque.client_registration_finish(one.state, "pw", response, identity, seed)
    assert first == opaque.client_registration_finish(two.state, "pw", response, identity, seed)
    assert opaque.server_setup(seed) == opaque.server_setup(seed) != opaque.server_setup()
    assert len(opaque.server_public_key(SETUP)) == 32


@pytest.mark.parametrize("seed", [bytes(31), bytes(33)])
def test_a_seed_has_32_bytes(seed: bytes) -> None:
    with refused("header_invalid"):
        opaque.client_login_start("pw", seed)


def test_malformed_inputs_are_header_invalid() -> None:
    identity = opaque.password_identity(HANDLE)
    started = opaque.client_login_start("pw")
    with refused("header_invalid"):
        opaque.server_public_key(b"no setup")
    with refused("header_invalid"):
        opaque.server_registration(SETUP, bytes(31), b"id")
    with refused("header_invalid"):
        opaque.server_login_start(
            SETUP, bytes(191), started.message, credential_identifier=b"id", client_identity=identity
        )
    with refused("header_invalid"):
        opaque.server_login_finish(b"no state", bytes(64), identity)
    with refused("header_invalid"):
        opaque.client_registration_finish(b"no state", "pw", bytes(64), identity)
    with refused("header_invalid"):
        opaque.client_login_finish(started.state, "pw", bytes(319), identity)
    with refused("header_invalid"):
        opaque.ksf(bytes(63))


def test_a_binding_error_other_than_a_failed_login_is_header_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object) -> tuple[bytes, bytes]:
        raise ValueError("anything else")

    monkeypatch.setattr(agent_opaque, "client_login_finish", broken)
    with refused("header_invalid"):
        opaque.client_login_finish(b"state", "pw", bytes(320), b"identity")


def test_ksf_is_argon2id_of_the_profile() -> None:
    stretch_input = hashlib.sha512(b"oprf output").digest()
    expected = Argon2id(salt=bytes(16), length=64, iterations=3, lanes=4, memory_cost=65536).derive(stretch_input)
    assert opaque.ksf(stretch_input) == expected
    assert opaque.KSF == {"m": 65536, "p": 4, "t": 3}


@pytest.mark.parametrize("password", ["", 7, None, "lone " + chr(0xD800) + " surrogate"])
def test_a_password_is_non_empty_text(password: object) -> None:
    with refused("header_invalid"):
        opaque.password_bytes(password)


@pytest.mark.parametrize(
    ("text", "handle"),
    [
        ("alice@example.org", "alice@example.org"),
        (" \t" + IDEOGRAPHIC_SPACE + "ALICE@Example.Org" + BOM + "\n" + NBSP, "alice@example.org"),
        (
            "cafe" + COMBINING_ACUTE + "@b" + U_UMLAUT + "cher.example",
            "caf" + E_ACUTE + "@b" + U_UMLAUT + "cher.example",
        ),
        (A_UMLAUT + "rger@EXAMPLE.org", A_UMLAUT + "rger@example.org"),
        ("a@b.c", "a@b.c"),
        ("x" * 64 + "@example.org", "x" * 64 + "@example.org"),
        ("a@" + "b" * 248 + ".org", "a@" + "b" * 248 + ".org"),
    ],
)
def test_handles_are_normalised(text: str, handle: str) -> None:
    assert opaque.normalize_handle(text) == handle


@pytest.mark.parametrize(
    "text",
    [
        7,
        "",
        " " + NBSP + IDEOGRAPHIC_SPACE,
        "example.org",
        "a@b@example.org",
        "@example.org",
        "x" * 65 + "@example.org",
        "a@b.",
        "a@example",
        "a@.example",
        "a@example.",
        "a b@example.org",
        "a" + NBSP + "b@example.org",
        "a" + OGHAM_SPACE + "b@example.org",
        "a\x01b@example.org",
        "a\x7fb@example.org",
        "a" + chr(0xD800) + "b@example.org",
        "a@" + "b" * 249 + ".org",
    ],
)
def test_refused_handles(text: object) -> None:
    with refused("header_invalid"):
        opaque.normalize_handle(text)


def test_identities_and_record_identifier() -> None:
    assert opaque.password_identity(" Alice@Example.org ") == P + b"opaque-cid\x00password\x00alice@example.org"
    assert opaque.passphrase_identity(b"\xfb\xff") == P + b"opaque-cid\x00passphrase\x00-_8"
    assert opaque.record_identifier(RECORD_ID) == P + b"opaque-rid\x00" + RECORD_ID.encode()
    assert opaque.SERVER_IDENTITY == b"agent.dfx.swiss/v1/opaque-server"
    with refused("header_invalid"):
        opaque.passphrase_identity(b"")
    with refused("header_invalid"):
        opaque.passphrase_identity("text")  # type: ignore[arg-type]
    with refused("header_invalid"):
        opaque.record_identifier("not-a-uuid")


def test_wire_messages_have_their_lengths() -> None:
    for kind, size in opaque.WIRE_BYTES.items():
        assert opaque.message(kind, b64u_encode(bytes(size))) == bytes(size)
        with refused("header_invalid"):
            opaque.message(kind, b64u_encode(bytes(size + 1)))


def test_bind_authenticates_the_session_key_of_one_login() -> None:
    session_key = hashlib.sha512(b"session").digest()
    text = opaque.bind_text(CEREMONY, SESSION_PUB)
    pub = b64u_encode(SESSION_PUB).encode()
    assert text == P + b'session-bind\x00{"ceremony":"' + CEREMONY.encode() + b'","session_pub":"' + pub + b'"}'
    key = kdf.bind_key(session_key, CEREMONY)
    expected = b64u_encode(std_hmac.new(key, text, hashlib.sha256).digest())
    assert opaque.bind(session_key, CEREMONY, SESSION_PUB) == expected
    opaque.verify_bind(session_key, CEREMONY, SESSION_PUB, expected)
    for wrong in (expected[:-1] + ("A" if expected[-1] != "A" else "B"), 7, E_ACUTE):
        with refused("signature_invalid"):
            opaque.verify_bind(session_key, CEREMONY, SESSION_PUB, wrong)
    with refused("header_invalid"):
        opaque.bind_text(CEREMONY, SESSION_PUB[:33])


def test_slot_keys_of_the_export_key() -> None:
    export_key = hashlib.sha512(b"export").digest()
    assert kdf.kek_password(export_key, USER) == kdf.hkdf(export_key, P + b"password-kek\x00" + USER.encode())
    assert kdf.kek_passphrase(export_key, USER, b"cred") == kdf.hkdf(
        export_key, P + b"passphrase-kek\x00" + USER.encode() + b"\x00cred"
    )
    calls: list[Callable[[], object]] = [
        lambda: kdf.kek_password(export_key[:32], USER),
        lambda: kdf.kek_password(export_key, "user"),
        lambda: kdf.kek_passphrase(export_key, USER, b""),
        lambda: kdf.kek_passphrase(export_key, USER, "cred"),  # type: ignore[arg-type]
        lambda: kdf.bind_key(export_key, "ceremony"),
    ]
    for call in calls:
        with refused("header_invalid"):
            call()
