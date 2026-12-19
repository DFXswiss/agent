"""The central executor's Linux aarch64 host (`LOGIN_SANDBOX=container`, `Config.container_host`; ADR-538 sections 1
and 2): it provides no VM of any kind whatever the hub or a central certificate says, announces no CI or build work of
a runner device, installs no LaunchDaemon, and its doctor checks the login container instead of Lima. macOS keeps its
behaviour. Synthetic configurations only."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner import service
from agent_runner.config import PREFIX, Config, load_config
from agent_runner.doctor import checks
from agent_runner.errors import RunnerError
from agent_runner.host import Account as HostAccount
from agent_runner.host import Host
from agent_runner.login import profile as login_profile
from agent_runner.sync import ws
from agent_runner.vm import heartbeat, lima
from agent_runner.vm import tasks as vm_tasks
from agent_runner.workvm import service as workvm_service

IMAGE = "sha256:" + "cd" * 32


@pytest.fixture
def base(runner_home: Path, env_for: Callable[..., dict[str, str]]) -> dict[str, str]:
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    return env


@pytest.fixture
def host_config(base: dict[str, str]) -> Config:
    env = {**base, PREFIX + "LOGIN_SANDBOX": "container", PREFIX + "LOGIN_CONTAINER_IMAGE": IMAGE}
    return load_config(env, platform="linux", machine="aarch64")


@pytest.fixture
def mac_config(base: dict[str, str]) -> Config:
    return load_config(base, platform="darwin")


def test_the_hosts_lima_runs_nothing() -> None:
    client = lima.Lima(lima.refused_limactl)
    with pytest.raises(lima.LimaNotInstalled):
        client.version()
    with pytest.raises(lima.LimaNotInstalled):
        client.list()


def test_the_host_reports_no_vm_capacity_and_no_vm_even_without_a_certificate(host_config: Config) -> None:
    context = SimpleNamespace(config=host_config)
    assert vm_tasks.vm_free(context) is True
    assert asyncio.run(heartbeat.capacity(context)) == heartbeat.NO_CAPACITY
    assert asyncio.run(heartbeat.vms(context)) == []


def test_a_mac_is_no_vm_free_host(mac_config: Config) -> None:
    assert vm_tasks.vm_free(SimpleNamespace(config=mac_config)) is False
    assert mac_config.container_host is False


def test_the_vm_passes_wait_and_never_touch_the_vm_manager(host_config: Config) -> None:
    class Context:
        config = host_config
        stopping = asyncio.Event()

    async def go() -> None:
        Context.stopping.set()
        await asyncio.wait_for(vm_tasks.run_pool(Context()), 1.0)
        await asyncio.wait_for(vm_tasks.run_idle(Context()), 1.0)

    asyncio.run(go())
    assert vm_tasks.MANAGER_KEY not in vars(Context())


def test_the_host_has_no_work_vms(host_config: Config) -> None:
    assert workvm_service.workvms_for(SimpleNamespace(config=host_config)) is None


def test_the_host_never_announces_ci_or_a_devices_image_build(
    host_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ws, "_ci_area", lambda home: True)  # a CI area in the home would be announced elsewhere
    context: Any = SimpleNamespace(config=host_config, host=SimpleNamespace(env={}))
    found = ws.features(context)
    assert ws.CI_CHECKS not in found
    assert ws.CENTRAL_BUILD not in found
    assert set(ws.CENTRAL_FEATURES) <= set(found)


def service_host(tmp_path: Path, groups: frozenset[str] = frozenset({"agentrun"}), **changes: Any) -> Host:
    """A host with the service account `agentrun` (uid 1500), lingering and with its rootless engine's socket up."""
    runtime, linger = tmp_path / "run-user", tmp_path / "linger"
    (runtime / "1500").mkdir(parents=True)
    (runtime / "1500" / "docker.sock").write_text("", encoding="utf-8")
    linger.mkdir()
    (linger / "agentrun").write_text("", encoding="utf-8")
    account = HostAccount(uid=1500, gid=1500, home=tmp_path / "home-agentrun")
    fields: dict[str, Any] = {
        "env": {"PYTEST_CURRENT_TEST": "x", PREFIX + "HOME": str(tmp_path / "rh")},
        "account": lambda name: account if name == "agentrun" else None,
        "groups": lambda name, gid: groups,
        "runtime_root": runtime,
        "linger_dir": linger,
        "program": lambda: ["/opt/agent/bin/python", "-m", "agent_runner", "run"],
        "geteuid": lambda: 1500,
        **changes,
    }
    return Host(**fields)


