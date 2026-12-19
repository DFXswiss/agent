"""The publication of an external image against a real OCI registry (ADR-538 section 4c, amendment of #1632): push by
digest, sign, verify the signature read back, bind the immutable revision tag and read the digest back - with the
central executor's own `publish.Publisher` and `signing`, against a local `registry:2` behind TLS.

A live test (`-m live`, never part of `make platform-ci`): it runs only with `AGENT_TEST_REGISTRY` (its host, on
port 443 as the publisher reaches every registry) and `AGENT_TEST_REGISTRY_CA` (the CA file its certificate verifies
with); with `AGENT_TEST_COSIGN` (the path of a `cosign` binary) the signature is also verified by `cosign verify` with
the public key.
"""

from __future__ import annotations

import os
import ssl
import subprocess
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_runner.ci import publish, signing

from .oci import facts, image_entries, write_tar

pytestmark = pytest.mark.live
REGISTRY = os.environ.get("AGENT_TEST_REGISTRY", "")
CA = os.environ.get("AGENT_TEST_REGISTRY_CA", "")
COSIGN = os.environ.get("AGENT_TEST_COSIGN", "")
IMAGE = "example-org/example-lnurl"


@pytest.mark.skipif(not REGISTRY or not CA, reason="AGENT_TEST_REGISTRY and AGENT_TEST_REGISTRY_CA name no registry")
def test_push_sign_verify_and_read_back_the_digest(tmp_path: Path) -> None:
    host = REGISTRY
    publisher = publish.Publisher(
        host=host,
        token_host="unused.invalid",
        credential=lambda: ("", ""),  # the local registry asks for none
        transport=httpx.HTTPTransport(verify=ssl.create_default_context(cafile=CA)),
    )
    path = tmp_path / "image.tar"
    write_tar(path, image_entries(layers=(os.urandom(64), os.urandom(64)))[0])
    size, sha = facts(path)
    checked = publish.check_archive(path, size=size, sha256=sha)
    key = ec.generate_private_key(ec.SECP256R1())
    tag = "0.28.3-a2732768-r1"
    assert publisher.digest_of(IMAGE, tag) is None
    publisher.publish_digest(IMAGE, path, checked)
    signing.push(publisher, host, IMAGE, checked.digest, key)
    signing.verify(publisher, IMAGE, checked.digest, key.public_key())
    with pytest.raises(signing.SignatureInvalid):
        signing.verify(publisher, IMAGE, checked.digest, ec.generate_private_key(ec.SECP256R1()).public_key())
    assert publisher.digest_of(IMAGE, checked.digest) == checked.digest
    publisher.bind(IMAGE, checked.digest, tag)
    assert publisher.digest_of(IMAGE, tag) == checked.digest
    other_path, other_size, other_sha = _other(tmp_path)
    other = publish.check_archive(other_path, size=other_size, sha256=other_sha)
    publisher.publish_digest(IMAGE, tmp_path / "other.tar", other)
    with pytest.raises(publish.PublishError, match="channel bound"):  # the revision tag never moves
        publisher.bind(IMAGE, other.digest, tag)
    assert publisher.digest_of(IMAGE, tag) == checked.digest
    if COSIGN:
        public = tmp_path / "cosign.pub"
        public.write_bytes(
            key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
        done = subprocess.run(
            [COSIGN, "verify", "--key", str(public), "--insecure-ignore-tlog=true", f"{host}/{IMAGE}@{checked.digest}"],
            capture_output=True,
            env={**os.environ, "SSL_CERT_FILE": CA},
            check=False,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr.decode()


def _other(tmp_path: Path) -> tuple[Path, int, str]:
    path = tmp_path / "other.tar"
    write_tar(path, image_entries(layers=(os.urandom(64),))[0])
    size, sha = facts(path)
    return path, size, sha
