"""U-RUN-config: fail-closed configuration (05-runner.md section 1.3, R-3.6, ADR-027 section 7)."""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from agent_runner import config as config_module
from agent_runner import lifecycle, vm_size
from agent_runner.config import (
    DEFAULT_LOGIN_ARGV,
    HUB_NAMES,
    NAMES,
    OPERATOR_GITHUB_ONE_USER,
    PREFIX,
    REMOVED_CAPACITY_SETTINGS,
    RETIRED_NAMES,
    Config,
    check_platform,
    environment,
    load_config,
)
from agent_runner.encoding import b64u_decode, b64u_encode
from agent_runner.errors import RunnerError

SECRETISH = "s3cr3t-VALUE-must-not-leak"


def load(env: dict[str, str], **kwargs: object) -> Config:
    return load_config(env, platform="darwin", **kwargs)  # type: ignore[arg-type]


def refused(env: dict[str, str], name: str, **kwargs: object) -> None:
    with pytest.raises(RunnerError) as caught:
        load(env, **kwargs)
    assert caught.value.code == "config_invalid"
    assert caught.value.name == name
    for value in env.values():
        if len(value) > 3:
            assert value not in str(caught.value)


@pytest.fixture
def base(runner_home: Path, env_for: Callable[..., dict[str, str]]) -> dict[str, str]:
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    return env


def test_defaults(base: dict[str, str], runner_home: Path, root_key: str) -> None:
    cfg = load(base)
    assert cfg.home == runner_home
    assert cfg.hub_url == "http://127.0.0.1:9"
    assert cfg.platform_root_key == root_key
    # the session-VM pool and the golden have 4 packages (4 cores, 8 GiB); a new workgroup VM has its placement's size
    # a VM keeps 5 GiB of its 20 free (about 4 GiB writable by its sessions) or takes no session (ADR-539)
    # a pool VM's disk: 15 GiB per core (ADR-1085 D3)
    assert (cfg.vm_pool_cpus, cfg.vm_pool_memory_mib, cfg.vm_disk_gib, cfg.vm_disk_free_min_mib) == (4, 8192, 60, 5120)
    assert config_module.VM_DISK_FREE_MIN_MIB_DEFAULT == 5120
    assert cfg.pool_size == 1
    assert (cfg.ignored, cfg.test_pool_empty, cfg.translated) == ((), False, ())
    assert cfg.memory_reserve_mib is None  # the host's base need on every device (plus a share per VM)
    # no fixed number of sessions or VMs: the free resources decide (`vm.room`, ADR-075 addendum 2)
    assert (cfg.vm_load_max_percent, cfg.retired) == (85, ())
    assert (cfg.session_idle_seconds, cfg.vm_idle_seconds) == (1800, 1800)
    assert cfg.textfile_dir is None
    assert cfg.model_catalog is None
    assert cfg.openrouter_key_file is None
    assert cfg.github_client_id is None
    assert cfg.github_api_url == "https://api.github.com"
    assert cfg.github_web_url == "https://github.com"
    assert cfg.model_upstream_anthropic == "https://api.anthropic.com"
    assert cfg.model_upstream_openrouter == "https://openrouter.ai/api"
    assert cfg.anthropic_usage_url == "https://api.anthropic.com/api/oauth/usage"
    assert cfg.login_argv == DEFAULT_LOGIN_ARGV == ("claude", "setup-token")
    assert cfg.login_automation is False
    # not enrolled: the operator's root in the guest VMs is off (ADR-465 addendum, fail closed)
    assert (cfg.guest_operator_root, cfg.guest_operator_root_set) == (False, False)
    assert cfg.golden_template is None
    assert cfg.test_mode is True
    assert cfg.vm_prefix == ""
    assert cfg.pg_dir == runner_home / "pg"
    assert cfg.log_dir == runner_home / "log"
    assert cfg.tmp_dir == runner_home / "tmp"


def test_the_relay_settings_of_a_central_executor(base: dict[str, str]) -> None:
    assert (load(base).relay_url, load(base).relay_listen) == (None, None)
    relay = {**base, PREFIX + "RELAY_URL": "https://relay.example/relay/v1/", PREFIX + "RELAY_LISTEN": "127.0.0.1:7443"}
    cfg = load(relay, device_kind="platform")
    assert (cfg.relay_url, cfg.relay_listen) == ("https://relay.example/relay/v1", ("127.0.0.1", 7443))
    assert load(relay).relay_listen == ("127.0.0.1", 7443)  # before enrollment the kind is not known yet
    env = environment(cfg)
    assert (env[PREFIX + "RELAY_URL"], env[PREFIX + "RELAY_LISTEN"]) == (
        "https://relay.example/relay/v1",
        "127.0.0.1:7443",
    )
    assert PREFIX + "RELAY_URL" not in environment(load(base))
    refused(relay, "RELAY_URL", device_kind="org")
    refused({**base, PREFIX + "RELAY_LISTEN": "127.0.0.1:7443"}, "RELAY_URL")
    for listen in ("7443", "host:", "host:0", "host:70000", "host:x"):
        refused({**relay, PREFIX + "RELAY_LISTEN": listen}, "RELAY_LISTEN")
    refused({**relay, PREFIX + "RELAY_URL": "ftp://x"}, "RELAY_URL")


def test_the_archive_channel_setting_of_a_central_executor(base: dict[str, str]) -> None:
    """`ARCHIVE_URL` (ADR-538 section 4b point 3): the form the hub takes in the outbox item `central_channel` - an
    `https` URL of printable ASCII of at most 2048 characters, also in test mode -, never on an org device."""
    assert load(base).archive_url is None
    assert PREFIX + "ARCHIVE_URL" not in environment(load(base))
    archive = {**base, PREFIX + "ARCHIVE_URL": "https://archive.example/archive/v1/"}
    cfg = load(archive, device_kind="platform")
    assert cfg.archive_url == "https://archive.example/archive/v1"
    assert environment(cfg)[PREFIX + "ARCHIVE_URL"] == "https://archive.example/archive/v1"
    assert load(archive).archive_url == cfg.archive_url  # before enrollment the kind is not known yet
    refused(archive, "ARCHIVE_URL", device_kind="org")
    for url in ("http://127.0.0.1:7444/archive", "ftp://x", "https://archive.example/ä", "https://" + "a" * 2041):
        refused({**base, PREFIX + "ARCHIVE_URL": url}, "ARCHIVE_URL")


def test_default_home_expands_user(base: dict[str, str]) -> None:
    del base["AGENT_RUNNER_HOME"]
    cfg = load(base, expand_user=lambda text: text.replace("~", "/nonexistent-test-root"))
    assert cfg.home == Path("/nonexistent-test-root/.local/share/agent-runner")


def test_every_name_is_listed_once() -> None:
    # VM_CPUS and VM_MEMORY_MIB became VM_POOL_CPUS, WORKVM_MAX_SIZE became WORKVM_MAX_CPUS, VM_DISK_GIB is retired
    # WORKVM_DISK_QUOTA_GIB is retired (#1855): the hub allocates the whole usable disk
    # (the sizes in cores, ADR-1085)
    assert len(NAMES) == len(set(NAMES)) == 74
    assert "LOGIN_CONTAINER_IMAGE" in NAMES  # the login containers of the central executor's host (ADR-538 section 2)
    assert {"RELAY_URL", "RELAY_LISTEN"} <= set(NAMES)  # the central model relay (ADR-538 section 3a)
    assert "ARCHIVE_URL" in NAMES  # the address of a central executor's archive channel (ADR-538 section 4b)
    # the direct path of the second agent program has no device setting (E-76): its upstreams, login command and token
    # endpoint are constants (`PROGRAM_API_UPSTREAM`, `PROGRAM_SUBSCRIPTION_UPSTREAM`, `PROGRAM_LOGIN_ARGV`,
    # `PROGRAM_TOKEN_URL`)
    assert not any("OPENAI" in name for name in NAMES)
    assert {"DFX_KEY_MAX_KEYS", "DFX_KEY_MAX_USD_PER_DAY"} <= set(NAMES)  # the issuer's own bounds (ADR-081 section 7)
    assert not REMOVED_CAPACITY_SETTINGS & set(NAMES)
    assert not set(RETIRED_NAMES) & set(NAMES)
    assert "VM_PREFIX" in NAMES
    assert "GUEST_OPERATOR_ROOT" in NAMES  # ADR-465 addendum
    assert "TEST_MODE" in NAMES
    assert frozenset({"HUB_URL", "PLATFORM_ROOT_KEY"}) == HUB_NAMES


