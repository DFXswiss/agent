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

The operator CLI seals (`seal`, `agent-hub platform secret`); the hub only verifies (`verify`) and stores; the central
executor opens (`agent_runner.relay.secrets`). The runner devices of the platform receive none (ADR-538 section 5:
never the platform key of ADR-470).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import fail
from agent_runner.crypto.ids import is_uuid7
from agent_runner.crypto.keys import ed25519_sign, ed25519_verify_b64u

LABEL = b"central-secret\x00"
LABEL_SIG = b"central-secret-sig\x00"
KINDS = {
    "platform_model_key": "platform",
    "platform_management_key": "management",
    "operator_subscription": None,
}
"""The kinds and their fixed name (None: the name is the label of the pool entry, `NAME_RE`)."""
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TIME_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$")
FIELD_NAMES = frozenset({"created_at", "device", "id", "kind", "name", "version"})
ITEM_NAMES = FIELD_NAMES | {"sealed", "sig"}
MAX_VERSION = 2**31 - 1


def check_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a central secret in their form; `header_invalid` otherwise."""
    if set(fields) != FIELD_NAMES:
        fail("header_invalid")
    kind, name, version = fields["kind"], fields["name"], fields["version"]
    if kind not in KINDS or not isinstance(name, str) or not NAME_RE.fullmatch(name):
        fail("header_invalid")
    if KINDS[kind] is not None and name != KINDS[kind]:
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
