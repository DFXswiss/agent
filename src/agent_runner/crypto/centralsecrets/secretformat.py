"""Copied from src/agent_hub/central/secretformat.py.

Central secrets: the operator's secrets sealed to the central executors (rule E-62, ADR-538 sections 1, 2 and 5,
step P3; 04-crypto.md section 4.15e).

Before step P5 "sealed to the central executor" means sealed to the device key of every certified central executor,
one recipient entry each (ADR-538 section 1). A **central secret** is one version of one secret of the operator for
one recipient:

- fields `{created_at, device, id, kind, name, version}`: `kind` one of `KINDS` (`platform_model_key`: the platform
  key of DFX access; `platform_management_key`: the management key of the DFX key issuer; `operator_subscription`: a
  token of the operator's pool, `name` its label), `id` a UUIDv7 of the secret (the same for every version and
  recipient), `version` from 1, `device` the recipient central executor;
- `sealed` = the single-shot HPKE seal (04-crypto.md section 1) of the body JSON to the recipient's device `kem`
  (from the verified platform log), `info = P‖"central-secret\0"‖canonical(fields)`; the body is `{secret}` (null:
  the secret was removed) with, for `operator_subscription`, `owner` (the operator's account the pool record belongs
  to) and optionally `expires_at`;
- `sig` = Ed25519 of the platform root over `P‖"central-secret-sig\0"‖canonical({...fields, sealed})`: the operator
  authors every central secret; a recipient and the hub take none the root did not sign.

The image builds of the CI controller's loop (ADR-538 section 4c point 1, step P4, question Q3) add two kinds, each
named by the operator (`NAME_RE`), with a body of its own (`BODIES`, checked by `body_refusal` before the operator CLI
seals and when the central executor opens):

- `registry_token`, named by the registry host (`HOST_RE`, for Docker Hub `registry-1.docker.io`): `{secret, username,
  token_host, recipients}` - the token with read and write on the images of the build rules, the account it belongs
  to and the host of the registry's token service;
- `github_app`, named by the App's slug: `{secret, app_id}` - a private key of the dedicated GitHub App of the image
  builds (Contents read and Metadata read only, never the App "agent CI") in PEM form (`pem`) and
  the App's numeric ID (with `recipients`).

The external image rules (ADR-538 section 4c, amendment of pull request #1632) add a third kind of the image builds:

- `image_signing`, named by the operator (`NAME_RE`, the rule's `signing`): `{secret, recipients}` - the private key
  the central executor signs the digest of every image of an external rule with, an ECDSA key on the curve P-256 in
  PKCS#8 PEM form (`signing_key`; the key form `cosign` verifies with the matching public key). Without it the
  executor publishes no image of such a rule (`signing_key_missing`).

**One recipient** (the DFX credential policy, "Two classes of secrets": a renewable value exists exactly once,
encrypted for exactly one recipient): every body of the three kinds of the image builds names `recipients`, which must
be 1 (`RECIPIENTS`, `build_secret_recipients` otherwise). The operator CLI seals such a version only while exactly one
valid central executor exists and writes `recipients` 1 under the root's signature; the hub stores no second recipient
of a version of these kinds (`agent_hub.central.secrets`); the executor takes no body that names another number.

The build rules themselves name no secret: they are root-signed records in clear at the hub
(`agent_hub.central.buildrule`).

The operator CLI seals (`seal`, `agent-hub platform secret`); the hub only verifies (`verify`) and stores; the central
executor opens (`agent_runner.relay.secrets`). The runner devices of the platform receive none (ADR-538 section 5:
never the platform key of ADR-470).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, cast

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

LABEL = b"central-secret\x00"
LABEL_SIG = b"central-secret-sig\x00"
REGISTRY_TOKEN, GITHUB_APP, IMAGE_SIGNING = "registry_token", "github_app", "image_signing"
KINDS = {
    "platform_model_key": "platform",
    "platform_management_key": "management",
    "operator_subscription": None,
    REGISTRY_TOKEN: None,
    GITHUB_APP: None,
    IMAGE_SIGNING: None,
}
"""The kinds and their fixed name (None: the operator names it, `NAME_RE` - the label of the pool entry, the registry
host, the App's slug or the name of the signing key)."""
BODIES = {
    "platform_model_key": frozenset({"secret"}),
    "platform_management_key": frozenset({"secret"}),
    "operator_subscription": frozenset({"secret", "owner", "expires_at"}),
    REGISTRY_TOKEN: frozenset({"secret", "username", "token_host", "recipients"}),
    GITHUB_APP: frozenset({"secret", "app_id", "recipients"}),
    IMAGE_SIGNING: frozenset({"secret", "recipients"}),
}
"""The names a body of each kind may hold (module docstring)."""
BUILD_KINDS = frozenset({REGISTRY_TOKEN, GITHUB_APP, IMAGE_SIGNING})
"""The kinds of the image builds, whose body `body_refusal` checks: renewable values of one recipient each."""
RECIPIENTS = "build_secret_recipients"
"""The code of a version of a build kind that is, or would be, sealed to another number of recipients than one."""
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
FIELD_NAMES = frozenset({"created_at", "device", "id", "kind", "name", "version"})
ITEM_NAMES = FIELD_NAMES | {"sealed", "sig"}
MAX_VERSION = 2**31 - 1
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
"""A host of a registry or of its token service (the form of `agent_runner.ci.repos.HOST`)."""
USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,254}$")
"""The account a registry token belongs to (the form `agent-ci registry set` took)."""
MAX_APP_ID = 2**53 - 1
"""The largest numeric ID of a GitHub App the body takes (an integer JSON carries exactly)."""
PEM_RE = re.compile(r"^-----BEGIN [A-Z ]{1,40}-----\n(?:[A-Za-z0-9+/=]{1,76}\n){1,60}-----END [A-Z ]{1,40}-----$")
"""A private key in PEM form, lines ended by `\\n` (`pem`): what GitHub generates for an App (an RSA key of 4096 bits
takes 51 lines, so the sealed body stays within the 6144 bytes `hub.central_secret` takes)."""
TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
"""A token of a `registry_token` body: printable characters without blank."""
BODY_INVALID = "body_invalid"
"""The code of a body of `body_refusal` that is no body of its kind."""