@pytest.mark.parametrize("platform", ["linux", "win32", "freebsd", ""])
def test_non_darwin_is_refused(platform: str, base: dict[str, str]) -> None:
    with pytest.raises(RunnerError) as caught:
        load_config(base, platform=platform)
    assert caught.value.code == "unsupported_os"
    assert caught.value.name is None
    with pytest.raises(RunnerError):
        check_platform(platform)


def test_darwin_is_supported() -> None:
    check_platform("darwin")
    check_platform("darwin", {PREFIX + "LOGIN_SANDBOX": "vm"}, "x86_64")  # macOS keeps every setting and machine


IMAGE = "sha256:" + "ab" * 32


def container_env(base: dict[str, str]) -> dict[str, str]:
    return {**base, PREFIX + "LOGIN_SANDBOX": "container", PREFIX + "LOGIN_CONTAINER_IMAGE": IMAGE}


@pytest.mark.parametrize("machine", ["aarch64", "arm64", "AARCH64"])
def test_linux_aarch64_is_the_central_executors_host_only_with_the_container_sandbox(
    machine: str, base: dict[str, str]
) -> None:
    """ADR-538 sections 1 and 2: the central executor's Linux host is admitted only by the explicit setting
    `LOGIN_SANDBOX=container` on aarch64; it provides no VM (`container_host`)."""
    cfg = load_config(container_env(base), platform="linux", machine=machine)
    assert (cfg.login_sandbox, cfg.login_container_image, cfg.container_host) == ("container", IMAGE, True)
    env = environment(cfg)
    assert (env[PREFIX + "LOGIN_SANDBOX"], env[PREFIX + "LOGIN_CONTAINER_IMAGE"]) == ("container", IMAGE)
    check_platform("linux", container_env(base), machine)


@pytest.mark.parametrize(
    ("sandbox", "machine"),
    [("", "aarch64"), ("vm", "aarch64"), ("process", "aarch64"), ("container", "x86_64"), ("container", "")],
)
def test_linux_without_the_explicit_setting_or_on_another_machine_is_refused(
    sandbox: str, machine: str, base: dict[str, str]
) -> None:
    env = {**container_env(base), PREFIX + "LOGIN_SANDBOX": sandbox}
    with pytest.raises(RunnerError) as caught:
        load_config(env, platform="linux", machine=machine)
    assert (caught.value.code, caught.value.name) == ("unsupported_os", None)


def test_the_container_sandbox_is_refused_on_macos(base: dict[str, str]) -> None:
    """macOS keeps its behaviour: its logins run in login VMs (or a process), never in a container."""
    refused(container_env(base), "LOGIN_SANDBOX")
    assert load(base).container_host is False
    assert load(base).login_container_image is None


def test_the_container_image_is_required_with_the_container_sandbox_and_refused_without(base: dict[str, str]) -> None:
    def refused_linux(env: dict[str, str], name: str) -> None:
        with pytest.raises(RunnerError) as caught:
            load_config(env, platform="linux", machine="aarch64")
        assert (caught.value.code, caught.value.name) == ("config_invalid", name)

    for image in ("", "sha256:" + "ab" * 31, "SHA256:" + "ab" * 32, "login:latest", "repo@sha256:" + "ab" * 32):
        refused_linux({**container_env(base), PREFIX + "LOGIN_CONTAINER_IMAGE": image}, "LOGIN_CONTAINER_IMAGE")
    refused({**base, PREFIX + "LOGIN_CONTAINER_IMAGE": IMAGE}, "LOGIN_CONTAINER_IMAGE")
    refused(
        {**base, PREFIX + "LOGIN_SANDBOX": "process", PREFIX + "LOGIN_CONTAINER_IMAGE": IMAGE}, "LOGIN_CONTAINER_IMAGE"
    )


@pytest.mark.parametrize("name", config_module.CONTAINER_HOST_REFUSED)
def test_the_container_host_refuses_vm_and_operator_secret_settings(
    name: str, base: dict[str, str], tmp_path: Path
) -> None:
    """The central executor's Linux host runs no VM and keeps no operator secret file (central-executor.md 1, 2)."""
    with pytest.raises(RunnerError) as caught:
        load_config({**container_env(base), PREFIX + name: str(tmp_path)}, platform="linux", machine="aarch64")
    assert (caught.value.code, caught.value.name) == ("config_invalid", name)


def test_unknown_prefixed_variable_is_refused(base: dict[str, str]) -> None:
    base["AGENT_RUNNER_HUB_UR"] = SECRETISH
    refused(base, "HUB_UR")


def test_unrelated_variables_are_ignored(base: dict[str, str]) -> None:
    base["AGENT_HOME"] = "/elsewhere"
    base["OTHER"] = SECRETISH
    assert load(base).home != Path("/elsewhere")


@pytest.mark.parametrize("name", ["HUB_URL", "PLATFORM_ROOT_KEY"])
def test_required_names(name: str, base: dict[str, str]) -> None:
    del base[PREFIX + name]
    refused(base, name)
    base[PREFIX + name] = ""
    refused(base, name)
    cfg = load(base, require=frozenset())
    assert getattr(cfg, name.lower()) is None


@pytest.mark.parametrize(
    "value",
    [
        "https://hub.example.org",
        "https://hub.example.org/",
        "https://hub.example.org:8443/base",
        "https://[2001:db8::1]:443",
    ],
)
def test_hub_url_valid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_HUB_URL"] = value
    base["AGENT_RUNNER_TEST_MODE"] = "0"
    assert load(base).hub_url == value.rstrip("/")


