"""The fixed command of an image build (`agent_runner.ci.build`, ADR-865 section 3) and the build rules of an older
controller configuration (`agent_runner.ci.repos`): the platform defines the command; the build rules are central
records of the central executor (ADR-538 section 4c, rule E-78), so the controller ignores those of its file."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.ci.build import BUILDKIT_IMAGE, CONTEXT_LABEL, DOCKERFILE_LABEL, IMAGE_PATH, command, inputs
from agent_runner.ci.repos import BUILD_KEYS, REGISTRY_KEY, ConfigError, parse

from .kit import SHA, config_data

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


def test_without_a_context_or_dockerfile_the_command_is_exactly_the_one_of_today() -> None:
    """ADR-865 section 7: a rule without the optional fields builds exactly as before - the same text, byte for byte,
    whether the device passes nothing or passes None for both."""
    assert command(SHA, context=None, dockerfile=None) == command(SHA)
    assert command(SHA).splitlines()[-1].endswith(f"--output type=oci,dest={IMAGE_PATH} .")
    assert " --file Dockerfile " in command(SHA)


@pytest.mark.parametrize(
    ("context", "dockerfile", "file", "root"),
    [
        ("deploy/server", None, "deploy/server/Dockerfile", "deploy/server"),
        ("deploy/server", "images/Dockerfile.arm", "deploy/server/images/Dockerfile.arm", "deploy/server"),
        (None, "docker/Dockerfile", "./docker/Dockerfile", "."),
        (".github", None, ".github/Dockerfile", ".github"),  # a segment may start with a dot, but is not `.` or `..`
    ],
)
def test_the_command_builds_the_rules_context_and_dockerfile(
    context: str | None, dockerfile: str | None, file: str, root: str
) -> None:
    last = command(SHA, context=context, dockerfile=dockerfile).splitlines()[-1]
    named = f" --label {CONTEXT_LABEL}={root} --label {DOCKERFILE_LABEL}={dockerfile or 'Dockerfile'}"
    assert last == (
        f"docker buildx build --platform linux/arm64 --file {file} --build-arg GIT_COMMIT={SHA}"
        f" --label org.opencontainers.image.revision={SHA}{named} --provenance=false"
        f" --output type=oci,dest={IMAGE_PATH} -- {root}"  # `--`: the context is never read as an option
    )
    assert inputs(context, dockerfile) == {CONTEXT_LABEL: root, DOCKERFILE_LABEL: dockerfile or "Dockerfile"}
    assert inputs(None, None) == {}


@pytest.mark.parametrize(
    ("context", "dockerfile", "field"),
    [
        ("/srv/server", None, "context"),
        ("..", None, "context"),
        ("deploy/../..", None, "context"),
        ("deploy/./server", None, "context"),
        ("deploy//server", None, "context"),
        ("deploy/server/", None, "context"),
        ("deploy/$(id)", None, "context"),
        ("deploy server", None, "context"),
        ("deploy\\server", None, "context"),
        ("", None, "context"),
        ("-", None, "context"),  # standard input to buildx
        ("--push", None, "context"),  # an option to buildx
        ("deploy/-x", None, "context"),
        (None, "-f", "dockerfile"),
        (None, "../Dockerfile", "dockerfile"),
        (None, "/etc/passwd", "dockerfile"),
        ("deploy", "a/../../b", "dockerfile"),
    ],
)
def test_the_command_refuses_a_path_that_leaves_the_head(
    context: str | None, dockerfile: str | None, field: str
) -> None:
    with pytest.raises(ValueError, match=field):
        command(SHA, context=context, dockerfile=dockerfile)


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
