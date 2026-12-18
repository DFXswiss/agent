"""The signature of an external image's digest and the registry calls of the external image rules (ADR-538 section
4c, amendment of #1632; `agent_runner.ci.signing`, `agent_runner.ci.publish.Publisher`): push by digest, the immutable
revision tag, the cosign-compatible signature, and every read back checked against its digest."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_runner.ci import publish, signing

from .oci import IMAGE, facts, image_entries, publisher, registry, write_tar

KEY = ec.generate_private_key(ec.SECP256R1())


def checked(tmp_path: Path) -> tuple[Path, publish.Image]:
    path = tmp_path / "image.tar"
    entries, _raw = image_entries()
    write_tar(path, entries)
    size, sha = facts(path)
    return path, publish.check_archive(path, size=size, sha256=sha)


def test_the_payload_is_cosigns_simple_signing() -> None:
    found = json.loads(signing.payload("registry-1.docker.io", IMAGE, "sha256:" + "a" * 64))
    assert found == {
        "critical": {
            "identity": {"docker-reference": f"index.docker.io/{IMAGE}"},
            "image": {"docker-manifest-digest": "sha256:" + "a" * 64},
            "type": "cosign container image signature",
        },
        "optional": None,
    }
    assert signing.reference("registry.test", IMAGE) == f"registry.test/{IMAGE}"
    assert signing.signature_tag("sha256:" + "a" * 64) == "sha256-" + "a" * 64 + ".sig"
    signed = b"payload"
    KEY.public_key().verify(base64.b64decode(signing.sign(KEY, signed)), signed, ec.ECDSA(hashes.SHA256()))


def test_push_by_digest_sign_verify_and_bind_the_revision_tag(tmp_path: Path) -> None:
    double = registry()
    found = publisher(double)
    path, image = checked(tmp_path)
    assert found.digest_of(IMAGE, image.digest) is None
    found.publish_digest(IMAGE, path, image)
    found.publish_digest(IMAGE, path, image)  # again: every blob is there already
    assert found.digest_of(IMAGE, image.digest) == image.digest
    tag = signing.push(found, "registry.test", IMAGE, image.digest, KEY)
    assert tag == signing.signature_tag(image.digest)
    signing.verify(found, IMAGE, image.digest, KEY.public_key())
    found.bind(IMAGE, image.digest, "0.28.3-a2732768-r1")
    found.bind(IMAGE, image.digest, "0.28.3-a2732768-r1")  # the same digest again: nothing written
    assert found.digest_of(IMAGE, "0.28.3-a2732768-r1") == image.digest
    manifest = found.manifest(IMAGE, image.digest)
    assert manifest is not None
    assert manifest[2] == image.digest
    assert found.manifest(IMAGE, "missing") is None
    assert found.blob(IMAGE, "sha256:" + "0" * 64) is None


def test_a_revision_tag_is_never_written_with_another_digest(tmp_path: Path) -> None:
    double = registry()
    found = publisher(double)
    path, image = checked(tmp_path)
    found.publish_digest(IMAGE, path, image)
    changed = json.dumps({**json.loads(image.manifest), "annotations": {"another": "image"}}).encode()
    other = found.put_manifest(IMAGE, "other", publish.OCI_MANIFEST, changed)
    found.bind(IMAGE, other, "0.28.3-a2732768-r1")
    with pytest.raises(publish.PublishError, match="channel bound"):
        found.bind(IMAGE, image.digest, "0.28.3-a2732768-r1")


def test_a_registry_that_fails_while_the_signature_is_read_back_is_its_failure(tmp_path: Path) -> None:
    double = registry()
    found = publisher(double)
    path, image = checked(tmp_path)
    found.publish_digest(IMAGE, path, image)
    signing.push(found, "registry.test", IMAGE, image.digest, KEY)
    double.faults["blob"] = [(503, {})]
    with pytest.raises(publish.PublishError, match="state server"):
        signing.verify(found, IMAGE, image.digest, KEY.public_key())
    double.tag(IMAGE, signing.signature_tag(image.digest), publish.OCI_MANIFEST, b"not json")
    with pytest.raises(signing.SignatureInvalid):
        signing.verify(found, IMAGE, image.digest, KEY.public_key())


@pytest.mark.parametrize("attack", ["other_key", "other_digest", "no_signature", "broken_manifest", "tampered"])
def test_a_signature_that_does_not_verify_is_refused(tmp_path: Path, attack: str) -> None:
    double = registry()
    found = publisher(double)
    path, image = checked(tmp_path)
    found.publish_digest(IMAGE, path, image)
    if attack == "other_key":
        signing.push(found, "registry.test", IMAGE, image.digest, ec.generate_private_key(ec.SECP256R1()))
    elif attack == "other_digest":  # a signature of another image put under this image's signature tag
        signed = signing.payload("registry.test", IMAGE, "sha256:" + "b" * 64)
        manifest, config = signing.signature_manifest(signed, signing.sign(KEY, signed))
        found.put_blob(IMAGE, signed)
        found.put_blob(IMAGE, config)
        found.put_manifest(IMAGE, signing.signature_tag(image.digest), publish.OCI_MANIFEST, manifest)
    elif attack == "broken_manifest":
        named = found.put_blob(IMAGE, b"{}")
        body = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": publish.OCI_MANIFEST,
                "config": {"mediaType": signing.CONFIG_TYPE, "digest": named, "size": 2},
                "layers": "none",
            }
        ).encode()
        double.tag(IMAGE, signing.signature_tag(image.digest), publish.OCI_MANIFEST, body)
    elif attack == "tampered":  # a layer whose annotation is no signature, and one of another media type
        signed = signing.payload("registry.test", IMAGE, image.digest)
        manifest, config = signing.signature_manifest(signed, "bm90IGEgc2lnbmF0dXJl")
        data = json.loads(manifest)
        data["layers"].append({**data["layers"][0], "mediaType": "application/octet-stream"})
        data["layers"].append(
            {
                "mediaType": signing.SIMPLESIGNING,
                "digest": "sha256:" + "0" * 64,
                "size": 1,
                "annotations": {signing.SIGNATURE_ANNOTATION: "AAAA"},
            }
        )
        data["layers"].append("not a layer")
        found.put_blob(IMAGE, signed)
        found.put_blob(IMAGE, config)
        double.blobs[(IMAGE, "sha256:" + "0" * 64)] = b"x"
        double.tag(IMAGE, signing.signature_tag(image.digest), publish.OCI_MANIFEST, json.dumps(data).encode())
    with pytest.raises(signing.SignatureInvalid):
        signing.verify(found, IMAGE, image.digest, KEY.public_key())


def test_a_layer_with_another_type_or_payload_does_not_sign() -> None:
    public = KEY.public_key()
    assert not signing._signed({"mediaType": signing.SIMPLESIGNING}, "d", public, lambda named: None)
    layer = {
        "mediaType": signing.SIMPLESIGNING,
        "digest": "sha256:x",
        "annotations": {signing.SIGNATURE_ANNOTATION: "s"},
    }
    assert not signing._signed(layer, "d", public, lambda named: None)
    signed = b'["not", "a", "payload"]'
    layer["annotations"] = {signing.SIGNATURE_ANNOTATION: signing.sign(KEY, signed)}
    assert not signing._signed(layer, "d", public, lambda named: signed)


def test_the_key_of_a_record() -> None:
    pem = KEY.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    assert isinstance(signing.load_key(pem), ec.EllipticCurvePrivateKey)
    other = ec.generate_private_key(ec.SECP384R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(signing.SignatureInvalid):
        signing.load_key(other.decode())
    encrypted = KEY.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(b"pw")
    ).decode()
    for text in ("no key", encrypted, "ä"):  # no PEM, a key that needs a password, no ASCII
        with pytest.raises(signing.SignatureInvalid):
            signing.load_key(text)


def test_a_read_back_that_names_another_digest_is_refused(tmp_path: Path) -> None:
    double = registry()
    found = publisher(double)
    path, image = checked(tmp_path)
    found.publish_digest(IMAGE, path, image)
    double.blobs[(IMAGE, "sha256:" + "1" * 64)] = b"not that digest"
    with pytest.raises(publish.PublishError, match="state digest"):
        found.blob(IMAGE, "sha256:" + "1" * 64)
    double.manifests[(IMAGE, "sha256:" + "2" * 64)] = (publish.OCI_MANIFEST, image.manifest)
    with pytest.raises(publish.PublishError, match="state digest"):
        found.manifest(IMAGE, "sha256:" + "2" * 64)
    double.faults["manifest_get"] = [(500, {})]
    with pytest.raises(publish.PublishError, match="state server"):
        found.manifest(IMAGE, image.digest)
    double.faults["blob"] = [(500, {})]
    with pytest.raises(publish.PublishError, match="state server"):
        found.blob(IMAGE, image.blobs[0].digest)
    double.faults["manifest_get"] = [(404, {})]
    with pytest.raises(publish.PublishError, match="channel not_found"):
        found.bind(IMAGE, image.digest, "r1")
    double.faults["manifest_get"] = [(200, {"not": "the manifest"}, {"content-type": publish.OCI_MANIFEST})]
    with pytest.raises(publish.PublishError, match="channel digest"):
        found.bind(IMAGE, image.digest, "r2")
    double.faults["manifest_head"] = [(200, {}, {"docker-content-digest": "sha256:" + "9" * 64})]
    with pytest.raises(publish.PublishError, match="confirm digest"):
        found.publish_digest(IMAGE, path, image)