@pytest.mark.parametrize("value", ["http://127.0.0.1:8788", "http://localhost:1", "http://[::1]:2", "http://127.9.9.9"])
def test_loopback_http_only_in_test_mode(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_HUB_URL"] = value
    assert load(base).hub_url == value
    base["AGENT_RUNNER_TEST_MODE"] = "0"
    refused(base, "HUB_URL")


@pytest.mark.parametrize(
    "value",
    [
        "http://hub.example.org",
        "ftp://hub.example.org",
        "hub.example.org",
        "https://",
        "https://user:pw@hub.example.org",
        "https://user@hub.example.org",
        "https://hub.example.org/?x=1",
        "https://hub.example.org/#f",
        "https://hub.example.org:99999",
        "https://hub.example.org:0",
        "https://hub.example .org",
        "https://[::1",
        "http://192.0.2.1",
        "http://hub.localhost.example",
    ],
)
def test_hub_url_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_HUB_URL"] = value
    refused(base, "HUB_URL")


@pytest.mark.parametrize(
    "name",
    [
        "GITHUB_API_URL",
        "GITHUB_WEB_URL",
        "MODEL_UPSTREAM_ANTHROPIC",
        "MODEL_UPSTREAM_OPENROUTER",
        "ANTHROPIC_USAGE_URL",
    ],
)
def test_service_urls(name: str, base: dict[str, str]) -> None:
    base[PREFIX + name] = "http://127.0.0.1:20055/double/"
    assert getattr(load(base), name.lower()) == "http://127.0.0.1:20055/double"
    base["AGENT_RUNNER_TEST_MODE"] = "0"
    base["AGENT_RUNNER_HUB_URL"] = "https://hub.example.org"
    refused(base, name)
    base[PREFIX + name] = "https://upstream.example.org/v1"
    assert getattr(load(base), name.lower()) == "https://upstream.example.org/v1"


def test_root_key_valid(base: dict[str, str]) -> None:
    key = b64u_encode(b"\x07" * 32)
    base["AGENT_RUNNER_PLATFORM_ROOT_KEY"] = key
    assert load(base).platform_root_key == key


@pytest.mark.parametrize(
    "value",
    [
        b64u_encode(b"\x07" * 31),
        b64u_encode(b"\x07" * 33),
        b64u_encode(b"\x07" * 32) + "=",
        "not base64!",
        b64u_encode(b"\x07" * 32)[:-1] + "B",
    ],
)
def test_root_key_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_PLATFORM_ROOT_KEY"] = value
    refused(base, "PLATFORM_ROOT_KEY")


INTEGER_CASES = {
    "VM_POOL_CPUS": (1, 16),  # 1 to the largest size of any class (M5); the class judges it in `with_class`
    "WORKVM_MAX_CPUS": (1, 16),
    "MEMORY_RESERVE_MIB": (0, 4_194_304),
    "VM_LOAD_MAX_PERCENT": (10, 100),
    "VM_DISK_FREE_MIN_MIB": (256, 1_048_576),
    "SESSION_IDLE_SECONDS": (60, 604_800),
    "VM_IDLE_SECONDS": (60, 604_800),
}


@pytest.mark.parametrize("name", list(INTEGER_CASES))
def test_integers(name: str, base: dict[str, str]) -> None:
    low, high = INTEGER_CASES[name]
    for value in (low, high):
        base[PREFIX + name] = str(value)
        assert getattr(load(base), name.lower()) == value
    for bad in (str(low - 1) if low > 0 else "-1", str(high + 1), "1.5", "abc", " 5", "0x10", "1234567890"):
        base[PREFIX + name] = bad
        refused(base, name)


def test_pool_size_is_fixed_at_one() -> None:
    """ADR-009 addendum (2026-11-26): the warm pool is 1 on every device, a constant and no setting."""
    assert config_module.POOL_SIZE == 1
    assert "POOL_SIZE" not in NAMES
    assert "POOL_SIZE" not in config_module._INTEGERS
    assert config_module.RETIRED_NAMES == ("POOL_SIZE", "VM_DISK_GIB")


@pytest.mark.parametrize("value", ["20", "40", "abc", ""])
def test_a_retired_vm_disk_is_ignored(value: str, base: dict[str, str]) -> None:
    """ADR-1085 D3: the disk of every VM is 15 GiB per core; a left-over `VM_DISK_GIB` is not read and not written."""
    cfg = load({**base, "AGENT_RUNNER_VM_DISK_GIB": value, "AGENT_RUNNER_VM_POOL_CPUS": "2"})
    assert (cfg.ignored, cfg.vm_disk_gib) == (("VM_DISK_GIB",), 30)
    assert "AGENT_RUNNER_VM_DISK_GIB" not in environment(cfg)


@pytest.mark.parametrize("value", ["0", "1", "2", "4", "64", "65", "-1", "abc", ""])
@pytest.mark.parametrize("kind", [None, "org", "platform"])
def test_retired_pool_size_is_ignored(value: str, kind: str | None, base: dict[str, str]) -> None:
    """A left-over AGENT_RUNNER_POOL_SIZE (any value, every device kind) is no config_invalid and is not read."""
    base["AGENT_RUNNER_POOL_SIZE"] = value
    cfg = load(base, device_kind=kind)
    assert cfg.ignored == ("POOL_SIZE",)
    assert cfg.pool_size == 1
    assert "AGENT_RUNNER_POOL_SIZE" not in environment(cfg)


def test_test_pool_empty_holds_the_pool_empty_in_test_mode_only(base: dict[str, str]) -> None:
    """The E2E clone-path tests (E2E-07, PERF-02) hold the pool empty; outside test mode that is refused."""
    base["AGENT_RUNNER_TEST_POOL_EMPTY"] = "1"
    cfg = load(base)
    assert (cfg.test_pool_empty, cfg.pool_size) == (True, 0)
    env = environment(cfg)
    assert env["AGENT_RUNNER_TEST_POOL_EMPTY"] == "1"
    assert load(env) == cfg
    base["AGENT_RUNNER_TEST_POOL_EMPTY"] = "0"
    assert load(base).pool_size == 1
    base["AGENT_RUNNER_TEST_POOL_EMPTY"] = "yes"
    refused(base, "TEST_POOL_EMPTY")
    base["AGENT_RUNNER_TEST_POOL_EMPTY"] = "1"
    base["AGENT_RUNNER_TEST_MODE"] = "0"
    base["AGENT_RUNNER_HUB_URL"] = "https://hub.example.org"
    refused(base, "TEST_POOL_EMPTY")


@pytest.mark.parametrize("value", ["0", "1"])
def test_test_mode_values(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_TEST_MODE"] = value
    base["AGENT_RUNNER_HUB_URL"] = "https://hub.example.org"
    assert load(base).test_mode is (value == "1")


@pytest.mark.parametrize("value", ["yes", "true", "2", " 1"])
def test_test_mode_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_TEST_MODE"] = value
    refused(base, "TEST_MODE")


def test_home_relative_is_refused(base: dict[str, str]) -> None:
    base["AGENT_RUNNER_HOME"] = "relative/home"
    refused(base, "HOME")


def test_home_existing_private_dir(base: dict[str, str], runner_home: Path) -> None:
    runner_home.mkdir(mode=0o700)
    assert load(base).home == runner_home


def test_home_wide_mode_is_refused(base: dict[str, str], runner_home: Path) -> None:
    runner_home.mkdir()
    os.chmod(runner_home, 0o755)
    refused(base, "HOME")


def test_home_file_or_symlink_is_refused(base: dict[str, str], runner_home: Path, tmp_path: Path) -> None:
    runner_home.write_text("x", encoding="utf-8")
    os.chmod(runner_home, 0o600)
    refused(base, "HOME")
    runner_home.unlink()
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    runner_home.symlink_to(target)
    refused(base, "HOME")


def test_textfile_dir(base: dict[str, str], tmp_path: Path) -> None:
    base["AGENT_RUNNER_TEXTFILE_DIR"] = str(tmp_path / "textfile")
    assert load(base).textfile_dir == tmp_path / "textfile"
    base["AGENT_RUNNER_TEXTFILE_DIR"] = "textfile"
    refused(base, "TEXTFILE_DIR")


@pytest.mark.parametrize("name", ["MODEL_CATALOG", "GOLDEN_TEMPLATE"])
def test_files(name: str, base: dict[str, str], tmp_path: Path) -> None:
    path = tmp_path / f"{name.lower()}.json"
    path.write_text("{}", encoding="utf-8")
    base[PREFIX + name] = str(path)
    assert getattr(load(base), name.lower()) == path
    base[PREFIX + name] = str(tmp_path / "missing.json")
    refused(base, name)
    base[PREFIX + name] = str(tmp_path)
    refused(base, name)
    base[PREFIX + name] = "relative.json"
    refused(base, name)


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "openrouter.key"
    path.write_text(SECRETISH, encoding="utf-8")
    os.chmod(path, 0o600)
    return path


@pytest.mark.parametrize("kind", [None, "platform"])
def test_openrouter_key_file_allowed(kind: str | None, base: dict[str, str], key_file: Path) -> None:
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(key_file)
    assert load(base, device_kind=kind).openrouter_key_file == key_file


def test_openrouter_key_file_refused_on_org_devices(base: dict[str, str], key_file: Path) -> None:
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(key_file)
    refused(base, "OPENROUTER_KEY_FILE", device_kind="org")
    del base["AGENT_RUNNER_OPENROUTER_KEY_FILE"]
    assert load(base, device_kind="org").openrouter_key_file is None


def test_openrouter_key_file_checks(base: dict[str, str], key_file: Path, tmp_path: Path) -> None:
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(key_file)
    os.chmod(key_file, 0o640)
    refused(base, "OPENROUTER_KEY_FILE")
    os.chmod(key_file, 0o400)
    assert load(base).openrouter_key_file == key_file
    link = tmp_path / "link.key"
    link.symlink_to(key_file)
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(link)
    refused(base, "OPENROUTER_KEY_FILE")
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(tmp_path / "missing.key")
    refused(base, "OPENROUTER_KEY_FILE")
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = "relative.key"
    refused(base, "OPENROUTER_KEY_FILE")
    directory = tmp_path / "dir.key"
    directory.mkdir(mode=0o700)
    base["AGENT_RUNNER_OPENROUTER_KEY_FILE"] = str(directory)
    refused(base, "OPENROUTER_KEY_FILE")


USER_A = "01a1ee56-5e00-7359-8ec3-2c90dd7ae358"
USER_B = "01a1ee56-5e00-73da-a86c-5c56722cfde3"


@pytest.mark.parametrize("kind", [None, "platform"])
def test_operator_github_settings_on_platform_devices(kind: str | None, base: dict[str, str], tmp_path: Path) -> None:
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "not-yet-there.token")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = f" {USER_A.upper()} , {USER_A}"
    found = load(base, device_kind=kind)
    # the file is checked at each read, not here: the operator may place it after the start
    assert found.operator_github_token_file == tmp_path / "not-yet-there.token"
    assert found.operator_github_users == frozenset({USER_A})


@pytest.mark.parametrize("kind", [None, "platform"])
def test_the_operators_github_is_for_exactly_one_user(kind: str | None, base: dict[str, str], tmp_path: Path) -> None:
    # a personal connection is never shared: a second user is refused, also on a platform device
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "github.token")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = f"{USER_A},{USER_B}"
    refused(base, OPERATOR_GITHUB_ONE_USER, device_kind=kind)


