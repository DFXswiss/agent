"""Copied from src/agent_hub/central/vectors.py.

Vectors of the central secret (`contracts/vectors/central-secret.json`, 04-crypto.md section 4.15e, ADR-538 sections
1, 2 and 5), discovered by the generator of `agent_hub.crypto.vectors` through `SECTIONS`.

One secret of the operator's pool sealed with fixed keys - the platform root's signing key, the central executor's
device `kem` and the ephemeral key of the HPKE seal - by `agent_hub.central.secretformat`, with the body it opens to and
the cases a central executor refuses (`agent_runner.relay.secrets.verify_open`): an item addressed to another device and
a changed version, whose signature no longer verifies.

The section `central-secret-build` (`contracts/vectors/central-secret-build.json`, ADR-538 section 4c point 1) seals one
item of each kind of central secret of the image builds - `registry_token` and `github_app` (a placeholder in place of a
real key, which a vector must not hold) - with the same fixed keys.

The section `build-rule` (`contracts/vectors/build-rule.json`, 04-crypto.md section 4.15i) signs one build rule and its
removal with the same root key (`agent_hub.central.buildrule`), and a rule with the optional fields (ADR-865
amendment of 2026-12-18), and lists the rules the operator's command, the hub and
the central executor refuse with their codes (`buildrule.rule_refusal`, `buildrule.conflict`).
"""

from __future__ import annotations

from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_runner.crypto.centralsecrets.buildrule import (
    BRANCH_PRODUCTION,
    CONFLICT,
    MAX_BYTES_DEFAULT,
    RULE_INVALID,
    SIZE_INVALID,
    TAG_RESERVED,
    TIMEOUT_DEFAULT,
    sign,
)
from agent_runner.crypto.centralsecrets.secretformat import GITHUB_APP, REGISTRY_TOKEN, seal
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.vectors import Section


def build() -> dict[str, Any]:
    """The section `central-secret` (module docstring)."""
    root = Ed25519PrivateKey.from_private_bytes(bytes(range(96, 128)))
    executor = X25519PrivateKey.from_private_bytes(bytes(range(128, 160)))
    ephemeral = X25519PrivateKey.from_private_bytes(bytes(range(160, 192)))
    fields = {
        "created_at": "2026-12-12T12:00:00.000Z",
        "device": "01a269d0-0000-7000-8000-000000000004",
        "id": "01a269d0-0000-7000-8000-0000000000a3",
        "kind": "operator_subscription",
        "name": "pool-a",
        "version": 1,
    }
    body = {"secret": "test-pool-token-not-real", "owner": "01a269d0-0000-7000-8000-000000000006"}
    item = seal(root, fields, executor.public_key().public_bytes_raw(), body, ephemeral)
    return {
        "description": (
            "04-crypto.md section 4.15e: a central secret sealed to a central executor and signed by the root"
        ),
        "root_public": b64u_encode(root.public_key().public_bytes_raw()),
        "executor_private": b64u_encode(executor.private_bytes_raw()),
        "ephemeral_private": b64u_encode(ephemeral.private_bytes_raw()),
        "body": body,
        "item": item,
        "refused": [
            {"case": "another_recipient", "own_device": "01a269d0-0000-7000-8000-000000000009", "reason": "recipient"},
            {"case": "changed_version", "version": 2, "reason": "signature"},
        ],
    }


RULE = {
    "task": "01a27e33-0000-7000-8000-0000000000e1",
    "repo": "example-org/example-api",
    "branch": "develop",
    "app": "example-builds",
    "registry": "registry-1.docker.io",
    "image": "example-org/example-api",
    "tag": "beta",
    "cpus": 4,
    "timeout_seconds": TIMEOUT_DEFAULT,
    "max_bytes": MAX_BYTES_DEFAULT,
}
"""The build rule of the vectors (placeholders only)."""
OPTIONS = {
    "context": "deploy/server",
    "dockerfile": "Dockerfile",
    "version_file": "build.conf",
    "version_key": "IMAGE",
    "paths": ["deploy/server"],
}
"""The optional fields of a build rule (ADR-865 amendment of 2026-12-18) in the vectors."""
KEY_PLACEHOLDER = "-----BEGIN TEST PLACEHOLDER-----\nTk9UQUtFWQ==\n-----END TEST PLACEHOLDER-----"
"""A text of the PEM form that is no key: a vector never holds a private key, and its label names none."""


