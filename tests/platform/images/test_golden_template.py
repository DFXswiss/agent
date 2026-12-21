"""U-RUN-golden (definition part): the Lima template images/golden.yaml and the pins in images/versions.json
(docs/platform/spec/05-runner.md sections 3.1 and 15, ADR-009)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_runner.vm.pool import OPERATOR_ROOT_PARAM, operator_root_params

IMAGES = Path(__file__).resolve().parents[3] / "images"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
VERSION_KEYS = {
    "buildkit_image",  # the builder of an image build in a CI VM (ADR-865, `agent_runner.ci.build`)
    "claude_code",
    "claude_code_tarball_url",
    "claude_code_tarball_sha256",
    "claude_code_native_tarball_url",
    "claude_code_native_tarball_sha256",
    "codex",
    "codex_tarball_url",
    "codex_tarball_sha256",
    "codex_tarball_member",
    "codex_tarball_member_size",
    "agy",
    "agy_tarball_url",
    "agy_tarball_sha256",
    "agy_tarball_member",
    "agy_tarball_member_size",
    "node",
    "node_tarball_url",
    "node_tarball_sha256",
    # the work image's side-by-side runtime and CI toolchains (images/README.md, "Node.js runtimes", "CI toolchains")
    "node24",
    "node24_tarball_url",
    "node24_tarball_sha256",
    "postgresql",
    "rust",
    "rustup_init_url",
    "rustup_init_sha256",
    "py_spy",
    "py_spy_wheel_url",
    "py_spy_wheel_sha256",
    "whisper_cpp",
    "whisper_cpp_tarball_url",
    "whisper_cpp_tarball_sha256",
    "whisper_model_url",
    "whisper_model_sha256",
    "ubuntu_image_url",
    "ubuntu_image_digest",
}
CONTROL_SOCKET_FORWARD = {
    "guestSocket": "/run/agent-guest/control.sock",
    "hostSocket": "{{.Dir}}/sock/agent-guest.sock",
}
STAGED_TOKEN = "/run/agent-guest-param/control-token"


@pytest.fixture(scope="module")
def golden() -> dict[str, Any]:
    data = yaml.safe_load((IMAGES / "golden.yaml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def versions() -> dict[str, str]:
    data = json.loads((IMAGES / "versions.json").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


TOOL_WHEELS = (
    "anyio",
    "certifi",
    "cffi",
    "cryptography",
    "h11",
    "httpcore",
    "httpx",
    "idna",
    "pycparser",
    "typing_extensions",
)
"""The wheels of the main orchestrator's agent tool (05-runner.md section 17.4), each with URL and sha256."""


def test_versions_have_exactly_the_pinned_fields(versions: dict[str, str]) -> None:
    wheels = {f"tool_wheel_{name}_{part}" for name in TOOL_WHEELS for part in ("url", "sha256")}
    assert set(versions) == VERSION_KEYS | wheels
    assert all(isinstance(value, str) and value for value in versions.values())


def test_claude_code_is_the_specified_baseline(versions: dict[str, str]) -> None:
    assert versions["claude_code"] == "2.1.330"
    version = versions["claude_code"]
    assert versions["claude_code_tarball_url"] == (
        f"https://registry.npmjs.org/@anthropic-ai/claude-code/-/claude-code-{version}.tgz"
    )
    assert versions["claude_code_native_tarball_url"] == (
        f"https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-{version}.tgz"
    )


