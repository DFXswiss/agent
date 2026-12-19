"""The publisher's calls of the central executor (ADR-538 section 4c points 2 and 5, `agent_runner.ci.publish`): the
commit a channel tag's image names in its label `org.opencontainers.image.revision`, and a push that writes only the
commit tag, against the registry double (`agent_doubles.ci.registry`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.ci.build import REVISION_LABEL
from agent_runner.ci.publish import OCI_MANIFEST, PublishError, check_archive

from .kit import SHA
from .oci import IMAGE, descriptor, encode, facts, image_entries, publisher, registry, write_tar

TAG = "beta"
CONFIG_TYPE = "application/vnd.oci.image.config.v1+json"


def _tagged(double: object, labels: object) -> None:
    """A manifest under `TAG` whose configuration names `labels`."""
    config = encode({"os": "linux", "architecture": "arm64", "config": {"Labels": labels}})
    manifest = encode({"schemaVersion": 2, "mediaType": OCI_MANIFEST, "config": descriptor(CONFIG_TYPE, config)})
    digest = descriptor(CONFIG_TYPE, config)["digest"]
    double.blobs[(IMAGE, digest)] = config  # type: ignore[attr-defined]
    double.tag(IMAGE, TAG, OCI_MANIFEST, manifest)  # type: ignore[attr-defined]


def test_the_commit_a_channel_tag_names() -> None:
    double = registry()
    client = publisher(double)
    assert client.revision(IMAGE, TAG) is None  # no tag
    _tagged(double, {REVISION_LABEL: SHA})
    assert client.revision(IMAGE, TAG) == SHA
    for labels in ({REVISION_LABEL: "main"}, {}, None):
        _tagged(double, labels)
        assert client.revision(IMAGE, TAG) is None
    double.tag(IMAGE, TAG, OCI_MANIFEST, b"not json")
    assert client.revision(IMAGE, TAG) is None
    double.tag(IMAGE, TAG, OCI_MANIFEST, encode({"config": {"digest": "sha256:short"}}))
    assert client.revision(IMAGE, TAG) is None
    double.tag(IMAGE, TAG, OCI_MANIFEST, encode({"config": {"digest": "sha256:" + "e" * 64}}))
    with pytest.raises(PublishError, match="state not_found"):
        client.revision(IMAGE, TAG)  # its configuration is gone
    double.faults["manifest_get"] = [(503, {})]
    with pytest.raises(PublishError, match="state"):
        client.revision(IMAGE, TAG)
    config = encode({"config": "no labels"})
    double.blobs[(IMAGE, descriptor(CONFIG_TYPE, config)["digest"])] = config
    double.tag(IMAGE, TAG, OCI_MANIFEST, encode({"config": descriptor(CONFIG_TYPE, config)}))
    assert client.revision(IMAGE, TAG) is None


def test_the_labels_of_a_tags_image() -> None:
    """`Publisher.labels` (ADR-865 section 7): the text labels of the tag's image; None for a configuration that is no
    JSON."""
    double = registry()
    client = publisher(double)
    _tagged(double, {"swiss.dfx.build.context": "deploy/server", "number": 5})
    assert client.labels(IMAGE, TAG) == {"swiss.dfx.build.context": "deploy/server"}  # a value that is no text drops
    config = b"not json"
    double.blobs[(IMAGE, descriptor(CONFIG_TYPE, config)["digest"])] = config
    double.tag(IMAGE, TAG, OCI_MANIFEST, encode({"config": descriptor(CONFIG_TYPE, config)}))
    assert client.labels(IMAGE, TAG) is None
    assert client.revision(IMAGE, TAG) is None
    for config in (b"null", b"[]"):  # JSON that is no object: no labels
        double.blobs[(IMAGE, descriptor(CONFIG_TYPE, config)["digest"])] = config
        double.tag(IMAGE, TAG, OCI_MANIFEST, encode({"config": descriptor(CONFIG_TYPE, config)}))
        assert client.labels(IMAGE, TAG) == {}
        assert client.revision(IMAGE, TAG) is None


def test_a_push_of_only_the_commit_tag(tmp_path: Path) -> None:
    path = tmp_path / "image.tar"
    entries, _raw = image_entries()
    write_tar(path, entries)
    size, sha = facts(path)
    image = check_archive(path, size=size, sha256=sha)
    double = registry()
    publisher(double).publish(IMAGE, path, image, SHA, TAG, channel=False)
    assert double.tags[(IMAGE, SHA)] == image.digest
    assert (IMAGE, TAG) not in double.tags