def _matches(value: object, *patterns: re.Pattern[str]) -> bool:
    return isinstance(value, str) and all(pattern.fullmatch(value) is not None for pattern in patterns)


def pem(text: str) -> str | None:
    """`text` as the private key of a `github_app` body - PEM lines ended by `\\n`, surrounding blank space and `\\r`
    dropped - or None when it is no such key."""
    lines = [line.strip() for line in text.strip().replace("\r\n", "\n").split("\n")]
    found = "\n".join(lines)
    return found if PEM_RE.fullmatch(found) is not None else None


def signing_key(text: object) -> ec.EllipticCurvePrivateKey | None:
    """The private key of an `image_signing` body: an unencrypted ECDSA key on the curve P-256 in PKCS#8 PEM form (the
    lines of `pem`), or None for anything else."""
    if not isinstance(text, str) or pem(text) != text:
        return None
    try:
        key = serialization.load_pem_private_key(text.encode("ascii"), password=None)
    except (ValueError, TypeError):
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        return None
    form = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return key if form.decode("ascii").strip() == text else None  # exactly the PKCS#8 form, nothing else


def _secret_refusal(kind: str, data: Mapping[str, Any]) -> str | None:
    """`registry_token`, `github_app` and `image_signing`: the form of the body, which names `recipients` 1 - the
    version is sealed to exactly one central executor (`RECIPIENTS` otherwise); a removed secret (`secret` null) holds
    nothing else."""
    fits: bool
    secret = data["secret"]
    if "recipients" not in data:
        return BODY_INVALID
    recipients = data["recipients"]
    if isinstance(recipients, bool) or recipients != 1:
        return RECIPIENTS
    if secret is None:
        fits = set(data) == {"secret", "recipients"}
    elif set(data) != BODIES[kind]:
        fits = False
    elif kind == IMAGE_SIGNING:
        fits = signing_key(secret) is not None
    elif kind == GITHUB_APP:
        app_id = data["app_id"]
        number = isinstance(app_id, int) and not isinstance(app_id, bool) and 1 <= app_id <= MAX_APP_ID
        fits = number and isinstance(secret, str) and pem(secret) == secret
    else:
        fits = (
            _matches(secret, TOKEN_RE)
            and _matches(data["username"], USERNAME_RE)
            and _matches(data["token_host"], HOST_RE)
        )
    return None if fits else BODY_INVALID