def test_node_tarball_matches_the_node_version(versions: dict[str, str]) -> None:
    node = versions["node"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", node)
    assert versions["node_tarball_url"] == f"https://nodejs.org/dist/v{node}/node-v{node}-linux-arm64.tar.xz"


def test_whisper_pins_name_the_version_and_a_fixed_model_revision(versions: dict[str, str]) -> None:
    """The transcription engine (ADR-835 section 3): the source tarball of the pinned tag and the model `small` of one
    revision of its repository, never a moving branch."""
    whisper = versions["whisper_cpp"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", whisper)
    assert versions["whisper_cpp_tarball_url"] == (
        f"https://github.com/ggml-org/whisper.cpp/archive/refs/tags/v{whisper}.tar.gz"
    )
    assert re.fullmatch(
        r"https://huggingface\.co/ggerganov/whisper\.cpp/resolve/[0-9a-f]{40}/ggml-small\.bin",
        versions["whisper_model_url"],
    )


def test_codex_is_the_verified_official_arm64_musl_release(versions: dict[str, str]) -> None:
    version = versions["codex"]
    assert version == "0.166.0"
    assert versions["codex_tarball_url"] == (
        f"https://github.com/openai/codex/releases/download/rust-v{version}/codex-aarch64-unknown-linux-musl.tar.gz"
    )
    assert versions["codex_tarball_member"] == "codex-aarch64-unknown-linux-musl"
    assert versions["codex_tarball_member_size"] == "277549176"
    assert versions["codex_tarball_sha256"] == ("94eb707605ec2646b2e05b7edf7c4e7b3ccf02b16237c34ae9beb8cfb7f810a9")


def test_the_third_program_is_the_verified_official_linux_arm64_release(versions: dict[str, str]) -> None:
    """ADR-1027 section 9: the release the program's own installer names in its manifest for linux_arm64 (sha512
    checked there; the sha256 here is of the same archive), with exactly one member, the binary."""
    version = versions["agy"]
    assert version == "1.5.30"
    assert versions["agy_tarball_url"] == (
        f"https://storage.googleapis.com/antigravity-public/antigravity-cli/{version}-6546581994995712/linux-arm/"
        "cli_linux_arm64.tar.gz"
    )
    assert versions["agy_tarball_member"] == "antigravity"
    assert versions["agy_tarball_member_size"] == "324162536"
    assert versions["agy_tarball_sha256"] == "7e03cd5ba796e4ee2c961e3085a1fe6561e7bb554e5f27f4c7535171c33ed192"


@pytest.mark.parametrize("key", sorted(key for key in VERSION_KEYS if key.endswith("_sha256")))
def test_digests_are_set(versions: dict[str, str], key: str) -> None:
    assert SHA256.match(versions[key])


def test_ubuntu_image_is_a_dated_release_with_digest(versions: dict[str, str]) -> None:
    assert re.fullmatch(
        r"https://cloud-images\.ubuntu\.com/releases/noble/release-\d{8}/ubuntu-24\.04-server-cloudimg-arm64\.img",
        versions["ubuntu_image_url"],
    )
    digest = versions["ubuntu_image_digest"]
    assert digest.startswith("sha256:")
    assert SHA256.match(digest.removeprefix("sha256:"))


def test_template_image_is_the_pinned_one(golden: dict[str, Any], versions: dict[str, str]) -> None:
    assert golden["images"] == [
        {"location": versions["ubuntu_image_url"], "arch": "aarch64", "digest": versions["ubuntu_image_digest"]}
    ]


def test_platform_and_lima_version(golden: dict[str, Any]) -> None:
    assert str(golden["minimumLimaVersion"]) == "2.3.0"
    assert golden["vmType"] == "vz"
    assert golden["arch"] == "aarch64"


def test_no_mounts_no_containerd_no_forwarding_of_ssh_agents(golden: dict[str, Any]) -> None:
    assert golden["mounts"] == []
    assert golden["containerd"] == {"system": False, "user": False}
    assert golden["ssh"] == {"forwardAgent": False, "forwardX11": False, "forwardX11Trusted": False}


def test_only_the_control_socket_is_forwarded(golden: dict[str, Any]) -> None:
    rules = golden["portForwards"]
    assert rules[0] == CONTROL_SOCKET_FORWARD
    # Every other rule ignores ports, so Lima's implicit fallback rule never forwards a guest port.
    assert rules[1:] == [
        {"guestIP": "0.0.0.0", "proto": "any", "ignore": True},
        {"guestIP": "127.0.0.1", "proto": "any", "ignore": True},
    ]


def test_resources_have_defaults(golden: dict[str, Any]) -> None:
    assert golden["cpus"] == 4
    assert golden["memory"] == "8GiB"
    # the smallest disk of every class (15 GiB per core, #1858): no clone is smaller than the build's disk
    assert golden["disk"] == "15GiB"


def test_control_token_and_operator_root_are_parameters_without_default(golden: dict[str, Any]) -> None:
    """Both empty by default: a start without the operator-root parameter (a runner that does not know it) boots the
    restricted rule (ADR-465 addendum)."""
    assert golden["param"] == {"AGENT_GUEST_CONTROL_TOKEN": "", "AGENT_GUEST_OPERATOR_ROOT": ""}


def test_provisioning_is_system_mode_with_existing_files(golden: dict[str, Any]) -> None:
    steps = golden["provision"]
    assert [step["mode"] for step in steps] == ["system", "system"]
    assert steps[0] == {"mode": "system", "file": "provision/10-slim.sh"}
    assert (IMAGES / steps[0]["file"]).is_file()


def test_token_step_only_stages_the_parameter_for_the_harden_unit(golden: dict[str, Any]) -> None:
    script = golden["provision"][1]["script"]
    assert "$PARAM_AGENT_GUEST_CONTROL_TOKEN" in script
    assert f">{STAGED_TOKEN}" in script
    assert "umask 077" in script
    assert "install -d -m 0700 -o root -g root /run/agent-guest-param" in script
    harden = (IMAGES / "files/usr/local/lib/agent-guest/harden.sh").read_text(encoding="utf-8")
    assert f"STAGED={STAGED_TOKEN}\n" in harden


def test_operator_root_step_only_stages_the_parameter_for_the_harden_unit(golden: dict[str, Any]) -> None:
    """ADR-465 addendum: the step runs at every boot and hands the value of the last start to harden.sh unchanged (the
    check is harden.sh's); the runner's `pool.operator_root_params` recognises the declaration of this template."""
    script = golden["provision"][1]["script"]
    assert '"$PARAM_AGENT_GUEST_OPERATOR_ROOT" >/run/agent-guest-param/operator-root' in script
    assert 'if [ -n "${PARAM_AGENT_GUEST_OPERATOR_ROOT:-}" ]; then' in script
    harden = (IMAGES / "files/usr/local/lib/agent-guest/harden.sh").read_text(encoding="utf-8")
    assert "STAGED_OPERATOR_ROOT=/run/agent-guest-param/operator-root\n" in harden
    # the staged copies go with their directory at the end of every harden run
    assert harden.count('rm -rf "$(dirname "$STAGED")"') == 1


def test_the_runner_recognises_the_operator_root_declaration_of_the_template(tmp_path: Path) -> None:
    """The template as Lima copies it into an instance: `operator_root_params` finds the declaration."""
    (tmp_path / "lima.yaml").write_text((IMAGES / "golden.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert operator_root_params(str(tmp_path), False) == {OPERATOR_ROOT_PARAM: "off"}


def test_template_does_not_spell_the_versions_twice(versions: dict[str, str]) -> None:
    text = (IMAGES / "golden.yaml").read_text(encoding="utf-8")
    assert versions["claude_code"] not in text
    assert versions["codex"] not in text
    assert versions["agy"] not in text
    assert versions["node"] not in text


def test_lima_accepts_the_template() -> None:
    limactl = shutil.which("limactl")
    if limactl is None:
        pytest.skip("limactl is not installed on this machine; the runner device validates the template")
    version = subprocess.run([limactl, "--version"], check=True, capture_output=True, text=True).stdout.split()[-1]
    if tuple(int(part) for part in version.split(".")[:2]) < (2, 3):
        pytest.skip(f"limactl {version} is older than the required 2.3.0; the runner device validates the template")
    done = subprocess.run(
        [limactl, "template", "validate", str(IMAGES / "golden.yaml")], check=False, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