def test_the_host_installs_a_system_unit_under_the_unprivileged_service_account(
    host_config: Config, tmp_path: Path
) -> None:
    host = service_host(tmp_path)
    config = replace(host_config, home=tmp_path / "rh")
    path = service.install(config, host, user="agentrun")
    text = path.read_text(encoding="utf-8")
    assert path.name == "agent-runner.service"
    lines = text.splitlines()
    assert "User=agentrun" in lines
    assert "Group=1500" in lines
    assert 'ExecStart="/opt/agent/bin/python" "-m" "agent_runner" "run"' in lines
    for bound in service.HARDENING:
        assert bound in lines
    assert f'Environment="XDG_RUNTIME_DIR={tmp_path / "run-user" / "1500"}"' in lines
    assert 'Environment="AGENT_RUNNER_LOGIN_SANDBOX=container"' in lines
    assert "After=network-online.target user@1500.service" in lines
    assert "User=root" not in lines
    assert "docker.sock" not in text
    assert "sudo" not in text
    assert service.uninstall(config, host) is True
    assert not path.exists()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"groups": frozenset({"agentrun", "docker"})}, "service_user_privileged"),
        ({"groups": frozenset({"agentrun", "sudo"})}, "service_user_privileged"),
        ({"no_linger": True}, "service_linger_missing"),
        ({"no_engine": True}, "docker_rootless_missing"),
        ({"user": "root"}, "service_user_invalid"),
        ({"user": "nobody-here"}, "service_user_invalid"),
    ],
)
def test_the_unit_is_refused_for_a_privileged_or_unprepared_account(
    host_config: Config, tmp_path: Path, change: dict[str, Any], code: str
) -> None:
    host = service_host(tmp_path, change.get("groups", frozenset({"agentrun"})))
    if change.get("no_linger"):
        (tmp_path / "linger" / "agentrun").unlink()
    if change.get("no_engine"):
        (tmp_path / "run-user" / "1500" / "docker.sock").unlink()
    config = replace(host_config, home=tmp_path / "rh")
    with pytest.raises(RunnerError) as caught:
        service.install(config, host, user=change.get("user", "agentrun"))
    assert caught.value.code == code
    assert not (tmp_path / "rh" / "agent-runner.service").exists()


def test_the_platform_profile_puts_no_sudo_rule_and_no_browser_on_the_host() -> None:
    steps = login_profile.install_steps(Path("/h"), "agentrun", with_package=True, with_browser=False)
    assert steps == [["sudo", "-u", "agentrun", "-H", sys.executable, "-m", "pip", "install", "playwright>=1.65"]]


def test_the_doctor_accepts_the_host_only_with_the_container_sandbox(base: dict[str, str]) -> None:
    env = {**base, PREFIX + "LOGIN_SANDBOX": "container"}
    assert checks.check_os("linux", env, "aarch64") == checks.Check("os", checks.OK, "supported", "linux-container")
    assert checks.check_os("linux", base, "aarch64").result == checks.FAIL
    assert checks.check_os("linux", env, "x86_64").result == checks.FAIL
    assert checks.check_os("darwin").result == checks.OK


def test_the_doctor_checks_the_login_container(host_config: Config) -> None:
    asked: list[str] = []

    def ready(image: str) -> str | None:
        asked.append(image)
        return None

    assert checks.check_login_container(host_config, ready) == checks.Check("login_container", checks.OK, "ready")
    assert asked == [IMAGE]
    refused = checks.check_login_container(host_config, lambda image: "image_version")
    assert (refused.result, refused.detail) == (checks.FAIL, "image_version")
