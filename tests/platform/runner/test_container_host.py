"""The central executor's Linux aarch64 host (`LOGIN_SANDBOX=container`, `Config.container_host`; ADR-538 sections 1
and 2): it provides no VM of any kind whatever the hub or a central certificate says, announces no CI or build work of
a runner device, installs no LaunchDaemon, and its doctor checks the login container instead of Lima. macOS keeps its
behaviour. Synthetic configurations only."""

from __future__ import annotations

import asyncio
import grp
import os
import platform
import pwd
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner import service
from agent_runner.cli import run_cli
from agent_runner.config import PREFIX, Config, load_config
from agent_runner.doctor import checks
from agent_runner.doctor import cli as doctor_cli
from agent_runner.errors import RunnerError
from agent_runner.host import Account as HostAccount
from agent_runner.host import Host, account_groups
from agent_runner.login import container as login_container
from agent_runner.login import profile as login_profile
from agent_runner.login import requests as login_requests
from agent_runner.login.sandbox import SandboxError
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
        await asyncio.wait_for(vm_tasks.run_upkeep(Context()), 1.0)
        await asyncio.wait_for(vm_tasks.run_idle(Context()), 1.0)

    asyncio.run(go())
    assert vm_tasks.MANAGER_KEY not in vars(Context())


def test_the_host_has_no_work_vms(host_config: Config) -> None:
    assert workvm_service.workvms_for(SimpleNamespace(config=host_config)) is None


def test_the_host_never_announces_the_ci_vms_a_runner_device_hosts(host_config: Config, mac_config: Config) -> None:
    context: Any = SimpleNamespace(config=host_config, host=SimpleNamespace(env={}))
    found = ws.features(context)
    assert not set(ws.DEVICE_WORK) & set(found)
    runner_device: Any = SimpleNamespace(config=mac_config, host=SimpleNamespace(env={}))
    assert set(ws.DEVICE_WORK) <= set(ws.features(runner_device))
    assert set(ws.CENTRAL_FEATURES) <= set(found)


def test_the_host_names_itself_the_central_executor_and_a_runner_device_never_does(
    host_config: Config, mac_config: Config
) -> None:
    """The hub leaves a device that announced `host.central_executor` out of the platform's device list
    (`agent_hub.platform.fleet`, `agent_hub.device.features.CENTRAL_HOST`, the same token): the container host
    announces it, a runner device never."""
    assert ws.CENTRAL_HOST == "host.central_executor"
    context: Any = SimpleNamespace(config=host_config, host=SimpleNamespace(env={}))
    assert ws.CENTRAL_HOST in ws.features(context)
    runner_device: Any = SimpleNamespace(config=mac_config, host=SimpleNamespace(env={}))
    assert ws.CENTRAL_HOST not in ws.features(runner_device)
    assert ws.CENTRAL_HOST not in ws.features(None)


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