def test_operator_github_settings_default_off(base: dict[str, str]) -> None:
    found = load(base)
    assert (found.operator_github_token_file, found.operator_github_users) == (None, frozenset())
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = " "
    assert load(base).operator_github_users == frozenset()


def test_operator_github_settings_are_refused(base: dict[str, str], tmp_path: Path) -> None:
    token = str(tmp_path / "github.token")
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = token
    refused(base, "OPERATOR_GITHUB_USERS")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = "alice"
    refused(base, "OPERATOR_GITHUB_USERS")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = f"{USER_A},"
    refused(base, "OPERATOR_GITHUB_USERS")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = USER_A
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE", device_kind="org")
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = "relative.token"
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE")
    del base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"]
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE")
    refused(base, "OPERATOR_GITHUB_USERS", device_kind="org")


ORG = "01a1ee56-5e00-7aaa-8ec3-2c90dd7ae999"


@pytest.mark.parametrize("users", ["", USER_A])
def test_operator_github_org_on_platform_devices(users: str, base: dict[str, str], tmp_path: Path) -> None:
    """KOR-47, ADR-078 section 7: the organization that owns the operator's account; the file then needs no users."""
    plain = dict(base)
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "github.token")
    base["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] = f" {ORG.upper()} "
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = users
    found = load(base, device_kind="platform")
    assert (found.operator_github_org, found.operator_github_users) == (ORG, frozenset({USER_A} if users else ()))
    env = environment(found)
    assert env["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] == ORG
    assert load(env, device_kind="platform") == found
    assert load(plain).operator_github_org is None
    assert "AGENT_RUNNER_OPERATOR_GITHUB_ORG" not in environment(load(plain))


def test_operator_github_org_is_refused(base: dict[str, str], tmp_path: Path) -> None:
    base["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] = ORG
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE")  # the organization needs the file
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "github.token")
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE", device_kind="org")
    del base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"]
    refused(base, "OPERATOR_GITHUB_ORG", device_kind="org")
    base["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] = "not-an-org"
    refused(base, "OPERATOR_GITHUB_ORG")
    base["AGENT_RUNNER_OPERATOR_GITHUB_ORG"] = f"{ORG},{ORG}"
    refused(base, "OPERATOR_GITHUB_ORG")


@pytest.mark.parametrize("value", ["Iv1.0123456789abcdef", "Iv23liAbCdEf", "client_id-1"])
def test_github_client_id(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_GITHUB_CLIENT_ID"] = value
    assert load(base).github_client_id == value


@pytest.mark.parametrize("value", ["has space", "x" * 65, "semi;colon", "ünicode"])
def test_github_client_id_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_GITHUB_CLIENT_ID"] = value
    refused(base, "GITHUB_CLIENT_ID")


def test_the_oauth_app_and_the_app_slug(base: dict[str, str]) -> None:
    """KOR-65: the OAuth App's client ID and the GitHub App's URL name; both optional, both checked."""
    assert (load(base).github_oauth_client_id, load(base).github_app_slug) == (None, None)
    base["AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID"] = "Ov23liAbCdEf"
    base["AGENT_RUNNER_GITHUB_APP_SLUG"] = "agent-dfx-swiss"
    loaded = load(base)
    assert (loaded.github_oauth_client_id, loaded.github_app_slug) == ("Ov23liAbCdEf", "agent-dfx-swiss")
    for slug in ("Upper", "-lead", "with space", "x" * 101):
        refused({**base, "AGENT_RUNNER_GITHUB_APP_SLUG": slug}, "GITHUB_APP_SLUG")
    refused({**base, "AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID": "semi;colon"}, "GITHUB_OAUTH_CLIENT_ID")


def test_login_argv(base: dict[str, str]) -> None:
    base["AGENT_RUNNER_LOGIN_ARGV"] = json.dumps(["/opt/double/login", "--fast"])
    assert load(base).login_argv == ("/opt/double/login", "--fast")


def test_subscription_login_and_renewal_settings(base: dict[str, str]) -> None:
    """KOR-71, ADR-092: the full login and the token endpoint of the renewal, with the pinned program's defaults."""
    cfg = load(base)
    assert cfg.subscription_login_argv == ("claude", "auth", "login", "--claudeai")
    assert cfg.claude_token_url == "https://platform.claude.com/v1/oauth/token"
    assert cfg.claude_oauth_client_id == "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
    base["AGENT_RUNNER_SUBSCRIPTION_LOGIN_ARGV"] = json.dumps(["/opt/double/login", "auth", "login"])
    base["AGENT_RUNNER_CLAUDE_TOKEN_URL"] = "http://127.0.0.1:20055/v1/oauth/token"
    base["AGENT_RUNNER_CLAUDE_OAUTH_CLIENT_ID"] = "double-client"
    cfg = load(base)
    assert cfg.subscription_login_argv == ("/opt/double/login", "auth", "login")
    assert (cfg.claude_token_url, cfg.claude_oauth_client_id) == (
        "http://127.0.0.1:20055/v1/oauth/token",
        "double-client",
    )
    env = environment(cfg)
    assert env["AGENT_RUNNER_SUBSCRIPTION_LOGIN_ARGV"] == '["/opt/double/login", "auth", "login"]'
    assert env["AGENT_RUNNER_CLAUDE_OAUTH_CLIENT_ID"] == "double-client"
    assert load(env) == cfg
    refused({**base, "AGENT_RUNNER_SUBSCRIPTION_LOGIN_ARGV": "[]"}, "SUBSCRIPTION_LOGIN_ARGV")
    refused({**base, "AGENT_RUNNER_SUBSCRIPTION_LOGIN_ARGV": "not json"}, "SUBSCRIPTION_LOGIN_ARGV")
    refused({**base, "AGENT_RUNNER_CLAUDE_OAUTH_CLIENT_ID": "semi;colon"}, "CLAUDE_OAUTH_CLIENT_ID")
    refused({**base, "AGENT_RUNNER_CLAUDE_TOKEN_URL": "ftp://x"}, "CLAUDE_TOKEN_URL")


@pytest.mark.parametrize("value", ["[]", '"claude"', "[1]", '[""]', "not json", '["a\\u0000b"]', '{"a": 1}'])
def test_login_argv_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_LOGIN_ARGV"] = value
    refused(base, "LOGIN_ARGV")


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        (None, "", False),
        ("org", "", False),
        ("platform", "", True),
        ("org", "on", True),
        ("platform", "off", False),
    ],
)
def test_login_automation(kind: str | None, value: str, expected: bool, base: dict[str, str]) -> None:
    if value:
        base["AGENT_RUNNER_LOGIN_AUTOMATION"] = value
    assert load(base, device_kind=kind).login_automation is expected


@pytest.mark.parametrize("value", ["yes", "ON", "1"])
def test_login_automation_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_LOGIN_AUTOMATION"] = value
    refused(base, "LOGIN_AUTOMATION")


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        (None, "", False),
        ("platform", "", False),
        ("platform", "off", False),
        ("platform", "on", True),
        (None, "on", True),
    ],
)
def test_approval_gate(kind: str | None, value: str, expected: bool, base: dict[str, str]) -> None:
    """ADR-871: the gate runs only where the operator switched it on, never by default."""
    if value:
        base["AGENT_RUNNER_APPROVAL_GATE"] = value
    found = load(base, device_kind=kind)
    assert found.approval_gate is expected
    assert (environment(found).get("AGENT_RUNNER_APPROVAL_GATE") == "on") is expected