def body_refusal(kind: str, body: object) -> str | None:
    """`BODY_INVALID` for a body of a `registry_token`, `github_app` or `image_signing` secret that does not fit, and
    `RECIPIENTS` for one that is not sealed to exactly one recipient (module docstring), None for a body that may be
    sealed or taken."""
    if not isinstance(body, Mapping) or kind not in BUILD_KINDS:
        return BODY_INVALID
    data = cast(Mapping[str, Any], body)
    return _secret_refusal(kind, data) if "secret" in data else BODY_INVALID


def check_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a central secret in their form; `header_invalid` otherwise."""
    if set(fields) != FIELD_NAMES:
        fail("header_invalid")
    kind, name, version = fields["kind"], fields["name"], fields["version"]
    if kind not in KINDS or not isinstance(name, str) or not NAME_RE.fullmatch(name):
        fail("header_invalid")
    if KINDS[kind] is not None and name != KINDS[kind]:
        fail("header_invalid")
    if kind == REGISTRY_TOKEN and HOST_RE.fullmatch(name) is None:
        fail("header_invalid")
    if isinstance(version, bool) or not isinstance(version, int) or not 1 <= version <= MAX_VERSION:
        fail("header_invalid")
    for key in ("id", "device"):
        if not isinstance(fields[key], str) or not is_uuid7(fields[key]):
            fail("header_invalid")
    if not isinstance(fields["created_at"], str) or not TIME_RE.fullmatch(fields["created_at"]):
        fail("header_invalid")
    return dict(fields)


def info(fields: Mapping[str, Any]) -> bytes:
    return P + LABEL + canonical(check_fields(fields))


def signature_text(fields: Mapping[str, Any], sealed: str) -> bytes:
    return P + LABEL_SIG + canonical({**check_fields(fields), "sealed": sealed})


def seal(
    root: Ed25519PrivateKey,
    fields: Mapping[str, Any],
    kem: bytes,
    body: Mapping[str, Any],
    ephemeral: X25519PrivateKey | None = None,
) -> dict[str, Any]:
    """One central secret for the recipient whose device `kem` is given (module docstring)."""
    plaintext = json.dumps(dict(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    sealed = b64u_encode(hpke.seal(kem, info(fields), plaintext, ephemeral))
    sig = b64u_encode(ed25519_sign(root, signature_text(fields, sealed)))
    return {**check_fields(fields), "sealed": sealed, "sig": sig}


def verify(root_public: bytes, item: object) -> dict[str, Any]:
    """The checked item: its form and the root's signature (`header_invalid`, `signature_invalid`)."""
    if not isinstance(item, Mapping) or set(item) != ITEM_NAMES:
        fail("header_invalid")
    data = cast(Mapping[str, Any], item)
    fields = check_fields({name: data[name] for name in FIELD_NAMES})
    if not isinstance(data["sealed"], str) or not isinstance(data["sig"], str):
        fail("header_invalid")
    b64u_decode(data["sealed"])
    ed25519_verify_b64u(root_public, data["sig"], signature_text(fields, data["sealed"]))
    return dict(data)