def test_the_unit_is_enabled_started_and_removed_through_systemctl_as_root(host_config: Config, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    owned: list[Path] = []

    def systemctl(argv: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    host = service_host(
        tmp_path,
        env={PREFIX + "HOME": str(tmp_path / "rh")},
        geteuid=lambda: 0,
        systemctl=systemctl,
        systemd_dir=tmp_path / "systemd",
        chown=lambda path, uid, gid: owned.append(path),
    )
    (tmp_path / "systemd").mkdir()
    config = replace(host_config, home=tmp_path / "rh")
    path = service.install(config, host, user="agentrun")
    assert path == tmp_path / "systemd" / "agent-runner.service"
    unit = "agent-runner.service"
    assert calls == [["daemon-reload"], ["enable", "--now", unit], ["restart", unit]]
    assert tmp_path / "rh" in owned  # the home belongs to the service account, not to root
    calls.clear()
    assert service.uninstall(config, host) is True
    assert calls == [["disable", "--now", "agent-runner.service"], ["daemon-reload"]]
    assert service.uninstall(config, host) is False


def test_the_unit_needs_root_and_a_working_systemctl(host_config: Config, tmp_path: Path) -> None:
    config = replace(host_config, home=tmp_path / "rh")
    unprivileged = service_host(tmp_path, env={PREFIX + "HOME": str(tmp_path / "rh")}, geteuid=lambda: 1500)
    with pytest.raises(RunnerError) as caught:
        service.install(config, unprivileged, user="agentrun")
    assert caught.value.code == "service_permission"

    def failing(argv: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 1, "", "failed")

    other = tmp_path / "other"
    other.mkdir()
    broken = service_host(
        other,
        env={PREFIX + "HOME": str(tmp_path / "rh")},
        geteuid=lambda: 0,
        systemctl=failing,
        systemd_dir=tmp_path,
        chown=lambda path, uid, gid: None,
    )
    with pytest.raises(RunnerError) as caught:
        service.install(config, broken, user="agentrun")
    assert caught.value.code == "service_bootstrap_failed"


def test_the_account_groups_are_read_from_the_system(monkeypatch: pytest.MonkeyPatch) -> None:
    entry = pwd.getpwuid(os.getuid())
    found = account_groups(entry.pw_name, entry.pw_gid)
    assert grp.getgrgid(entry.pw_gid).gr_name in found

    def nameless(gid: int) -> Any:
        raise KeyError(gid)

    monkeypatch.setattr(grp, "getgrgid", nameless)
    assert str(entry.pw_gid) in account_groups(entry.pw_name, entry.pw_gid)  # a group without a name keeps its number


def test_a_unit_that_cannot_be_written_or_removed_names_the_permission(
    host_config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = service_host(tmp_path)
    config = replace(host_config, home=tmp_path / "rh")
    service.install(config, host, user="agentrun")  # under pytest: into the home

    def refused_unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError(str(self))

    monkeypatch.setattr(Path, "unlink", refused_unlink)
    with pytest.raises(RunnerError) as caught:
        service.uninstall(config, host)
    assert caught.value.code == "service_permission"
    monkeypatch.undo()

    def refused_open(*args: Any, **kwargs: Any) -> int:
        raise PermissionError("unit directory")

    monkeypatch.setattr(os, "open", refused_open)
    with pytest.raises(RunnerError) as caught:
        service.install(config, host, user="agentrun")
    assert caught.value.code == "service_permission"


def test_the_doctor_of_the_host_checks_the_login_container_and_no_lima(
    base: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`agent-runner doctor` through the command line on the central executor's Linux host (its machine named)."""
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(doctor_cli, "container_ready", lambda image: None)
    env = {**base, PREFIX + "LOGIN_SANDBOX": "container", PREFIX + "LOGIN_CONTAINER_IMAGE": IMAGE}
    code = run_cli(["doctor"], Host(env=env, platform="linux"))
    out = capsys.readouterr().out
    assert code == 1  # synthetic: no hub, no login program
    assert "name=os result=ok detail=supported value=linux-container" in out
    assert "name=login_container result=ok detail=ready" in out
    for absent in ("name=lima ", "name=vz ", "name=golden ", "name=workvm_volume ", "name=workvm_queue "):
        assert absent not in out


def test_a_login_on_the_host_gets_its_container_with_the_image_and_url(
    host_config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: dict[str, Any] = {}

    async def start(image: str, request_id: str, workdir: Path, url: str, **options: Any) -> str:
        started.update(image=image, request_id=request_id, workdir=workdir, url=url, timeout=options["timeout"])
        return "sandbox"

    monkeypatch.setattr(login_container, "start", start)
    monkeypatch.setattr(login_requests, "load_playwright", lambda factory: object)
    opts = SimpleNamespace(sandbox=None, playwright=None, page_timeout=12.0)
    flow: Any = SimpleNamespace(id="req1", context=SimpleNamespace(config=host_config))
    made: Any = asyncio.run(
        login_requests._sandbox(flow, "https://claude.ai/oauth/authorize", tmp_path, cast(Any, opts))
    )
    assert made == "sandbox"
    assert started == {
        "image": IMAGE,
        "request_id": "req1",
        "workdir": tmp_path,
        "url": "https://claude.ai/oauth/authorize",
        "timeout": 12.0,
    }
    flow.context.config = replace(host_config, login_container_image=None)
    with pytest.raises(SandboxError) as caught:
        asyncio.run(login_requests._sandbox(flow, "https://claude.ai/", tmp_path, cast(Any, opts)))
    assert caught.value.reason == "no_sandbox"


def test_the_doctor_checks_engine_and_image_with_the_containers_own_check(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    async def ready(run: Any, image: str) -> None:
        seen.append(image)
        if image == "refused":
            raise SandboxError("image_missing")

    monkeypatch.setattr(login_container, "ready", ready)
    assert doctor_cli.container_ready(IMAGE) is None
    assert doctor_cli.container_ready("refused") == "image_missing"
    assert seen == [IMAGE, "refused"]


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