@pytest.mark.parametrize(("kind", "value"), [("platform", "yes"), ("platform", "1"), ("org", "on")])
def test_approval_gate_invalid(kind: str, value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_APPROVAL_GATE"] = value
    refused(base, "APPROVAL_GATE", device_kind=kind)


@pytest.mark.parametrize(
    ("kind", "value", "expected"),
    [
        # ADR-465 addendum: the operator's root only on platform devices by default; before enrollment it is off
        (None, "", False),
        ("org", "", False),
        ("platform", "", True),
        # an organisation's device admin switches it on explicitly; a platform device may switch it off
        ("org", "on", True),
        ("platform", "off", False),
        (None, "on", True),
    ],
)
def test_guest_operator_root(kind: str | None, value: str, expected: bool, base: dict[str, str]) -> None:
    if value:
        base["AGENT_RUNNER_GUEST_OPERATOR_ROOT"] = value
    cfg = load(base, device_kind=kind)
    assert (cfg.guest_operator_root, cfg.guest_operator_root_set) == (expected, value != "")


@pytest.mark.parametrize("value", ["yes", "ON", "1", "true", "on "])
def test_guest_operator_root_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_GUEST_OPERATOR_ROOT"] = value
    refused(base, "GUEST_OPERATOR_ROOT")


def test_environment_leaves_the_operator_root_default_to_the_device_kind(base: dict[str, str]) -> None:
    """Like `LOGIN_AUTOMATION`: an unset value is not pinned, an explicit one is kept in both directions."""
    env = environment(load(base))
    assert "AGENT_RUNNER_GUEST_OPERATOR_ROOT" not in env
    assert load(env, device_kind="platform").guest_operator_root is True
    assert load(env, device_kind="org").guest_operator_root is False
    for value, expected in (("off", False), ("on", True)):
        base["AGENT_RUNNER_GUEST_OPERATOR_ROOT"] = value
        pinned = environment(load(base))
        assert pinned["AGENT_RUNNER_GUEST_OPERATOR_ROOT"] == value
        assert load(pinned, device_kind="platform").guest_operator_root is expected
        assert load(pinned, device_kind="org").guest_operator_root is expected


def test_login_sandbox(base: dict[str, str]) -> None:
    """KOR-73, ADR-100 section 3: a login VM per login unless `process` is set; the environment keeps only `process`."""
    assert load(base).login_sandbox == "vm"
    assert "AGENT_RUNNER_LOGIN_SANDBOX" not in environment(load(base))
    base["AGENT_RUNNER_LOGIN_SANDBOX"] = "process"
    assert load(base).login_sandbox == "process"
    assert environment(load(base))["AGENT_RUNNER_LOGIN_SANDBOX"] == "process"
    base["AGENT_RUNNER_LOGIN_SANDBOX"] = "auto"
    refused(base, "LOGIN_SANDBOX")


@pytest.mark.parametrize("value", ["", "wp-run01-", "arp", "a" * 32])
def test_vm_prefix(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_VM_PREFIX"] = value
    assert load(base).vm_prefix == value


@pytest.mark.parametrize("value", ["WP-", "1wp-", "-wp", "wp_", "wp.", "a" * 33, "wp run"])
def test_vm_prefix_invalid(value: str, base: dict[str, str]) -> None:
    base["AGENT_RUNNER_VM_PREFIX"] = value
    refused(base, "VM_PREFIX")


def test_environment_round_trip_defaults(base: dict[str, str], runner_home: Path) -> None:
    cfg = load(base)
    env = environment(cfg)
    assert env == {
        "AGENT_RUNNER_HOME": str(runner_home),
        "AGENT_RUNNER_HUB_URL": "http://127.0.0.1:9",
        "AGENT_RUNNER_PLATFORM_ROOT_KEY": cfg.platform_root_key,
        "AGENT_RUNNER_TEST_MODE": "1",
    }
    assert load(env) == cfg


def test_environment_round_trip_everything(base: dict[str, str], tmp_path: Path, key_file: Path) -> None:
    catalog = tmp_path / "catalog.json"
    catalog.write_text("{}", encoding="utf-8")
    base.update(
        {
            "AGENT_RUNNER_VM_POOL_CPUS": "8",
            "AGENT_RUNNER_WORKVM_MAX_CPUS": "12",
            "AGENT_RUNNER_MEMORY_RESERVE_MIB": "1024",
            "AGENT_RUNNER_VM_LOAD_MAX_PERCENT": "70",
            "AGENT_RUNNER_VM_DISK_FREE_MIN_MIB": "8192",
            "AGENT_RUNNER_SESSION_IDLE_SECONDS": "600",
            "AGENT_RUNNER_VM_IDLE_SECONDS": "900",
            "AGENT_RUNNER_TEXTFILE_DIR": str(tmp_path / "tf"),
            "AGENT_RUNNER_MODEL_CATALOG": str(catalog),
            "AGENT_RUNNER_GOLDEN_TEMPLATE": str(catalog),
            "AGENT_RUNNER_OPENROUTER_KEY_FILE": str(key_file),
            "AGENT_RUNNER_GITHUB_CLIENT_ID": "Iv1.abc",
            "AGENT_RUNNER_GITHUB_API_URL": "http://127.0.0.1:20050",
            "AGENT_RUNNER_GITHUB_WEB_URL": "http://127.0.0.1:20051",
            "AGENT_RUNNER_MODEL_UPSTREAM_ANTHROPIC": "http://127.0.0.1:20052",
            "AGENT_RUNNER_MODEL_UPSTREAM_OPENROUTER": "http://127.0.0.1:20053",
            "AGENT_RUNNER_ANTHROPIC_USAGE_URL": "http://127.0.0.1:20054/usage",
            "AGENT_RUNNER_LOGIN_ARGV": '["login-double"]',
            "AGENT_RUNNER_LOGIN_AUTOMATION": "on",
            "AGENT_RUNNER_GUEST_OPERATOR_ROOT": "on",
            "AGENT_RUNNER_VM_PREFIX": "wp-run01-",
            "AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE": str(tmp_path / "github.token"),
            "AGENT_RUNNER_OPERATOR_GITHUB_USERS": USER_A,
        }
    )
    cfg = load(base)
    env = environment(cfg)
    assert SECRETISH not in json.dumps(env)
    assert env["AGENT_RUNNER_LOGIN_ARGV"] == '["login-double"]'
    assert load(env) == cfg


def test_environment_without_test_mode(base: dict[str, str]) -> None:
    base["AGENT_RUNNER_TEST_MODE"] = "0"
    base["AGENT_RUNNER_HUB_URL"] = "https://hub.example.org"
    env = environment(load(base))
    assert "AGENT_RUNNER_TEST_MODE" not in env


def test_b64u_round_trip() -> None:
    for size in range(5):
        data = bytes(range(size))
        assert b64u_decode(b64u_encode(data)) == data
    with pytest.raises(ValueError, match="padding"):
        b64u_decode("A")


def test_module_constants() -> None:
    assert config_module.SUPPORTED_PLATFORM == "darwin"
    assert config_module.DEFAULT_HOME == "~/.local/share/agent-runner"


def test_environment_leaves_the_login_automation_default_to_the_device_kind(base: dict[str, str]) -> None:
    """Installed before enrollment: the plist must not pin `off`, so a platform device gets `on` later."""
    env = environment(load(base))
    assert "AGENT_RUNNER_LOGIN_AUTOMATION" not in env
    assert load(env, device_kind="platform").login_automation is True
    base["AGENT_RUNNER_LOGIN_AUTOMATION"] = "off"
    pinned = environment(load(base))
    assert pinned["AGENT_RUNNER_LOGIN_AUTOMATION"] == "off"
    assert load(pinned, device_kind="platform").login_automation is False


@pytest.mark.parametrize("name", ["VM_POOL_CPUS", "GITHUB_CLIENT_ID", "VM_PREFIX", "PLATFORM_ROOT_KEY"])
def test_trailing_newline_is_refused(name: str, base: dict[str, str]) -> None:
    values = {
        "VM_POOL_CPUS": "4",
        "GITHUB_CLIENT_ID": "Iv1.abc",
        "VM_PREFIX": "wp-",
        "PLATFORM_ROOT_KEY": base[PREFIX + "PLATFORM_ROOT_KEY"],
    }
    base[PREFIX + name] = values[name] + "\n"
    refused(base, name)


def test_home_that_cannot_be_inspected_is_refused(base: dict[str, str], tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    base["AGENT_RUNNER_HOME"] = str(locked / "home")
    os.chmod(locked, 0o000)
    try:
        refused(base, "HOME")
    finally:
        os.chmod(locked, 0o700)


# -- operator subscriptions (KOR-23, ADR-052) ----------------------------------------------------------------------

ORG_A = "0b9c6a52-4a35-4c1e-9d8e-8f3a0e8d5b11"
ORG_B = "7f1d2c3b-0000-4000-8000-00000000000b"


@pytest.fixture
def operator_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "operator"
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory


@pytest.mark.parametrize("kind", [None, "platform"])
def test_operator_subscriptions_take_a_directory_and_organizations(
    kind: str | None, base: dict[str, str], operator_dir: Path
) -> None:
    assert (load(base).operator_subscription_dir, load(base).operator_subscription_orgs) == (None, frozenset())
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = f" {ORG_A.upper()} ,{ORG_B},{ORG_A}"
    cfg = load(base, device_kind=kind)
    assert cfg.operator_subscription_dir == operator_dir
    assert cfg.operator_subscription_orgs == frozenset({ORG_A, ORG_B})
    env = environment(cfg)
    assert env["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] == str(operator_dir)
    assert env["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] == ",".join(sorted({ORG_A, ORG_B}))
    assert load(env, device_kind=kind) == cfg


def test_operator_subscriptions_and_operator_github_together(
    base: dict[str, str], operator_dir: Path, tmp_path: Path
) -> None:
    """KOR-23 and KOR-27 side by side: both pairs load, round-trip through the service environment and are refused
    together on org devices."""
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = ORG_A
    base["AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE"] = str(tmp_path / "github.token")
    base["AGENT_RUNNER_OPERATOR_GITHUB_USERS"] = USER_A
    cfg = load(base, device_kind="platform")
    assert (cfg.operator_subscription_dir, cfg.operator_subscription_orgs) == (operator_dir, frozenset({ORG_A}))
    assert (cfg.operator_github_token_file, cfg.operator_github_users) == (
        tmp_path / "github.token",
        frozenset({USER_A}),
    )
    assert load(environment(cfg), device_kind="platform") == cfg
    refused(base, "OPERATOR_SUBSCRIPTION_DIR", device_kind="org")
    del base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"], base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"]
    refused(base, "OPERATOR_GITHUB_TOKEN_FILE", device_kind="org")


def test_the_operator_list_needs_the_directory(base: dict[str, str], operator_dir: Path) -> None:
    """ADR-079: the directory alone is valid (the organizations come from the platform log); the list needs it."""
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    alone = load(base, device_kind="platform")
    assert (alone.operator_subscription_dir, alone.operator_subscription_orgs) == (operator_dir, frozenset())
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = "  "  # empty is nobody
    assert load(base, device_kind="platform").operator_subscription_orgs == frozenset()
    del base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"]
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = ORG_A
    refused(base, "OPERATOR_SUBSCRIPTION_DIR")
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = ""
    assert load(base).operator_subscription_orgs == frozenset()


def test_operator_subscriptions_are_refused_on_org_devices(base: dict[str, str], operator_dir: Path) -> None:
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = ORG_A
    refused(base, "OPERATOR_SUBSCRIPTION_DIR", device_kind="org")


@pytest.mark.parametrize("value", ["not-a-uuid", f"{ORG_A},", f"{ORG_A},,{ORG_B}", "1234"])
def test_operator_organizations_must_be_ids(value: str, base: dict[str, str], operator_dir: Path) -> None:
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = value
    refused(base, "OPERATOR_SUBSCRIPTION_ORGS")


def test_operator_directory_checks(base: dict[str, str], operator_dir: Path, tmp_path: Path) -> None:
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS"] = ORG_A
    for value in ("relative/dir", str(tmp_path / "missing")):
        base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = value
        refused(base, "OPERATOR_SUBSCRIPTION_DIR")
    link = tmp_path / "link"
    link.symlink_to(operator_dir, target_is_directory=True)
    plain = tmp_path / "plain"
    plain.write_text("x")
    plain.chmod(0o600)
    for path in (link, plain):
        base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(path)
        refused(base, "OPERATOR_SUBSCRIPTION_DIR")
    operator_dir.chmod(0o750)
    base["AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR"] = str(operator_dir)
    refused(base, "OPERATOR_SUBSCRIPTION_DIR")


# -- work VMs (KOR-29, ADR-059, spec 11) ---------------------------------------------------------------------------


def test_workvm_defaults_offer_no_work_vm(base: dict[str, str]) -> None:
    cfg = load(base)
    # ADR-059 addendum 4: no fixed number of work VMs; the free resources decide
    assert (cfg.workvm_slots_self, cfg.workvm_max_cpus) == (False, 8)
    assert cfg.cpu_load_max_percent is None  # the device's one admission: about 1-2 cores stay free
    assert (cfg.workvm_idle_seconds, cfg.workvm_queue_seconds, cfg.workvm_pool_size) == (600, 900, 1)
    assert cfg.workvm_keep_stopped_seconds == 86400  # ADR-059 addendum 4
    assert not hasattr(cfg, "workvm_disk_quota_gib")  # retired (#1855): the hub allocates the whole disk
    assert (cfg.workvm_ssh_port_base, cfg.workvm_template) == (47200, None)
    assert not any(name.startswith("AGENT_RUNNER_WORKVM_") for name in environment(cfg))


def test_workvm_settings_round_trip(base: dict[str, str], tmp_path: Path) -> None:
    template = tmp_path / "workvm.yaml"
    template.write_text("vmType: vz\n", encoding="utf-8")
    base.update(
        {
            "AGENT_RUNNER_TEST_MODE": "1",
            "AGENT_RUNNER_WORKVM_SLOTS_SELF": "1",
            "AGENT_RUNNER_WORKVM_MAX_CPUS": "12",
            "AGENT_RUNNER_WORKVM_IDLE_SECONDS": "900",
            "AGENT_RUNNER_WORKVM_KEEP_STOPPED_SECONDS": "3600",
            "AGENT_RUNNER_CPU_LOAD_MAX_PERCENT": "70",
            "AGENT_RUNNER_WORKVM_POOL_SIZE": "0",
            "AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB": "500",
            "AGENT_RUNNER_WORKVM_TEMPLATE": str(template),
        }
    )
    cfg = load(base)
    assert (cfg.workvm_slots_self, cfg.workvm_max_cpus) == (True, 12)
    assert (cfg.workvm_idle_seconds, cfg.workvm_template, cfg.workvm_pool_size) == (900, template, 0)
    # retired (#1855): an older setting is ignored and named once at the start, never a cap of the work VMs' disk
    assert (cfg.retired, cfg.workvm_keep_stopped_seconds) == (("WORKVM_DISK_QUOTA_GIB",), 3600)
    assert "AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB" not in environment(cfg)
    assert cfg.cpu_load_max_percent == 70
    env = environment(cfg)
    assert env["AGENT_RUNNER_WORKVM_KEEP_STOPPED_SECONDS"] == "3600"
    assert env["AGENT_RUNNER_WORKVM_SLOTS_SELF"] == "1"
    assert env["AGENT_RUNNER_CPU_LOAD_MAX_PERCENT"] == "70"
    assert load(env) == dataclasses.replace(cfg, retired=())  # the retired setting is not written back
    assert "AGENT_RUNNER_MEMORY_RESERVE_MIB" not in env  # empty: the rule of every device


def test_workvm_settings_are_checked(base: dict[str, str]) -> None:
    production = {key: value for key, value in base.items() if key != "AGENT_RUNNER_TEST_MODE"}
    production["AGENT_RUNNER_HUB_URL"] = "https://hub.example"
    refused({**production, "AGENT_RUNNER_WORKVM_SLOTS_SELF": "1"}, "WORKVM_SLOTS_SELF")
    refused({**base, "AGENT_RUNNER_WORKVM_MAX_CPUS": "17"}, "WORKVM_MAX_CPUS")
    refused({**base, "AGENT_RUNNER_WORKVM_MAX_CPUS": "0"}, "WORKVM_MAX_CPUS")
    refused({**base, "AGENT_RUNNER_WORKVM_POOL_SIZE": "17"}, "WORKVM_POOL_SIZE")
    refused({**base, "AGENT_RUNNER_WORKVM_KEEP_STOPPED_SECONDS": "599"}, "WORKVM_KEEP_STOPPED_SECONDS")
    refused({**base, "AGENT_RUNNER_CPU_LOAD_MAX_PERCENT": "9"}, "CPU_LOAD_MAX_PERCENT")


@pytest.mark.parametrize(("name", "cpus"), [("standard", 4), ("large", 8), ("xlarge", 12)])
def test_a_former_workvm_max_size_is_translated(base: dict[str, str], name: str, cpus: int) -> None:
    """D7 of the sizes in cores: an old `WORKVM_MAX_SIZE` is read by its name, reported, and never written back."""
    cfg = load({**base, "AGENT_RUNNER_WORKVM_MAX_SIZE": name})
    assert (cfg.workvm_max_cpus, cfg.translated) == (cpus, ("WORKVM_MAX_SIZE",))
    env = environment(cfg)
    assert "AGENT_RUNNER_WORKVM_MAX_SIZE" not in env
    assert env.get("AGENT_RUNNER_WORKVM_MAX_CPUS") == (None if cpus == 8 else str(cpus))


@pytest.mark.parametrize(
    ("name", "vm_class", "cpus"),
    [("xlarge", "M5", 16), ("xlarge", "M6", 12), ("large", "M5", 8), ("standard", "M5", 4)],
)
def test_a_former_workvm_max_size_follows_the_class_of_the_device(
    base: dict[str, str], name: str, vm_class: str, cpus: int
) -> None:
    """Review 1 of 817a5f5 (ADR-1085 D4, D7): once the device's class is read (`config.with_class`, after
    `vm.device_class.read`), a former `WORKVM_MAX_SIZE` is translated by that class - `xlarge` keeps the 16 cores of an
    M5 device; a set `WORKVM_MAX_CPUS` is never changed."""
    cfg = config_module.with_class(load({**base, "AGENT_RUNNER_WORKVM_MAX_SIZE": name}), vm_class)
    assert (cfg.vm_class, cfg.workvm_max_cpus, cfg.workvm_max_size_name) == (vm_class, cpus, name)
    kept = config_module.with_class(load({**base, "AGENT_RUNNER_WORKVM_MAX_CPUS": "4"}), "M5")
    assert (kept.vm_class, kept.workvm_max_cpus, kept.workvm_max_size_name) == ("M5", 4, None)


def test_a_former_workvm_max_size_that_is_no_name_or_comes_with_the_new_one_is_refused(base: dict[str, str]) -> None:
    refused({**base, "AGENT_RUNNER_WORKVM_MAX_SIZE": "huge"}, "WORKVM_MAX_SIZE:vm_size_invalid")
    both = {**base, "AGENT_RUNNER_WORKVM_MAX_SIZE": "large", "AGENT_RUNNER_WORKVM_MAX_CPUS": "8"}
    refused(both, "WORKVM_MAX_SIZE")


@pytest.mark.parametrize(
    ("cpus", "memory", "pool"),
    [("4", "8192", 4), ("1", "2048", 1), ("12", "24576", 12), ("", "8192", 4), ("4", "", 4), ("8", "16384", 8)],
)
def test_a_former_vm_size_that_is_a_package_is_translated(
    base: dict[str, str], cpus: str, memory: str, pool: int
) -> None:
    """D6 of the sizes in cores: `VM_CPUS` / `VM_MEMORY_MIB` (defaults 4 / 8192) become `VM_POOL_CPUS` when they are
    one row of a class table (`contracts/vm/packages.json`: here M6, 1, 2, 4, 8 and 12 cores with 2 GiB per core); a
    warning at every start until the setting is renamed."""
    old = {name: value for name, value in (("VM_CPUS", cpus), ("VM_MEMORY_MIB", memory)) if value}
    cfg = load({**base, **{PREFIX + name: value for name, value in old.items()}})
    assert (cfg.vm_pool_cpus, cfg.vm_pool_memory_mib) == (pool, 2048 * pool)
    assert cfg.translated == tuple(old)
    env = environment(cfg)
    assert "AGENT_RUNNER_VM_CPUS" not in env
    assert "AGENT_RUNNER_VM_MEMORY_MIB" not in env
    assert env.get("AGENT_RUNNER_VM_POOL_CPUS") == (None if pool == 4 else str(pool))
    assert load(env).vm_pool_cpus == pool


def test_a_former_m5_size_is_translated(base: dict[str, str]) -> None:
    """16 cores with 48 GiB are a row of the table of class M5: translated like a package of M6."""
    cfg = load({**base, "AGENT_RUNNER_VM_CPUS": "16", "AGENT_RUNNER_VM_MEMORY_MIB": "49152"})
    assert (cfg.vm_pool_cpus, cfg.translated, cfg.size_replaced) == (16, ("VM_CPUS", "VM_MEMORY_MIB"), ())


@pytest.mark.parametrize(
    ("cpus", "memory"),
    [
        ("12", "8192"),  # the session VMs of the Mac Studios before the packages: 12 vCPU with 8 GiB
        ("8", ""),  # 8 cores with the default 8192 MiB: not the RAM of 8 cores
        ("4", "16384"),
        ("16", "32768"),  # 16 cores with 32 GiB: no row of any class
        ("0", ""),
        ("", "4096"),  # the default 4 cores with 4 GiB
    ],
)
def test_a_former_vm_size_that_is_no_size_starts_with_the_fallback_and_a_warning(
    base: dict[str, str], cpus: str, memory: str
) -> None:
    """ADR-1085 D6: no runner refuses to start at the update. Former settings that are no row of any class table are
    not translated: the pool has `POOL_CPUS_FALLBACK` (4) cores and the daemon warns at every start
    (`Config.size_replaced`, `runner.config_size_replaced`)."""
    old = {name: value for name, value in (("VM_CPUS", cpus), ("VM_MEMORY_MIB", memory)) if value}
    cfg = load({**base, **{PREFIX + key: value for key, value in old.items()}})
    assert config_module.POOL_CPUS_FALLBACK == 4
    assert (cfg.vm_pool_cpus, cfg.vm_pool_memory_mib) == (4, 8192)
    assert (cfg.translated, cfg.size_replaced) == ((), tuple(old))
    env = environment(cfg)
    assert "AGENT_RUNNER_VM_CPUS" not in env
    assert "AGENT_RUNNER_VM_POOL_CPUS" not in env  # the fallback is the default
    assert load(env).vm_pool_cpus == 4


@pytest.mark.parametrize("cpus", ["3", "5", "6", "7", "9", "10", "11", "13", "14", "15"])
def test_a_pool_size_that_is_no_size_of_any_class_starts_with_the_fallback(base: dict[str, str], cpus: str) -> None:
    """Review 2 of #1085, ADR-1085 D6: a `VM_POOL_CPUS` within 1-16 that no class table holds is no refused start;
    the pool has `POOL_CPUS_FALLBACK` cores and the daemon warns at every start."""
    cfg = load({**base, "AGENT_RUNNER_VM_POOL_CPUS": cpus})
    assert (cfg.vm_pool_cpus, cfg.translated, cfg.size_replaced) == (4, (), ("VM_POOL_CPUS",))
    lines: list[tuple[str, dict[str, str | int]]] = []
    lifecycle._announce(cfg, lambda event, fields: lines.append((event, fields)))
    assert lines == [("config_size_replaced", {"name": "VM_POOL_CPUS", "to": "VM_POOL_CPUS", "cpus": 4})]


@pytest.mark.parametrize(("cpus", "vm_class", "pool"), [("16", "M6", 4), ("12", "M5", 4), ("16", "M5", 16)])
def test_a_pool_size_the_class_of_the_device_lacks_starts_with_the_fallback(
    base: dict[str, str], cpus: str, vm_class: str, pool: int
) -> None:
    """Review 2 of #1085, ADR-1085 D6: once the device's class is read (`config.with_class`), a `VM_POOL_CPUS` that
    class does not offer (16 on M6, 12 on M5) becomes `POOL_CPUS_FALLBACK` with the warning; the RAM of the pool is
    then a row of the class, never an error at the first pool VM."""
    cfg = config_module.with_class(load({**base, "AGENT_RUNNER_VM_POOL_CPUS": cpus}), vm_class)
    assert cfg.vm_pool_cpus == pool
    assert cfg.size_replaced == (() if pool == int(cpus) else ("VM_POOL_CPUS",))
    assert cfg.vm_pool_memory_mib == vm_size.memory_mib(pool, vm_class)


def test_a_former_size_the_class_of_the_device_lacks_names_the_former_setting(base: dict[str, str]) -> None:
    """A former `VM_CPUS` / `VM_MEMORY_MIB` of 16 cores with 48 GiB (a row of M5) on an M6 device: the warning names
    the settings that were set, and they are no longer reported as translated."""
    cfg = load({**base, "AGENT_RUNNER_VM_CPUS": "16", "AGENT_RUNNER_VM_MEMORY_MIB": "49152"})
    found = config_module.with_class(cfg, "M6")
    assert (found.vm_pool_cpus, found.translated, found.size_replaced) == (4, (), ("VM_CPUS", "VM_MEMORY_MIB"))
    kept = config_module.with_class(cfg, "M5")
    assert (kept.vm_pool_cpus, kept.translated, kept.size_replaced) == (16, ("VM_CPUS", "VM_MEMORY_MIB"), ())


def test_the_daemon_warns_of_every_former_setting_at_its_start(base: dict[str, str]) -> None:
    """`lifecycle._announce`: a retired setting, a translated one and a replaced size, one line each."""
    cfg = load(
        {
            **base,
            "AGENT_RUNNER_VM_CPUS": "12",
            "AGENT_RUNNER_VM_MEMORY_MIB": "8192",
            "AGENT_RUNNER_WORKVM_MAX_SIZE": "large",
            "AGENT_RUNNER_VM_DISK_GIB": "20",
        }
    )
    lines: list[tuple[str, dict[str, str | int]]] = []
    lifecycle._announce(cfg, lambda event, fields: lines.append((event, fields)))
    assert lines == [
        ("config_ignored", {"name": "VM_DISK_GIB", "disk_gib_per_core": 15}),
        ("config_translated", {"name": "WORKVM_MAX_SIZE", "to": "WORKVM_MAX_CPUS", "cpus": 8}),
        ("config_size_replaced", {"name": "VM_CPUS", "to": "VM_POOL_CPUS", "cpus": 4}),
        ("config_size_replaced", {"name": "VM_MEMORY_MIB", "to": "VM_POOL_CPUS", "cpus": 4}),
    ]


@pytest.mark.parametrize(("cpus", "memory", "name"), [("x", "", "VM_CPUS"), ("", "x", "VM_MEMORY_MIB")])
def test_a_former_vm_size_that_is_no_number_stays_refused(
    base: dict[str, str], cpus: str, memory: str, name: str
) -> None:
    """A value that is no number was refused before the packages as well (`config_invalid` with the name)."""
    old = {name: value for name, value in (("VM_CPUS", cpus), ("VM_MEMORY_MIB", memory)) if value}
    refused({**base, **{PREFIX + key: value for key, value in old.items()}}, name)


def test_a_former_vm_size_next_to_the_new_setting_is_refused(base: dict[str, str]) -> None:
    refused({**base, "AGENT_RUNNER_VM_POOL_CPUS": "4", "AGENT_RUNNER_VM_CPUS": "4"}, "VM_CPUS")
    refused({**base, "AGENT_RUNNER_VM_POOL_CPUS": "4", "AGENT_RUNNER_VM_MEMORY_MIB": "8192"}, "VM_MEMORY_MIB")
    assert config_module.TRANSLATED_NAMES == ("VM_CPUS", "VM_MEMORY_MIB", "WORKVM_MAX_SIZE")
    assert "VM_CPUS" not in NAMES
    assert "WORKVM_MAX_SIZE" not in NAMES


def test_the_store_connections_are_a_setting_with_an_empty_default(base: dict[str, str]) -> None:
    """HOT-40: empty = one per daemon task plus the sessions' share (`store.pool.store_size`)."""
    assert load(base).store_connections is None
    cfg = load({**base, "AGENT_RUNNER_STORE_CONNECTIONS": "120"})
    assert cfg.store_connections == 120
    assert environment(cfg)["AGENT_RUNNER_STORE_CONNECTIONS"] == "120"
    refused({**base, "AGENT_RUNNER_STORE_CONNECTIONS": "7"}, "STORE_CONNECTIONS")
    refused({**base, "AGENT_RUNNER_STORE_CONNECTIONS": "1001"}, "STORE_CONNECTIONS")


@pytest.mark.parametrize("name", sorted(REMOVED_CAPACITY_SETTINGS))
def test_old_fixed_limits_are_ignored_not_refused(base: dict[str, str], name: str) -> None:
    """ADR-075 addendum 2: a fixed capacity limit of an older runner.env - with any value - is ignored (no
    `config_invalid`), named in `retired` for the one line in the log, and never written back."""
    cfg = load({**base, PREFIX + name: "garbage"})
    assert cfg.retired == (name,)
    assert PREFIX + name not in environment(cfg)
    assert cfg == replace(load(base), retired=(name,))


# -- platform browser (KOR-44, ADR-085) ----------------------------------------------------------------------------


def test_browser_defaults(base: dict[str, str]) -> None:
    cfg = load(base)
    assert (cfg.browser_idle_seconds, cfg.browser_live_max_kbps, cfg.browser_search_url) == (600, 3000, "")
    assert not any(name.startswith("AGENT_RUNNER_BROWSER_") for name in environment(cfg))


def test_browser_settings_round_trip(base: dict[str, str]) -> None:
    base.update(
        {
            "AGENT_RUNNER_BROWSER_IDLE_SECONDS": "60",
            "AGENT_RUNNER_BROWSER_LIVE_MAX_KBPS": "100000",
            "AGENT_RUNNER_BROWSER_SEARCH_URL": "https://search.example/?q={q}&lang=en",
        }
    )
    cfg = load(base)
    assert (cfg.browser_idle_seconds, cfg.browser_live_max_kbps) == (60, 100000)
    assert cfg.browser_search_url == "https://search.example/?q={q}&lang=en"
    env = environment(cfg)
    assert env["AGENT_RUNNER_BROWSER_SEARCH_URL"] == "https://search.example/?q={q}&lang=en"
    assert load(env) == cfg
    assert load({**base, "AGENT_RUNNER_BROWSER_SEARCH_URL": "http://127.0.0.1:8/{q}"}).browser_search_url


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BROWSER_IDLE_SECONDS", "59"),
        ("BROWSER_IDLE_SECONDS", "3601"),
        ("BROWSER_LIVE_MAX_KBPS", "99"),
        ("BROWSER_LIVE_MAX_KBPS", "100001"),
        ("BROWSER_SEARCH_URL", "https://search.example/?q=x"),
        ("BROWSER_SEARCH_URL", "ftp://search.example/{q}"),
        ("BROWSER_SEARCH_URL", "https:///{q}"),
        ("BROWSER_SEARCH_URL", "https://user:pw@search.example/{q}"),
        ("BROWSER_SEARCH_URL", "https://search.example:0/{q}"),
        ("BROWSER_SEARCH_URL", "https://search.example:99999/{q}"),
        ("BROWSER_SEARCH_URL", "https://search.example/ {q}"),
        ("BROWSER_SEARCH_URL", "https://search.example/{q}" + "x" * 2048),
    ],
)
def test_browser_settings_are_checked(base: dict[str, str], name: str, value: str) -> None:
    refused({**base, "AGENT_RUNNER_" + name: value}, name)
