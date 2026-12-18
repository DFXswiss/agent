"""U-HUB-deploy (passkey): the passkey signature format of ADR-849 section 1 - a WebAuthn assertion over the SSHSIG
signed-data blob, wrapped unchanged as a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature - with a software
P-256 key standing in for the authenticator, checked against the shared vector, the system's `ssh-keygen -Y verify`
(skipped only where `ssh-keygen` is missing) and the counting of the deploy gate: two distinct keys, whatever their
person."""

from __future__ import annotations

import functools
import hashlib
import json
import re
import shutil
import struct
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.deploy import sshsig

ROOT = Path(__file__).resolve().parents[4]
VECTOR: dict[str, Any] = json.loads((ROOT / "contracts/vectors/deploy/passkey.json").read_text(encoding="utf-8"))
RP = "agent.dfx.swiss"
ORIGIN = "https://agent.dfx.swiss"
TEXT = VECTOR["message"].encode("ascii")
SSH_KEYGEN = shutil.which("ssh-keygen")
needs_ssh_keygen = pytest.mark.skipif(SSH_KEYGEN is None, reason="ssh-keygen is not installed")
# the line of `ssh-keygen -Y verify` the gate reads (deploy_gate.py VERIFY_LINE_RE)
VERIFY_LINE_RE = re.compile(r'^Good "([^"]*)" signature for (\S+) with \S+ key (SHA256:[A-Za-z0-9+/]{43})$')


@dataclass(frozen=True)
class Assertion:
    """What a WebAuthn `get` ceremony returns."""

    authenticator_data: bytes
    client_data_json: bytes
    der_signature: bytes


