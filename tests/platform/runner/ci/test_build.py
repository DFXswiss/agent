"""The fixed command of an image build (`agent_runner.ci.build`, ADR-865 section 3) and the build rules of an older
controller configuration (`agent_runner.ci.repos`): the platform defines the command; the build rules are central
records of the central executor (ADR-538 section 4c, rule E-78), so the controller ignores those of its file."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci import publish
from agent_runner.ci.build import (
    BUILDKIT_IMAGE,
    EMBED_SCRIPT,
    GRYPE,
    IMAGE_PATH,
    SBOM_ANNOTATION,
    SCAN_ANNOTATION,
    SYFT,
    command,
    external_command,
)
from agent_runner.ci.repos import BUILD_KEYS, REGISTRY_KEY, ConfigError, parse

from .kit import SHA, config_data
from .oci import facts, image_entries, write_tar

VERSIONS = Path(__file__).resolve().parents[4] / "images" / "versions.json"
PROVISION = Path(__file__).resolve().parents[4] / "images" / "workvm" / "provision.sh"
CREDENTIAL = "/var/agent-ci/registry/registry-1.docker.io.json"


def test_the_command_is_the_platforms_and_builds_an_oci_archive_of_the_head() -> None:
    text = command(SHA)
    assert text.startswith("set -eu\n")
    assert "docker buildx version" in text  # installs `docker-buildx` only when the work image has no Buildx yet
    assert "apt-get install -y -q --no-install-recommends docker-buildx" in text
    assert f"--driver docker-container --driver-opt image={BUILDKIT_IMAGE} --use" in text
    assert text.splitlines()[-1] == (
        f"docker buildx build --platform linux/arm64 --file Dockerfile --build-arg GIT_COMMIT={SHA}"
        f" --label org.opencontainers.image.revision={SHA} --provenance=false --output type=oci,dest={IMAGE_PATH} ."
    )
    assert "push" not in text  # the VM writes an archive and nothing else
    for bad in ("A" * 40, "a" * 39, "a" * 64, f"{SHA};rm -rf /"):
        with pytest.raises(ValueError, match="sha"):
            command(bad)


def test_the_buildkit_image_is_pinned_by_digest_in_versions_json_and_the_work_image_has_buildx() -> None:
    assert json.loads(VERSIONS.read_text(encoding="utf-8"))["buildkit_image"] == BUILDKIT_IMAGE
    assert "@sha256:" in BUILDKIT_IMAGE
    assert "docker-buildx" in PROVISION.read_text(encoding="utf-8").split()


RULES = [
    {"branch": "develop", "image": "example-org/example-api", "tag": "beta"},
    {"branch": "main", "image": "Not An Image", "tag": "latest"},  # once refused, now not even read
]


@pytest.mark.parametrize(
    ("changes", "registries"),
    [
        ({"builds": RULES, "build_cpus": 8}, None),
        ({"builds": "develop"}, None),
        ({"build_cpus": 13}, None),  # once refused vm_size_invalid
        ({"build_size": "huge"}, None),
        ({"build_max_bytes": True, "build_timeout_seconds": "60"}, None),
        ({}, {"registry-1.docker.io": {"credential_file": CREDENTIAL, "token_host": "auth.docker.io"}}),
        ({}, "not even a mapping"),
    ],
)
def test_an_older_configuration_with_build_rules_is_ignored_and_says_so(
    changes: dict[str, Any], registries: object
) -> None:
    """ADR-538 section 4c point 8: the keys are ignored without being read, so a device keeps running on its file,
    and the configuration says so (the controller logs `ci.build_rules_ignored` at its start)."""
    data = config_data()
    data["repositories"][0].update(changes)
    if registries is not None:
        data[REGISTRY_KEY] = registries
    config = parse(data)
    assert config.builds_ignored is True
    assert config.warnings == ()
    entry = config.repositories[0]
    assert not any(hasattr(entry, key) for key in BUILD_KEYS)
    assert not hasattr(config, REGISTRY_KEY)


def test_a_configuration_without_build_rules_builds_nothing_and_says_nothing() -> None:
    data = config_data()
    data["repositories"][0].update({"builds": [], "build_cpus": None})  # empty values name no rule
    data[REGISTRY_KEY] = {}
    assert parse(data).builds_ignored is False
    assert parse(config_data()).builds_ignored is False


def test_the_directory_of_former_image_archives() -> None:
    """The controller only sweeps what builds of an earlier version left there (`Controller.sweep_spool`)."""
    data = {**config_data(), "images": "/var/agent-ci/images"}
    assert parse(data).image_dir == Path("/var/agent-ci/images")
    assert parse(config_data()).image_dir == Path("/nonexistent/images")  # next to the spool
    for images in ("relative", 5):
        with pytest.raises(ConfigError, match="/images"):
            parse({**config_data(), "images": images})


def test_the_external_command_builds_the_recipe_on_the_source_with_pinned_scanners() -> None:

    text = external_command(SHA)
    assert text.startswith("set -eu\n")
    assert "cd /workspace" in text
    assert 'grep -E "^COMMIT=" recipe/build.conf' in text  # read as text, never sourced
    assert "source recipe/build.conf" not in text
    assert ". recipe/build.conf" not in text
    assert (
        "docker buildx build --platform linux/arm64 --file recipe/Dockerfile"
        ' --label org.opencontainers.image.source="$REPO" --label org.opencontainers.image.version="$TAG"'
        ' --label org.opencontainers.image.revision="$COMMIT" --build-arg CARGO_BUILD_JOBS="$(nproc)"'
        " --provenance=false"
        f" --output type=oci,dest={IMAGE_PATH} source"
    ) in text
    for tool in (SYFT, GRYPE):
        assert tool.url.startswith(f"https://github.com/anchore/{tool.name}/releases/download/v{tool.version}/")
        assert f"echo '{tool.sha256}  /var/agent-tools/{tool.name}.tar.gz' | sha256sum -c --quiet -" in text
    assert "push" not in text
    assert "--fail-on" not in text
    for bad in ("A" * 40, f"{SHA};id"):
        with pytest.raises(ValueError, match="sha"):
            external_command(bad)


def test_the_embed_script_puts_the_sbom_and_the_scan_into_the_archive(tmp_path: Path) -> None:

    image = tmp_path / "image.tar"
    write_tar(image, image_entries()[0])
    (tmp_path / "sbom.json").write_text('{"spdxVersion": "SPDX-2.3", "packages": [{"name": "x"}]}')
    (tmp_path / "scan.json").write_text('{"matches": []}')
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            EMBED_SCRIPT,
            str(image),
            str(tmp_path / "sbom.json"),
            str(tmp_path / "scan.json"),
            SBOM_ANNOTATION,
            SCAN_ANNOTATION,
        ],
        check=True,
    )
    size, sha = facts(image)
    checked = publish.check_archive(image, size=size, sha256=sha)  # still one manifest, every blob by its digest
    assert checked.media_type == publish.OCI_MANIFEST

    with tarfile.open(image) as archive:
        index = json.load(archive.extractfile("index.json"))  # type: ignore[arg-type]
        names = archive.getnames()
    sbom = hashlib.sha256((tmp_path / "sbom.json").read_bytes()).hexdigest()
    assert index["annotations"] == {
        SBOM_ANNOTATION: f"sha256:{sbom}",
        SCAN_ANNOTATION: "sha256:" + hashlib.sha256(b'{"matches": []}').hexdigest(),
    }
    assert f"blobs/sha256/{sbom}" in names
    assert names.count("index.json") == 1
