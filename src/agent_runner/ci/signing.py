"""The signature of an external image's digest (ADR-538 section 4c, amendment of #1632; spec 16 section 18.8).

The central executor signs the digest of every image of an external image rule with the signing key it reads from its
own device's secrets socket under the name the rule's `credentials` give (an ECDSA key on the curve P-256,
`agent_runner.central.credsocket`; never a central secret of the hub) and pushes the signature to the image's
repository in the form `cosign` writes and verifies with the matching public key (`cosign verify --key <public key>
<image>@<digest>`), so a consumer checks it with a public tool:

- **The payload** (`payload`): the simple signing JSON `{"critical": {"identity": {"docker-reference": <repository>},
  "image": {"docker-manifest-digest": <digest>}, "type": "cosign container image signature"}, "optional": null}`,
  compact, keys sorted.
- **The signature** (`sign`): ECDSA P-256 with SHA-256 over the payload's bytes, DER, standard base64.
- **The signature manifest** (`signature_manifest`): an OCI image manifest under the tag `sha256-<hex>.sig`
  (`signature_tag`) whose one layer is the payload (media type `SIMPLESIGNING`) with the annotation
  `dev.cosignproject.cosign/signature`, and whose configuration names that layer.
- **The check** (`verify`): the executor reads the signature tag back, takes the layers of that media type, and holds
  the image signed only when a payload names exactly the digest and its signature verifies under the public key of
  its own key; a forged, stale or missing signature is `signature_invalid`.

The private key stays in the executor's memory for one step (it never enters a log line, a file or the hub); only the
public key is derived from it.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_runner.ci.publish import OCI_MANIFEST, PublishError

SIMPLESIGNING = "application/vnd.dev.cosign.simplesigning.v1+json"
SIGNATURE_ANNOTATION = "dev.cosignproject.cosign/signature"
CONFIG_TYPE = "application/vnd.oci.image.config.v1+json"
TYPE = "cosign container image signature"
SIGNATURE_INVALID = "signature_invalid"
"""The refusal of an image whose signature the executor cannot read back and verify."""
REGISTRY_NAMES = {"registry-1.docker.io": "index.docker.io"}
"""The name `cosign` gives a registry host in `docker-reference` (Docker Hub's), every other host is its own."""
MAX_PAYLOAD = 64 * 1024


class SignatureInvalid(Exception):
    """The signature of an image could not be read back or does not verify (`SIGNATURE_INVALID`)."""


class Store(Protocol):
    """The registry calls the signature needs (`agent_runner.ci.publish.Publisher`)."""

    def put_blob(self, image: str, data: bytes) -> str: ...

    def put_manifest(self, image: str, reference: str, media: str, body: bytes) -> str: ...

    def manifest(self, image: str, reference: str) -> tuple[bytes, str, str] | None: ...

    def blob(self, image: str, digest: str, limit: int = ...) -> bytes | None: ...


def _compact(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def reference(host: str, image: str) -> str:
    """The `docker-reference` of the image `image` at the registry `host`."""
    return f"{REGISTRY_NAMES.get(host, host)}/{image}"


def payload(host: str, image: str, digest: str) -> bytes:
    """The simple signing payload of `digest` (module docstring)."""
    critical = {
        "identity": {"docker-reference": reference(host, image)},
        "image": {"docker-manifest-digest": digest},
        "type": TYPE,
    }
    return _compact({"critical": critical, "optional": None})


def signature_tag(digest: str) -> str:
    """The tag of the signature of `digest` (`sha256-<hex>.sig`)."""
    algorithm, _, hexdigest = digest.partition(":")
    return f"{algorithm}-{hexdigest}.sig"


def sign(key: ec.EllipticCurvePrivateKey, data: bytes) -> str:
    """The standard base64 of the DER ECDSA signature of `data` with SHA-256."""
    return base64.b64encode(key.sign(data, ec.ECDSA(hashes.SHA256()))).decode()


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def signature_manifest(signed: bytes, signature: str) -> tuple[bytes, bytes]:
    """`(manifest, config)` of the signature of the payload `signed` (module docstring)."""
    config = _compact(
        {
            "architecture": "",
            "config": {},
            "created": "0001-01-01T00:00:00Z",
            "history": [{"created": "0001-01-01T00:00:00Z"}],
            "os": "",
            "rootfs": {"diff_ids": [_sha256(signed)], "type": "layers"},
        }
    )
    layer = {
        "annotations": {SIGNATURE_ANNOTATION: signature},
        "digest": _sha256(signed),
        "mediaType": SIMPLESIGNING,
        "size": len(signed),
    }
    manifest = {
        "config": {"digest": _sha256(config), "mediaType": CONFIG_TYPE, "size": len(config)},
        "layers": [layer],
        "mediaType": OCI_MANIFEST,
        "schemaVersion": 2,
    }
    return _compact(manifest), config


def load_key(pem: str) -> ec.EllipticCurvePrivateKey:
    """The unencrypted P-256 key in PEM form the executor read from its device's secrets socket
    (`agent_runner.central.credsocket`); `SignatureInvalid` for anything else."""
    try:
        key = serialization.load_pem_private_key(pem.encode("ascii"), password=None)
    except (ValueError, TypeError, UnicodeError):
        raise SignatureInvalid(SIGNATURE_INVALID) from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise SignatureInvalid(SIGNATURE_INVALID)
    return key


def push(store: Store, host: str, image: str, digest: str, key: ec.EllipticCurvePrivateKey) -> str:
    """Sign `digest` and write its signature manifest under its signature tag (module docstring); the tag."""
    signed = payload(host, image, digest)
    manifest, config = signature_manifest(signed, sign(key, signed))
    store.put_blob(image, signed)
    store.put_blob(image, config)
    tag = signature_tag(digest)
    store.put_manifest(image, tag, OCI_MANIFEST, manifest)
    return tag


def _signed(layer: object, digest: str, public: ec.EllipticCurvePublicKey, read: Callable[[str], bytes | None]) -> bool:
    """One layer of a signature manifest signs `digest` under `public`."""
    if not isinstance(layer, dict) or layer.get("mediaType") != SIMPLESIGNING:
        return False
    signature = (layer.get("annotations") or {}).get(SIGNATURE_ANNOTATION)
    named = layer.get("digest")
    if not isinstance(signature, str) or not isinstance(named, str):
        return False
    data = read(named)
    if data is None:
        return False
    try:
        found = json.loads(data)
        public.verify(base64.b64decode(signature, validate=True), data, ec.ECDSA(hashes.SHA256()))
    except (ValueError, InvalidSignature):
        return False
    critical = found.get("critical") if isinstance(found, dict) else None
    return (
        isinstance(critical, dict)
        and critical.get("type") == TYPE
        and isinstance(critical.get("image"), dict)
        and critical["image"].get("docker-manifest-digest") == digest
    )


def _reader(store: Store, image: str) -> Callable[[str], bytes | None]:
    """The payloads of a signature manifest: a blob whose content is not its digest signs nothing; every other failure
    of the registry stays the registry's (`unreachable` is ordered again)."""

    def read(named: str) -> bytes | None:
        try:
            return store.blob(image, named, MAX_PAYLOAD)
        except PublishError as failed:
            if failed.reason == "digest":
                return None
            raise

    return read


def verify(store: Store, image: str, digest: str, public: ec.EllipticCurvePublicKey) -> None:
    """The signature of `digest` read back from the registry verifies under `public` (module docstring); else
    `SignatureInvalid`."""
    found = store.manifest(image, signature_tag(digest))
    if found is None:
        raise SignatureInvalid(SIGNATURE_INVALID)
    try:
        layers = json.loads(found[0]).get("layers")
    except (ValueError, AttributeError):
        raise SignatureInvalid(SIGNATURE_INVALID) from None
    if not isinstance(layers, list) or not any(
        _signed(layer, digest, public, _reader(store, image)) for layer in layers
    ):
        raise SignatureInvalid(SIGNATURE_INVALID)