class Authenticator:
    """A software P-256 key that answers a WebAuthn `get` ceremony as a platform authenticator does."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.point = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.counter = 0

    def assertion(self, challenge: bytes, flags: int = 0x05, tail: str = ',"crossOrigin":false}') -> Assertion:
        self.counter += 1
        client_data = sshsig.client_data_prefix(challenge, ORIGIN) + tail.encode("ascii")
        auth_data = hashlib.sha256(RP.encode()).digest() + bytes([flags]) + struct.pack(">I", self.counter)
        der = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return Assertion(auth_data, client_data, der)

    def fresh(self, text: bytes = TEXT) -> Assertion:
        return self.assertion(sshsig.signed_data(text, sshsig.NS_PRD))

    def approve(self, text: bytes = TEXT) -> str:
        return wrap(self.fresh(text), self.point, text=text)


def wrap(assertion: Assertion, point: bytes, *, text: bytes = TEXT, origin: str = ORIGIN) -> str:
    return sshsig.wrap_assertion(
        message=text,
        point=point,
        application=RP,
        origin=origin,
        authenticator_data=assertion.authenticator_data,
        client_data_json=assertion.client_data_json,
        der_signature=assertion.der_signature,
    )


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(CryptoError) as refused:
        call()
    return refused.value.code


def _verify(armored: str, point: bytes, text: bytes = TEXT) -> None:
    blob = sshsig.blob_of_armored(armored)
    sshsig.verify_webauthn(blob, text, point=point, application=RP, origin=ORIGIN)


def _keygen(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    assert SSH_KEYGEN is not None
    return subprocess.run([SSH_KEYGEN, *args], input=stdin, capture_output=True, check=False)


def _line(principal: str, point: bytes) -> str:
    return sshsig.allowed_signers_line(point, RP).replace(sshsig.PRINCIPAL_PLACEHOLDER, principal, 1)


def _gate_count(tmp_path: Path, allowed: list[str], signatures: list[str], text: bytes = TEXT) -> set[str]:
    """The keys the deploy gate counts: `find-principals`, then `-Y verify`, counted by the printed fingerprint."""
    allowed_file = tmp_path / "allowed_signers"
    allowed_file.write_text("\n".join(allowed) + "\n", encoding="ascii")
    counted: set[str] = set()
    for index, armored in enumerate(signatures):
        sig = tmp_path / f"{index}.sig"
        sig.write_text(armored, encoding="ascii")
        found = _keygen("-Y", "find-principals", "-s", str(sig), "-f", str(allowed_file))
        for principal in found.stdout.decode().split():
            args = ["-Y", "verify", "-f", str(allowed_file), "-I", principal, "-n", sshsig.NS_PRD, "-s", str(sig)]
            for line in _keygen(*args, stdin=text).stdout.decode().splitlines():
                match = VERIFY_LINE_RE.match(line.strip())
                if match and match.group(1) == sshsig.NS_PRD and match.group(2) == principal:
                    counted.add(match.group(3))
    return counted


def _vector_assertion() -> Assertion:
    return Assertion(
        b64u_decode(VECTOR["authenticator_data"]),
        VECTOR["client_data_json"].encode("ascii"),
        b64u_decode(VECTOR["der_signature"]),
    )


def test_the_shared_vector_is_built_byte_for_byte() -> None:
    point = b64u_decode(VECTOR["point"])
    armored = wrap(_vector_assertion(), point)
    assert armored == VECTOR["armored"]
    assert b64u_encode(sshsig.signed_data(TEXT, sshsig.NS_PRD)) == VECTOR["signed_data"]
    assert sshsig.sk_key_line(point, RP) == VECTOR["key_line"]
    assert sshsig.key_fingerprint_of(armored) == VECTOR["fingerprint"]
    assert sshsig.allowed_signers_line(point, RP) == f'<principal> namespaces="dfx-deploy-prd" {VECTOR["key_line"]}'
    _verify(armored, point)


def test_a_wrapped_assertion_verifies_and_binds_the_text() -> None:
    authenticator = Authenticator()
    armored = authenticator.approve()
    _verify(armored, authenticator.point)
    other = TEXT.replace(b"prd-host", b"stg-host")
    assert _code(lambda: _verify(armored, authenticator.point, other)) == "signature_invalid"
    assert _code(lambda: _verify(armored, Authenticator().point)) == "signature_invalid"


def test_a_release_approval_signs_and_verifies_in_its_own_namespace_only() -> None:
    """ADR-1684: the same passkey signs a release approval in `dfx-release`; a signature verifies only in the namespace
    it names, and no namespace outside the two of an approval passkey is wrapped or verified."""
    authenticator = Authenticator()
    assertion = authenticator.assertion(sshsig.signed_data(TEXT, sshsig.NS_RELEASE))
    armored = sshsig.wrap_assertion(
        message=TEXT,
        point=authenticator.point,
        application=RP,
        origin=ORIGIN,
        authenticator_data=assertion.authenticator_data,
        client_data_json=assertion.client_data_json,
        der_signature=assertion.der_signature,
        namespace=sshsig.NS_RELEASE,
    )
    blob = sshsig.blob_of_armored(armored)
    assert sshsig.parse(blob).namespace == "dfx-release"

    def verify(namespace: str, signed: bytes = blob) -> None:
        sshsig.verify_webauthn(
            signed, TEXT, point=authenticator.point, application=RP, origin=ORIGIN, namespace=namespace
        )

    verify(sshsig.NS_RELEASE)
    assert _code(lambda: verify(sshsig.NS_PRD)) == "signature_invalid"
    assert _code(lambda: _verify(armored, authenticator.point)) == "signature_invalid"  # the default stays production
    production = sshsig.blob_of_armored(authenticator.approve())
    verify(sshsig.NS_PRD, production)
    assert _code(lambda: verify(sshsig.NS_RELEASE, production)) == "signature_invalid"
    assert _code(lambda: verify(sshsig.NS_HUB)) == "signature_invalid"
    assert _code(lambda: wrap_in(authenticator, assertion, sshsig.NS_HUB)) == "header_invalid"
    # an assertion over the production blob is no release approval
    assert _code(lambda: wrap_in(authenticator, authenticator.fresh(), sshsig.NS_RELEASE)) == "header_invalid"


def wrap_in(authenticator: Authenticator, assertion: Assertion, namespace: str) -> str:
    return sshsig.wrap_assertion(
        message=TEXT,
        point=authenticator.point,
        application=RP,
        origin=ORIGIN,
        authenticator_data=assertion.authenticator_data,
        client_data_json=assertion.client_data_json,
        der_signature=assertion.der_signature,
        namespace=namespace,
    )


@pytest.mark.parametrize(("r", "length"), [(2**255, 33), (1, 1)], ids=["high_bit", "small"])
def test_r_and_s_are_written_as_mpint(r: int, length: int) -> None:
    point = b64u_decode(VECTOR["point"])
    assertion = replace(_vector_assertion(), der_signature=encode_dss_signature(r, r))
    inner = sshsig.parse(sshsig.blob_of_armored(wrap(assertion, point))).signature
    rs, _ = sshsig._read(inner, len(sshsig.WEBAUTHN_SK) + 4)
    assert rs[:4] == struct.pack(">I", length)
    assert int.from_bytes(rs[4 : 4 + length], "big") == r


@needs_ssh_keygen
def test_ssh_keygen_accepts_the_shared_vector_and_refuses_another_text(tmp_path: Path) -> None:
    point = b64u_decode(VECTOR["point"])
    assert _gate_count(tmp_path, [_line("alice", point)], [VECTOR["armored"]]) == {VECTOR["fingerprint"]}
    other = TEXT.replace(b"prd-host", b"stg-host")
    assert _gate_count(tmp_path, [_line("alice", point)], [VECTOR["armored"]], other) == set()


@needs_ssh_keygen
def test_two_keys_of_one_person_count_twice_and_one_key_counts_once(tmp_path: Path) -> None:
    first, second = Authenticator(), Authenticator()
    allowed = [_line("alice", first.point), _line("alice", second.point)]
    assert len(_gate_count(tmp_path, allowed, [first.approve(), second.approve()])) == 2
    assert len(_gate_count(tmp_path, allowed, [first.approve(), first.approve()])) == 1
    assert len(_gate_count(tmp_path, allowed, [first.approve()])) == 1


@needs_ssh_keygen
def test_a_key_outside_the_list_counts_nothing(tmp_path: Path) -> None:
    listed, other = Authenticator(), Authenticator()
    assert _gate_count(tmp_path, [_line("alice", listed.point)], [other.approve()]) == set()


@pytest.mark.parametrize(
    ("flags", "tail"),
    [
        (0x04, ',"crossOrigin":false}'),
        (0x01, ',"crossOrigin":false}'),
        (0x45, ',"crossOrigin":false}'),
        (0x85, ',"crossOrigin":false}'),
        (0x05, ',"crossOrigin":true}'),
        (0x05, ',"crossOrigin":'),
    ],
    ids=["no_presence", "no_verification", "attested_data", "extensions", "cross_origin", "not_json"],
)
def test_an_assertion_the_gate_would_refuse_is_not_wrapped(flags: int, tail: str) -> None:
    authenticator = Authenticator()
    assertion = authenticator.assertion(sshsig.signed_data(TEXT, sshsig.NS_PRD), flags, tail)
    assert _code(lambda: wrap(assertion, authenticator.point)) == "header_invalid"


def test_an_assertion_for_another_challenge_rp_or_form_is_not_wrapped() -> None:
    authenticator = Authenticator()
    point = authenticator.point
    assert _code(lambda: wrap(authenticator.fresh(b"another text\n"), point)) == "header_invalid"
    good = authenticator.fresh()
    foreign_rp = replace(good, authenticator_data=bytes(32) + good.authenticator_data[32:])
    longer = replace(good, authenticator_data=good.authenticator_data + b"\x00")
    bad_der = replace(good, der_signature=b"\x30\x00")
    zero_r = replace(good, der_signature=encode_dss_signature(0, 1))
    deep = replace(good, client_data_json=DEEP)
    for assertion in (foreign_rp, longer, bad_der, zero_r, deep):
        assert _code(functools.partial(wrap, assertion, point)) == "header_invalid"


@pytest.mark.parametrize("origin", ['https://agent.dfx.swiss"', "https://agent.dfx.swissä"])
def test_an_origin_outside_the_form_is_refused(origin: str) -> None:
    authenticator = Authenticator()
    assertion = authenticator.fresh()
    assert _code(lambda: wrap(assertion, authenticator.point, origin=origin)) == "header_invalid"


@pytest.mark.parametrize(
    ("point", "application"),
    [(bytes(65), RP), (b"\x04" + bytes(63), RP), (b"\x04" + bytes(64), ""), (b"\x04" + bytes(64), "ägent")],
    ids=["not_uncompressed", "short", "no_application", "application_not_ascii"],
)
def test_a_key_blob_needs_a_point_and_an_ascii_application(point: bytes, application: str) -> None:
    assert _code(lambda: sshsig.sk_key_blob(point, application)) == "header_invalid"


def _s(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _mp(value: int) -> bytes:
    raw = value.to_bytes(32, "big").lstrip(b"\x00")
    return _s(b"\x00" + raw if raw[0] & 0x80 else raw)


def _inner(
    *, rs: bytes | None = None, origin: bytes = b"", ext: bytes = b"", kind: bytes = b"", client: bytes = b""
) -> bytes:
    """The inner webauthn-sk signature of the shared vector, with one field replaced."""
    sig = sshsig.parse_webauthn(sshsig.parse(sshsig.blob_of_armored(VECTOR["armored"])).signature)
    pair = _mp(sig.r) + _mp(sig.s) if rs is None else rs
    head = _s(kind or sshsig.WEBAUTHN_SK) + _s(pair) + bytes([sig.flags]) + sig.counter
    return head + _s(origin or ORIGIN.encode("ascii")) + _s(client or sig.client_data) + _s(ext)


DEEP = sshsig.client_data_prefix(sshsig.signed_data(TEXT, sshsig.NS_PRD), ORIGIN) + b',"a":' + b"[" * 100_000


def _outer(inner: bytes, *, namespace: bytes = b"dfx-deploy-prd", hash_alg: bytes = b"sha512") -> bytes:
    point = b64u_decode(VECTOR["point"])
    head = sshsig.MAGIC + struct.pack(">I", 1) + _s(sshsig.sk_key_blob(point, RP)) + _s(namespace) + _s(b"")
    return head + _s(hash_alg) + _s(inner)


def _verify_blob(blob: bytes) -> None:
    sshsig.verify_webauthn(blob, TEXT, point=b64u_decode(VECTOR["point"]), application=RP, origin=ORIGIN)


def test_the_shared_vector_reassembles_and_verifies() -> None:
    _verify_blob(_outer(_inner()))


@pytest.mark.parametrize(
    ("blob", "code"),
    [
        (_outer(_inner(), namespace=b"dfx-deploy-stg"), "signature_invalid"),
        (_outer(_inner(), hash_alg=b"md5"), "signature_invalid"),
        (_outer(_inner(origin=b"https://other.example")), "signature_invalid"),
        (_outer(_inner(ext=b"\x00")), "signature_invalid"),
        (_outer(_inner(kind=b"sk-ecdsa-sha2-nistp256@openssh.com")), "header_invalid"),
        (_outer(_inner() + b"\x00"), "header_invalid"),
        (_outer(_inner(client=DEEP)), "signature_invalid"),
        (_outer(_s(sshsig.WEBAUTHN_SK) + _s(b"")), "header_invalid"),
        (_outer(_inner(rs=_mp(1) + _mp(1) + b"\x00")), "header_invalid"),
        (_outer(_inner(rs=_s(b"") + _mp(1))), "header_invalid"),
        (_outer(_inner(rs=_s(b"\x80") + _mp(1))), "header_invalid"),
        (_outer(_inner(rs=_s(b"\x01" + bytes(32)) + _mp(1))), "header_invalid"),
        (_outer(_inner(rs=_s(bytes(34)) + _mp(1))), "header_invalid"),
        (_outer(_inner(rs=_mp(1) + _mp(1))), "signature_invalid"),
    ],
    ids=[
        "other_namespace",
        "unknown_hash",
        "other_origin_field",
        "extensions",
        "plain_sk_signature",
        "trailing_bytes",
        "client_data_nested_too_deep",
        "truncated_after_rs",
        "rs_trailing_bytes",
        "r_empty",
        "r_negative",
        "r_too_large",
        "r_too_long",
        "wrong_signature",
    ],
)
def test_a_wrapped_signature_outside_the_form_is_refused(blob: bytes, code: str) -> None:
    assert _code(lambda: _verify_blob(blob)) == code
