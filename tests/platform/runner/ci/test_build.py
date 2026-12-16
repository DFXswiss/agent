"""The fixed command of an image build (`agent_runner.ci.build`, ADR-865 section 3) and the build rules of the
controller's configuration (`agent_runner.ci.repos`): the platform defines the command, the operator the rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner import vm_size
from agent_runner.ci.build import BUILDKIT_IMAGE, IMAGE_PATH, command
from agent_runner.ci.repos import (
    BUILD_MAX_BYTES_DEFAULT,
    PRODUCTION_CODE,
    REGISTRY,
    Build,
    ConfigError,
    build_of,
    builds_of,
    parse,
)

from .kit import SHA, SIZES, config_data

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


def _repository(**changes: Any) -> dict[str, Any]:
    data = config_data()
    data["repositories"][0].update(changes)
    data["registries"] = {REGISTRY: {"credential_file": CREDENTIAL, "token_host": "auth.docker.io"}}
    return data


RULES = [
    {"branch": "develop", "image": "example-org/example-api", "tag": "beta"},
    {"branch": "staging", "image": "example-org/example-api", "tag": "stg"},
]


def test_build_rules_of_the_configuration() -> None:
    config = parse(_repository(builds=RULES, build_cpus=12, build_max_bytes=2**30, build_timeout_seconds=600))
    entry = config.repositories[0]
    assert entry.builds == (
        Build("develop", "example-org/example-api", "beta"),
        Build("staging", "example-org/example-api", "stg"),
    )
    assert (entry.build_cpus, entry.build_max_bytes, entry.build_timeout_seconds) == (12, 2**30, 600)
    assert config.warnings == ()
    registry = config.registries[REGISTRY]
    assert (registry.credential_file, registry.token_host) == (Path(CREDENTIAL), "auth.docker.io")
    defaults = parse(_repository(builds=RULES[:1], build_cpus=8)).repositories[0]
    assert (defaults.build_cpus, defaults.build_max_bytes, defaults.build_timeout_seconds) == (
        8,
        BUILD_MAX_BYTES_DEFAULT,
        3600,
    )
    assert parse(config_data()).repositories[0].build_cpus is None  # no build rules: no build VM to size
    data = _repository()
    data["registries"] = {"registry.example.test": {"credential_file": "/x/r.json"}}
    assert parse(data).registries["registry.example.test"].token_host == "registry.example.test"  # its own host
    data["images"] = "/var/agent-ci/images"
    assert parse(data).image_dir == Path("/var/agent-ci/images")
    assert parse(config_data()).image_dir == Path("/nonexistent/images")  # next to the spool
    assert parse(config_data()).registries == {}


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"builds": "develop"}, "/repositories/0/builds"),
        ({"builds": [{"branch": "develop"}]}, "/repositories/0/builds/0"),
        ({"builds": ["develop"]}, "/repositories/0/builds/0"),
        ({"builds": [{**RULES[0], "branch": "dev elop"}]}, "/repositories/0/builds/0/branch"),
        ({"builds": [{**RULES[0], "image": "Example/Api"}]}, "/repositories/0/builds/0/image"),
        ({"builds": [{**RULES[0], "image": "no-namespace"}]}, "/repositories/0/builds/0/image"),
        ({"builds": [{**RULES[0], "image": "a/" + "b" * 254}]}, "/repositories/0/builds/0/image"),
        ({"builds": [{**RULES[0], "image": 5}]}, "/repositories/0/builds/0/image"),
        ({"builds": [{**RULES[0], "tag": "a" * 40}]}, "/repositories/0/builds/0/tag"),
        ({"builds": [{**RULES[0], "tag": "A" * 40}]}, "/repositories/0/builds/0/tag"),
        ({"builds": [{**RULES[0], "tag": ".beta"}]}, "/repositories/0/builds/0/tag"),
        ({"builds": [{**RULES[0], "tag": None}]}, "/repositories/0/builds/0/tag"),
        ({"builds": [RULES[0], {**RULES[1], "branch": "develop"}]}, "/repositories/0/builds/1"),
        ({"builds": [RULES[0], {**RULES[1], "tag": "beta"}]}, "/repositories/0/builds/1"),
        ({"builds": RULES, "build_cpus": 8, "build_max_bytes": 1}, "/repositories/0/build_max_bytes"),
        ({"builds": RULES, "build_cpus": 8, "build_max_bytes": True}, "/repositories/0/build_max_bytes"),
        ({"builds": RULES, "build_cpus": 8, "build_timeout_seconds": 59}, "/repositories/0/build_timeout_seconds"),
        ({"builds": RULES, "build_cpus": 8, "build_timeout_seconds": "60"}, "/repositories/0/build_timeout_seconds"),
    ],
)
def test_build_rules_that_do_not_fit_are_refused(changes: dict[str, Any], pointer: str) -> None:
    with pytest.raises(ConfigError) as refused:
        parse(_repository(**changes))
    assert (refused.value.pointer, refused.value.code) == (pointer, None)


@pytest.mark.parametrize("cpus", SIZES)
def test_every_one_of_the_twelve_sizes_is_a_build_s_cpus(cpus: int) -> None:
    assert parse(_repository(builds=RULES, build_cpus=cpus)).repositories[0].build_cpus == cpus


@pytest.mark.parametrize(
    ("changes", "pointer", "reason"),
    [
        ({"builds": RULES}, "/repositories/0/build_cpus", "cores missing"),  # required with build rules, no default
        ({"builds": RULES, "build_cpus": None}, "/repositories/0/build_cpus", "cores missing"),
        ({"builds": RULES, "build_cpus": 0}, "/repositories/0/build_cpus", "cores not offered: 0"),
        ({"builds": RULES, "build_cpus": 13}, "/repositories/0/build_cpus", "cores not offered: 13"),
        ({"build_cpus": 13}, "/repositories/0/build_cpus", "cores not offered: 13"),  # checked without rules too
        ({"builds": RULES, "build_size": "huge"}, "/repositories/0/build_size", "size names are gone: huge"),
        ({"builds": RULES, "build_size": 8}, "/repositories/0/build_size", "size names are gone: 8"),
        # a device file that names both is refused: which one counts would be a guess
        (
            {"builds": RULES, "build_cpus": 8, "build_size": "large"},
            "/repositories/0/build_size",
            "size names are gone: large",
        ),
    ],
)
def test_a_build_without_its_cores_is_refused_vm_size_invalid(
    changes: dict[str, Any], pointer: str, reason: str
) -> None:
    with pytest.raises(ConfigError) as refused:
        parse(_repository(**changes))
    assert (refused.value.pointer, refused.value.code) == (pointer, "vm_size_invalid")
    assert refused.value.message is not None
    assert refused.value.message == vm_size.message(reason)


@pytest.mark.parametrize(("name", "cpus"), [("standard", 4), ("large", 8), ("xlarge", 12)])
def test_the_former_build_size_of_a_device_file_is_kept_for_the_runner_with_a_warning(name: str, cpus: int) -> None:
    """D4: a device keeps running on its old configuration until the operator writes `build_cpus`. Review 1 of #1085:
    the name goes to the runner, which reads it by its device's class (xlarge 16 on M5); `build_cpus` is the class
    sold's reading, the key of the controller's capacity cache only."""
    config = parse(_repository(builds=RULES, build_size=name))
    assert (config.repositories[0].build_cpus, config.repositories[0].build_size) == (cpus, name)
    assert config.warnings == (
        f"/repositories/0/build_size {name} is read by the device's class of the runner; write build_cpus",
    )
    assert parse(_repository(builds=RULES, build_cpus=8)).repositories[0].build_size is None


def test_a_rule_on_production_is_refused_with_its_code() -> None:
    refused_forms = ("refs/heads/main", "REFS/heads/MASTER", "heads/main", "Heads/develop", "tags/v1")
    symbolic = ("remotes/origin/main", "HEAD", "fetch_head", "ORIG_HEAD", "cherry_pick_head")
    for branch in ("main", "master", "Main", *refused_forms, *symbolic):
        with pytest.raises(ConfigError) as refused:
            build_of({**RULES[0], "branch": branch}, "/x")
        assert (refused.value.pointer, refused.value.code) == ("/x/branch", PRODUCTION_CODE)
        assert str(refused.value) == f"ci configuration invalid at /x/branch ({PRODUCTION_CODE})"
    for branch in ("feature/main", "ahead", "release/heads", "staging"):  # plain branch names that only look alike
        assert build_of({**RULES[0], "branch": branch}, "/x").branch == branch
    assert builds_of([], "/x") == ()


def test_registries_and_images_across_repositories() -> None:
    second = {
        **config_data()["repositories"][0],
        "repo": "example-org/second",
        "builds": [RULES[0]],
        "build_cpus": 4,
    }
    data = _repository(builds=RULES, build_cpus=8)
    data["repositories"].append(second)
    with pytest.raises(ConfigError, match="/repositories/1/builds/0/image"):
        parse(data)  # two repositories never publish the same image
    data = _repository(builds=RULES, build_cpus=8)
    del data["registries"]
    with pytest.raises(ConfigError, match="/registries"):
        parse(data)  # a rule's registry must be configured
    for registries, pointer in (
        ("x", "/registries"),
        ({"Bad_Host": {"credential_file": "/x"}}, "/registries/Bad_Host"),
        ({"localhost": {"credential_file": "/x"}}, "/registries/localhost"),
        ({REGISTRY: "x"}, f"/registries/{REGISTRY}"),
        ({REGISTRY: {"credential_file": "/x", "token": "secret"}}, f"/registries/{REGISTRY}"),
        ({REGISTRY: {"credential_file": "relative.json"}}, f"/registries/{REGISTRY}/credential_file"),
        ({REGISTRY: {"credential_file": "/x\x00y"}}, f"/registries/{REGISTRY}/credential_file"),
        ({REGISTRY: {}}, f"/registries/{REGISTRY}/credential_file"),
        ({REGISTRY: {"credential_file": "/x", "token_host": "https://auth"}}, f"/registries/{REGISTRY}/token_host"),
        ({REGISTRY: {"credential_file": "/x", "token_host": 5}}, f"/registries/{REGISTRY}/token_host"),
    ):
        data = _repository()
        data["registries"] = registries
        with pytest.raises(ConfigError) as refused:
            parse(data)
        assert refused.value.pointer == pointer
    for images in ("relative", 5):
        with pytest.raises(ConfigError, match="/images"):
            parse({**config_data(), "images": images})