def build_kinds() -> dict[str, Any]:
    """The section `central-secret-build` (module docstring)."""
    root = Ed25519PrivateKey.from_private_bytes(bytes(range(96, 128)))
    executor = X25519PrivateKey.from_private_bytes(bytes(range(128, 160)))
    ephemeral = X25519PrivateKey.from_private_bytes(bytes(range(160, 192)))
    kinds = (
        (
            REGISTRY_TOKEN,
            "registry-1.docker.io",
            "01a27e33-0000-7000-8000-0000000000c1",
            {"secret": "test-registry-token-not-real", "username": "example-org", "token_host": "auth.docker.io"},
        ),
        (
            GITHUB_APP,
            "example-builds",
            "01a27e33-0000-7000-8000-0000000000c2",
            {"secret": KEY_PLACEHOLDER, "app_id": 1},
        ),
    )
    kem = executor.public_key().public_bytes_raw()
    items = []
    for kind, name, secret_id, body in kinds:
        fields = {
            "created_at": "2026-12-16T10:00:00.000Z",
            "device": "01a269d0-0000-7000-8000-000000000004",
            "id": secret_id,
            "kind": kind,
            "name": name,
            "version": 1,
        }
        items.append({"body": body, "item": seal(root, fields, kem, body, ephemeral)})
    return {
        "description": (
            "04-crypto.md section 4.15e, ADR-538 section 4c point 1: the central secrets of the image builds, sealed "
            "to a central executor and signed by the root"
        ),
        "root_public": b64u_encode(root.public_key().public_bytes_raw()),
        "executor_private": b64u_encode(executor.private_bytes_raw()),
        "items": items,
    }


def build_rules() -> dict[str, Any]:
    """The section `build-rule` (module docstring)."""
    root = Ed25519PrivateKey.from_private_bytes(bytes(range(96, 128)))
    fields = {
        "created_at": "2026-12-16T10:00:00.000Z",
        "id": "01a27e33-0000-7000-8000-0000000000c3",
        "label": "example-api-beta",
        "removed": False,
        "rule": RULE,
        "version": 1,
    }
    removed = {**fields, "created_at": "2026-12-16T11:00:00.000Z", "removed": True, "rule": None, "version": 2}
    placed = {
        **fields,
        "created_at": "2026-12-18T10:00:00.000Z",
        "id": "01a27e33-0000-7000-8000-0000000000c4",
        "label": "example-server-beta",
        "rule": {**RULE, **OPTIONS, "image": "example-org/example-server"},
    }
    other = {**RULE, "branch": "staging", "tag": "stg"}
    return {
        "description": (
            "04-crypto.md section 4.15i, ADR-538 section 4c point 1: a build rule and its removal signed by the root, "
            "and the rules the operator's command, the hub and the central executor refuse"
        ),
        "root_public": b64u_encode(root.public_key().public_bytes_raw()),
        "items": [sign(root, fields), sign(root, removed), sign(root, placed)],
        "refused_rules": [
            {"rule": {**RULE, "context": "/srv/server"}, "code": RULE_INVALID},
            {"rule": {**RULE, "context": "deploy/../.."}, "code": RULE_INVALID},
            {"rule": {**RULE, "dockerfile": "../Dockerfile"}, "code": RULE_INVALID},
            {"rule": {**RULE, "version_file": "build.conf"}, "code": RULE_INVALID},
            {"rule": {**RULE, "paths": []}, "code": RULE_INVALID},
            {"rule": {**RULE, "branch": "main"}, "code": BRANCH_PRODUCTION},
            {"rule": {**RULE, "branch": "refs/heads/develop"}, "code": BRANCH_PRODUCTION},
            {"rule": {**RULE, "branch": "HEAD"}, "code": BRANCH_PRODUCTION},
            {"rule": {**RULE, "tag": "latest"}, "code": TAG_RESERVED},
            {"rule": {**RULE, "tag": "0" * 40}, "code": TAG_RESERVED},
            {"rule": {**RULE, "cpus": 3}, "code": SIZE_INVALID},
            {"rule": {**RULE, "timeout_seconds": 59}, "code": RULE_INVALID},
            {"rule": {**RULE, "image": "Example/Api"}, "code": RULE_INVALID},
        ],
        "conflicts": [
            {"rule": other, "others": [RULE], "code": None},
            {"rule": {**other, "tag": "beta"}, "others": [RULE], "code": CONFLICT},
            {"rule": {**other, "repo": "example-org/other"}, "others": [RULE], "code": CONFLICT},
            {"rule": {**other, "branch": "develop", "image": "example-org/web"}, "others": [RULE], "code": CONFLICT},
        ],
    }


SECTIONS = (
    Section("central-secret", build),
    Section("central-secret-build", build_kinds),
    Section("build-rule", build_rules),
)
