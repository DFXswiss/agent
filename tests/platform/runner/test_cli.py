"""U-RUN CLI (05-runner.md section 1.2, ADR-027 section 4): discovery, output formats, exit codes, `run`,
`service`, `uninstall`.

The daemon commands run in process against the real test PostgreSQL (the cluster helpers are injected so that the
store is a fresh test database); one test starts the real `agent-runner run` with its own `initdb` cluster and
stops it with SIGTERM.
"""

from __future__ import annotations

import asyncio
import fcntl
import io
import json
import os
import plistlib
import re
import resource
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_cli.pg import cluster_running
from agent_runner import cli, files, lifecycle, registry, rlimits
from agent_runner.__main__ import main
from agent_runner.cli import Output, run_cli
from agent_runner.errors import RunnerError
from agent_runner.github import archives
from agent_runner.host import Account
from agent_runner.identity import Device, generate_keys, load_identity, write_device, write_keys
from agent_runner.logstamp import Background
from agent_runner.profiling import install as profiling_install
from agent_runner.store.cluster import ClusterTools, lock_path
from agent_runner.store.migrate import load_migrations
from agent_runner.store.pool import store_size
from tests.platform.runner.rlimits_kit import Limits, launchd_start

SECRET = "sk-or-v1-" + "0" * 8 + "-not-a-real-value"

STOP_TASK = """
import asyncio, os, signal
from agent_runner.registry import TaskSpec

async def run(context):
    async with context.pool.connection() as conn:
        cursor = await conn.execute("SELECT count(*) FROM runner.schema_version")
        row = await cursor.fetchone()
    marker = context.host.env["MARKER"]
    with open(marker, "a", encoding="utf-8") as handle:
        enrolled = context.identity is not None
        same_dsn = context.dsn == context.host.env["DSN"]
        handle.write(f"task versions={row[0]} enrolled={enrolled} dsn={same_dsn}\\n")
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.Event().wait()

TASKS = [TaskSpec("probe", run)]
"""

FLUSH_HOOK = """
from agent_runner.registry import ShutdownHook

async def flush(context):
    with open(context.host.env["MARKER"], "a", encoding="utf-8") as handle:
        handle.write(f"flush stopping={context.stopping.is_set()}\\n")

HOOKS = [ShutdownHook("outbox-flush", flush)]
"""

FAILING_TASK = """
from agent_runner.registry import TaskSpec

async def run(context):
    raise RuntimeError("boom")

TASKS = [TaskSpec("failing", run)]
"""

CLEANER = """
from agent_runner.registry import Cleaner

def clean(context):
    with open(context.host.env["MARKER"], "a", encoding="utf-8") as handle:
        handle.write(f"clean dsn={{context.dsn is not None}} home={{context.config.home.is_dir()}}\\n")
    if context.host.env.get("FAIL_CLEANER"):
        raise RuntimeError("secret failure text")

CLEANERS = [Cleaner("{name}", clean)]
"""

HELLO_CLI = """
def hello(args, ctx):
    ctx.out.fact("hello", {"name": args.name, "ok": True, "count": 2, "note": "two words", "empty": ""})
    return 1 if args.name == "fail" else 0

def register(subparsers):
    parser = subparsers.add_parser("hello")
    parser.add_argument("name")
    parser.set_defaults(handler=hello)
"""

# the result line of the first migration run of a fresh store (every numbered migration applied)
APPLIED = f"applied {len(load_migrations())}"


def device(kind: str = "org") -> Device:
    return Device(
        device_id="01900000-0000-7000-8000-000000000001",
        kind=kind,  # type: ignore[arg-type]
        hub_url="https://hub.example.org",
        hub_key="A" * 43,
        enrolled_at="2026-11-21T12:00:00.000Z",
    )


def enroll(home: Path, kind: str = "org") -> None:
    write_keys(home, generate_keys())
    write_device(home, device(kind))


@pytest.fixture
def store_tools(runner_pg_admin: str, runner_dsn: str) -> tuple[ClusterTools, list[str]]:
    """Cluster helpers that hand out the per-test database and record start/stop."""
    calls: list[str] = []

    def ensure(path: Path) -> str:
        calls.append(f"ensure {path.name}")
        (path / "data").mkdir(parents=True, exist_ok=True)
        return runner_pg_admin

    def create_database(admin: str, name: str) -> str:
        calls.append(f"create {name}")
        assert admin == runner_pg_admin
        return runner_dsn

    def stop(path: Path) -> None:
        calls.append(f"stop {path.name}")

    def exists(path: Path) -> bool:
        return (path / "data").is_dir()

    return ClusterTools(ensure=ensure, create_database=create_database, stop=stop, exists=exists), calls


# --- parser, output, exit codes ---------------------------------------------------------------------------------


def test_help_without_command(make_host: Callable[..., Any]) -> None:
    captured = make_host()
    assert run_cli([], captured.host) == 0
    text = captured.stdout.getvalue()
    assert text.startswith("usage: agent-runner")
    for command in ("run", "service", "uninstall"):
        assert command in text


def test_main_reads_sys_argv(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["agent-runner"])
    assert main() == 0
    assert "usage: agent-runner" in capsys.readouterr().out


def test_version(make_host: Callable[..., Any], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        run_cli(["--version"], make_host().host)
    assert stop.value.code == 0
    assert capsys.readouterr().out == "agent-runner 0.1.0\n"


@pytest.mark.parametrize(
    "argv",
    [["nope"], ["service"], ["service", "restart"], ["uninstall", "--force"], ["--json", "run", "extra"]],
)
def test_usage_errors_exit_2(argv: list[str], make_host: Callable[..., Any]) -> None:
    captured = make_host()
    assert run_cli(argv, captured.host) == 2
    err = captured.stderr.getvalue()
    assert err.startswith("usage: agent-runner")
    assert "agent-runner: error:" in err
    assert captured.stdout.getvalue() == ""


def test_config_error_text(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    env = env_for(runner_home, AGENT_RUNNER_HUB_URL="ftp://" + SECRET)
    captured = make_host(env)
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=config_invalid name=HUB_URL\n"
    assert captured.stdout.getvalue() == ""
    assert not runner_home.exists()


def test_config_error_json(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    env = env_for(runner_home, AGENT_RUNNER_VM_LOAD_MAX_PERCENT=SECRET)
    captured = make_host(env)
    assert run_cli(["run", "--json"], captured.host) == 1
    document = json.loads(captured.stdout.getvalue())
    assert document == {"ok": False, "facts": [], "error": {"code": "config_invalid", "name": "VM_LOAD_MAX_PERCENT"}}
    assert captured.stderr.getvalue() == ""
    assert SECRET not in captured.stdout.getvalue()


@pytest.mark.parametrize(("argv", "shared"), [(["run"], False), (["run", "--account-shared"], True)])
def test_run_names_a_shared_account_to_the_daemon(
    argv: list[str],
    shared: bool,
    *,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-2020 L2: an own device's plist runs `run --account-shared`, whose owner's own session counts in the
    daemon's process limit (`rlimits.bound_runner`)."""
    seen: list[bool] = []

    def run_daemon(*_args: Any, shared: bool = False, **_kwargs: Any) -> int:
        seen.append(shared)
        return 0

    monkeypatch.setattr(lifecycle, "run_daemon", run_daemon)
    assert run_cli(argv, make_host(env_for(runner_home)).host) == 0
    assert seen == [shared]


def test_unsupported_os(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    captured = make_host(env_for(runner_home), platform="linux")
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=unsupported_os\n"


def test_json_flag_after_separator_is_an_argument(
    area_package: Callable[[dict[str, str]], str], make_host: Callable[..., Any]
) -> None:
    pkg = area_package({"greet/cli.py": HELLO_CLI})
    captured = make_host(package=pkg)
    assert run_cli(["hello", "--", "--json"], captured.host) == 0
    assert captured.stdout.getvalue().startswith("runner.hello name=--json ")


def test_discovered_command_text_output(
    area_package: Callable[[dict[str, str]], str], make_host: Callable[..., Any]
) -> None:
    pkg = area_package({"greet/cli.py": HELLO_CLI})
    captured = make_host(package=pkg)
    assert run_cli(["hello", "world"], captured.host) == 0
    assert captured.stdout.getvalue() == 'runner.hello name=world ok=yes count=2 note="two words" empty=""\n'
    failing = make_host(package=pkg)
    assert run_cli(["hello", "fail"], failing.host) == 1


def test_discovered_command_json_output(
    area_package: Callable[[dict[str, str]], str], make_host: Callable[..., Any]
) -> None:
    pkg = area_package({"greet/cli.py": HELLO_CLI})
    captured = make_host(package=pkg)
    assert run_cli(["--json", "hello", "world"], captured.host) == 0
    document = json.loads(captured.stdout.getvalue())
    assert document == {
        "ok": True,
        "facts": [{"fact": "runner.hello", "name": "world", "ok": True, "count": 2, "note": "two words", "empty": ""}],
    }
    failing = make_host(package=pkg)
    assert run_cli(["--json", "hello", "fail"], failing.host) == 1
    assert json.loads(failing.stdout.getvalue())["ok"] is False


def test_broken_registration_is_a_failure(
    area_package: Callable[[dict[str, str]], str], make_host: Callable[..., Any]
) -> None:
    pkg = area_package({"greet/cli.py": "register = 'not callable'\n"})
    captured = make_host(package=pkg)
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=registry_invalid name=greet.cli\n"


def test_output_rejects_bad_names(make_host: Callable[..., Any]) -> None:
    out = Output(host=make_host().host, json_mode=False)
    with pytest.raises(ValueError, match="identifiers"):
        out.fact("Bad", {})
    with pytest.raises(ValueError, match="identifiers"):
        out.fact("ok", {"Bad Key": 1})
    out.fact("bare", {})
    assert out.host.stdout.getvalue() == "runner.bare\n"  # type: ignore[attr-defined]


def test_output_quotes_special_values(make_host: Callable[..., Any]) -> None:
    out = Output(host=make_host().host, json_mode=False)
    out.fact("x", {"a": 'say "hi"', "b": "back\\slash", "c": False})
    assert out.host.stdout.getvalue() == 'runner.x a="say \\"hi\\"" b="back\\\\slash" c=no\n'  # type: ignore[attr-defined]


# --- service ----------------------------------------------------------------------------------------------------


def test_service_install_and_uninstall_commands(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    env = env_for(runner_home)
    captured = make_host(env)
    assert run_cli(["service", "install", "--user", "svc"], captured.host) == 0
    plist = runner_home / "swiss.dfx.agent-runner.plist"
    assert captured.stdout.getvalue() == f"runner.service action=install label=swiss.dfx.agent-runner plist={plist}\n"
    assert plist.is_file()
    del env["AGENT_RUNNER_HUB_URL"]
    second = make_host(env)
    assert run_cli(["--json", "service", "uninstall"], second.host) == 0
    assert json.loads(second.stdout.getvalue()) == {
        "ok": True,
        "facts": [
            {"fact": "runner.service", "action": "uninstall", "label": "swiss.dfx.agent-runner", "removed": True}
        ],
    }
    assert fake_tools.calls == []


def test_service_install_requires_the_hub_settings(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    env = env_for(runner_home)
    del env["AGENT_RUNNER_PLATFORM_ROOT_KEY"]
    captured = make_host(env)
    assert run_cli(["service", "install"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=config_invalid name=PLATFORM_ROOT_KEY\n"


# --- uninstall --------------------------------------------------------------------------------------------------


def test_uninstall_without_store_and_identity(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    captured = make_host(env_for(runner_home))
    assert run_cli(["uninstall"], captured.host) == 0
    assert captured.stdout.getvalue() == "runner.uninstall service=absent cleaners=1 store=deleted identity=deleted\n"
    assert not runner_home.exists()


def populate(home: Path) -> None:
    enroll(home)
    for name in ("pg/data", "golden", "log", "tmp/op", "vm"):
        (home / name).mkdir(parents=True, mode=0o700)
    (home / "vm" / "vm-0000000a.token").write_text("t", encoding="utf-8")
    (home / "swiss.dfx.agent-runner.plist").write_text("p", encoding="utf-8")
    (home / "image-build.lock").touch()
    (home / "image-build.gate").touch()


def test_uninstall_keep_identity(
    make_host: Callable[..., Any],
    *,
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    tmp_path: Path,
) -> None:
    tools, calls = store_tools
    populate(runner_home)
    before = load_identity(runner_home)
    marker = tmp_path / "marker"
    pkg = area_package({"vm/uninstall.py": CLEANER.format(name="vms")})
    captured = make_host(env_for(runner_home, MARKER=str(marker)), cluster=tools, package=pkg)
    assert run_cli(["uninstall", "--keep-identity"], captured.host) == 0
    assert captured.stdout.getvalue() == "runner.uninstall service=removed cleaners=1 store=deleted identity=kept\n"
    assert marker.read_text(encoding="utf-8") == "clean dsn=True home=True\n"
    assert calls == ["ensure pg", "create agent_runner", "stop pg"]
    assert sorted(p.name for p in runner_home.iterdir()) == ["device.json", "keys"]
    assert load_identity(runner_home) == before


def test_uninstall_deletes_identity_and_home(
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    store_tools: tuple[ClusterTools, list[str]],
) -> None:
    tools, _ = store_tools
    populate(runner_home)
    captured = make_host(env_for(runner_home), cluster=tools)
    assert run_cli(["--json", "uninstall"], captured.host) == 0
    assert json.loads(captured.stdout.getvalue())["facts"][0]["identity"] == "deleted"
    assert not runner_home.exists()


def test_uninstall_keeps_foreign_files_and_the_home(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, tmp_path: Path
) -> None:
    enroll(runner_home)
    (runner_home / "notes.txt").write_text("operator file", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k", encoding="utf-8")
    (runner_home / "log").symlink_to(outside)
    captured = make_host(env_for(runner_home))
    assert run_cli(["uninstall"], captured.host) == 0
    assert sorted(p.name for p in runner_home.iterdir()) == ["notes.txt"]
    assert (outside / "keep").exists()


def test_uninstall_cleaner_failure_keeps_the_store(
    make_host: Callable[..., Any],
    *,
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    tmp_path: Path,
) -> None:
    tools, calls = store_tools
    populate(runner_home)
    marker = tmp_path / "marker"
    pkg = area_package({"vm/uninstall.py": CLEANER.format(name="vms")})
    env = env_for(runner_home, MARKER=str(marker), FAIL_CLEANER="1")
    captured = make_host(env, cluster=tools, package=pkg)
    assert run_cli(["uninstall"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=uninstall_failed name=vms\n"
    assert "secret failure text" not in captured.stderr.getvalue()
    assert (runner_home / "pg" / "data").is_dir()
    assert load_identity(runner_home) is not None
    assert "stop pg" not in calls


# --- run --------------------------------------------------------------------------------------------------------


def run_env(env_for: Callable[..., dict[str, str]], home: Path, marker: Path, dsn: str, **extra: str) -> dict[str, str]:
    return env_for(home, MARKER=str(marker), DSN=dsn, **extra)


def test_run_until_sigterm(
    make_host: Callable[..., Any],
    *,
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    runner_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, calls = store_tools
    restarted: list[Path] = []
    alone: list[bool] = []

    def restart(pg_dir: Path, _tools: ClusterTools) -> bool:
        restarted.append(pg_dir)
        # the daemon holds the users' lock alone here: no command uses the cluster it restarts (`store_owner`)
        descriptor = os.open(lock_path(pg_dir), os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            alone.append(False)
        except BlockingIOError:
            alone.append(True)
        finally:
            os.close(descriptor)
        return True

    # HOT-61: a cluster an older daemon left running is restarted before the store starts (here: reported so)
    monkeypatch.setattr(lifecycle, "restart_inherited", restart)
    marker = tmp_path / "marker"
    (runner_home / "tmp").mkdir(parents=True, mode=0o700)
    os.chmod(runner_home, 0o700)
    (runner_home / "tmp" / "stale").write_text("old scratch", encoding="utf-8")
    pkg = area_package({"probe/tasks.py": STOP_TASK, "probe/shutdown.py": FLUSH_HOOK})
    # a fixed capacity limit of an older runner.env is ignored and named once (ADR-075 addendum 2)
    old = {"AGENT_RUNNER_SESSIONS_PER_VM": "16", "AGENT_RUNNER_WORKVM_SLOTS": "4"}
    captured = make_host(
        run_env(env_for, runner_home, marker, runner_dsn, **old), cluster=tools, package=pkg, install_signals=True
    )
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run_cli(["run"], captured.host) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert captured.stdout.getvalue() == (
        f'runner.migrate result="{APPLIED}"\n'
        "runner.config.ignored name=SESSIONS_PER_VM reason=fixed_limit_removed\n"
        "runner.config.ignored name=WORKVM_SLOTS reason=fixed_limit_removed\n"
        "runner.run tasks=1 enrolled=no\n"
    )
    versions = len(load_migrations())
    expected = f"task versions={versions} enrolled=False dsn=True\nflush stopping=True\n"
    assert marker.read_text(encoding="utf-8") == expected
    assert calls == ["ensure pg", "create agent_runner", "stop pg"]
    assert list((runner_home / "tmp").iterdir()) == []
    for name in ("", "log", "tmp"):
        assert (runner_home / name).stat().st_mode & 0o777 == 0o700
    err = captured.stderr.getvalue()
    assert "runner.supervisor stop_requested" in err
    assert "runner.supervisor stopped" in err
    # HOT-61: the limit of open files and the need, logged at start and stored for `doctor`
    started = re.search(r"runner\.files limit=(\d+) need=(\d+) wanted=\d+", err)
    assert started is not None
    with psycopg.connect(runner_dsn) as conn:
        row = conn.execute("SELECT value FROM runner.sync_state WHERE key = 'open_files'").fetchone()
    assert row == (f"{started.group(1)} {started.group(2)}",)
    assert restarted == [runner_home / "pg"]
    assert alone == [True]
    assert "runner.store waiting" not in err  # nobody used the cluster at the start
    assert err.index("runner.files limit=") < err.index("runner.store restarted reason=inherited")


@pytest.mark.parametrize(("argv", "shared"), [(["run"], False), (["run", "--account-shared"], True)])
def test_run_bounds_the_daemon_right_after_its_open_files(
    argv: list[str],
    shared: bool,
    *,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    runner_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-2020 L2 and L3 through the real `run_daemon`: right after `files.start` the daemon lowers its account's
    processes (for its pool connections, with the owner's session when `--account-shared`), makes the open files
    `files.start` reached its hard limit and writes no core file, soft and hard alike, and logs `runner.limits`
    before its store starts. The system calls are a double: this test process keeps its own limits."""
    tools, _ = store_tools
    limits = Limits(launchd_start()).install(monkeypatch)
    monkeypatch.setattr(rlimits, "active", lambda: True)
    marker = tmp_path / "marker"
    pkg = area_package({"probe/tasks.py": STOP_TASK})
    env = run_env(env_for, runner_home, marker, runner_dsn)
    captured = make_host(env, cluster=tools, package=pkg, install_signals=True)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run_cli(argv, captured.host) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    err = captured.stderr.getvalue()
    started = re.search(r"runner\.files limit=(\d+) need=(\d+) wanted=\d+", err)
    assert started is not None
    open_files = int(started.group(1))  # `open_files[0]` of `files.start`
    connections = store_size(None, len(registry.tasks(pkg)))  # what `run_daemon` gives `files.start`
    processes = rlimits.runner_process_limit(files.host_mib(), connections, shared=shared)
    assert limits.limits == {
        resource.RLIMIT_NPROC: (processes, processes),
        resource.RLIMIT_NOFILE: (open_files, open_files),
        resource.RLIMIT_CORE: (0, 0),
    }
    line = f"runner.limits processes={processes} files={open_files} core=0"
    assert line in err
    assert err.index("runner.files limit=") < err.index(line)
    assert processes > rlimits.PROCESS_CEILING if shared else processes <= rlimits.PROCESS_CEILING


@pytest.mark.parametrize("left_over", ["0", "4"])
def test_run_with_a_left_over_pool_setting_starts_and_reports_it_once(
    make_host: Callable[..., Any],
    *,
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    runner_dsn: str,
    tmp_path: Path,
    left_over: str,
) -> None:
    """ADR-009 addendum: an old AGENT_RUNNER_POOL_SIZE in runner.env is no config_invalid; the daemon starts and names
    it once in its log; the pool is the hub's `pool.session` (ADR-820)."""
    tools, _ = store_tools
    marker = tmp_path / "marker"
    pkg = area_package({"probe/tasks.py": STOP_TASK})
    env = run_env(env_for, runner_home, marker, runner_dsn, AGENT_RUNNER_POOL_SIZE=left_over)
    captured = make_host(env, cluster=tools, package=pkg, install_signals=True)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run_cli(["run"], captured.host) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert captured.stdout.getvalue() == (
        "runner.config_ignored name=POOL_SIZE reason=decided_by_hub\n"
        f'runner.migrate result="{APPLIED}"\nrunner.run tasks=1 enrolled=no\n'
    )
    assert "config_invalid" not in captured.stderr.getvalue()


def test_the_start_names_every_left_over_setting_with_its_reason() -> None:
    """`lifecycle._announce` (ADR-1085 D3, ADR-820): a left-over `VM_DISK_GIB` is named with the disk per core that
    holds now (`vm_size.GIB_PER_CPU`, 15), the two settings of the former token files with what replaces them
    (ADR-538), every other retired setting as decided by the hub, and a moved one once each - a unit of the step the
    daemon's start runs, which the start test above shows for `POOL_SIZE` alone."""
    lines: list[tuple[str, dict[str, str | int]]] = []
    ignored = ("VM_DISK_GIB", "POOL_SIZE", "OPERATOR_SUBSCRIPTION_DIR", "OPERATOR_SUBSCRIPTION_ORGS", "CENTRAL_BUILDS")
    config: Any = SimpleNamespace(ignored=ignored, moved=("SESSION_IDLE_SECONDS",))
    replaced = "replaced_by_further_subscription_use_pool"
    lifecycle._announce(config, lambda line, fields: lines.append((line, fields)))
    assert lines == [
        ("config_ignored", {"name": "VM_DISK_GIB", "disk_gib_per_core": 15}),
        ("config_ignored", {"name": "POOL_SIZE", "reason": "decided_by_hub"}),
        ("config_ignored", {"name": "OPERATOR_SUBSCRIPTION_DIR", "reason": replaced}),
        ("config_ignored", {"name": "OPERATOR_SUBSCRIPTION_ORGS", "reason": replaced}),
        ("config_ignored", {"name": "CENTRAL_BUILDS", "reason": "decided_by_hub"}),
        ("config_moved", {"name": "SESSION_IDLE_SECONDS", "reason": "decided_by_hub"}),
    ]


def test_the_start_removes_what_an_earlier_version_kept(tmp_path: Path) -> None:
    """KONZEPT E-96: the GitHub archives an earlier version kept go at the start; an entry that is not there is fine."""
    home = tmp_path / "home"
    config: Any = SimpleNamespace(home=home, log_dir=home / "log", tmp_dir=home / "tmp")
    kept = home / archives.FORMER_DIRECTORY
    kept.mkdir(parents=True)
    (kept / "a.tar").write_bytes(b"plain tar")
    for _ in range(2):
        lifecycle.prepare_home(config)
        assert sorted(path.name for path in home.iterdir()) == ["log", "tmp"]


def test_run_enrolled_json(
    make_host: Callable[..., Any],
    *,
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
    runner_dsn: str,
    tmp_path: Path,
) -> None:
    tools, _ = store_tools
    enroll(runner_home)
    marker = tmp_path / "marker"
    pkg = area_package({"probe/tasks.py": STOP_TASK})
    captured = make_host(
        run_env(env_for, runner_home, marker, runner_dsn), cluster=tools, package=pkg, install_signals=True
    )
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run_cli(["--json", "run"], captured.host) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    document = json.loads(captured.stdout.getvalue())
    assert document["facts"] == [
        {"fact": "runner.migrate", "result": APPLIED},
        {"fact": "runner.run", "tasks": 1, "enrolled": "yes"},
    ]
    assert "enrolled=True" in marker.read_text(encoding="utf-8")


ALIVE_TASK = """
import asyncio, os, signal
from agent_runner.registry import TaskSpec

async def poll(context):
    while True:  # outside the supervisor: it must never reach the closed pool (HOT-59)
        async with context.pool.connection() as conn:
            await conn.execute("SELECT 1")
        await asyncio.sleep(0)

async def run(context):
    asyncio.ensure_future(poll(context))
    while "runner.alert task_failing name=failing" not in context.host.stderr.getvalue():
        await asyncio.sleep(0.01)
    async with context.pool.connection() as conn:  # the daemon still serves
        await conn.execute("SELECT 1")
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.Event().wait()

TASKS = [TaskSpec("alive", run)]
"""


def test_run_a_task_that_keeps_failing_raises_the_alarm_and_the_daemon_goes_on(
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
) -> None:
    """HOT-59: the restart limit ended the daemon with exit 1, its process lived on with a closed pool. Now the task
    stays in its restart with the alarm, the other tasks serve, and the stop ends cleanly."""
    tools, calls = store_tools
    pkg = area_package({"bad/tasks.py": FAILING_TASK, "alive/tasks.py": ALIVE_TASK})

    async def no_wait(_seconds: float) -> None:
        await asyncio.sleep(0)

    # A clock that stands still puts every restart into the same 60 s window.
    captured = make_host(
        env_for(runner_home), cluster=tools, package=pkg, clock=lambda: 0.0, sleep=no_wait, install_signals=True
    )
    previous = signal.getsignal(signal.SIGTERM)
    try:
        assert run_cli(["run"], captured.host) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    text = captured.stderr.getvalue()
    assert "runner.alert task_failing name=failing restarts=11" in text
    assert "task_failed name=failing error=RuntimeError at=" in text
    assert "restart_limit" not in text
    assert "runner.stray_tasks cancelled=1" in text
    assert "PoolClosed" not in text
    assert "boom" not in text
    assert calls[-1] == "stop pg"


def test_teardowns_get_their_time_before_the_remaining_tasks_are_cancelled() -> None:
    """Review of HOT-59: the shielded deletion of a VM was cancelled with every other task at the stop."""
    from agent_runner.registry import TEARDOWN  # noqa: PLC0415

    async def scenario() -> tuple[list[str], int]:
        done: list[str] = []

        async def teardown() -> None:
            await asyncio.sleep(0.05)
            done.append("teardown")

        async def other() -> None:
            await asyncio.Event().wait()

        before = asyncio.all_tasks()
        torn = asyncio.create_task(teardown(), name=f"{TEARDOWN}wvm-1")
        stray = asyncio.create_task(other())
        count = await lifecycle._finish_stray_tasks(1.0, before, teardown=1.0)
        done.append("cancelled" if stray.cancelled() else "running")
        assert torn.done()
        return done, count

    assert asyncio.run(scenario()) == (["teardown", "cancelled"], 2)


def test_a_teardown_begun_by_the_cancel_gets_its_time_too() -> None:
    """Review of HOT-59: a cancelled implicit start begins its teardown only then; it was not waited for."""
    from agent_runner.registry import TEARDOWN  # noqa: PLC0415

    async def scenario() -> tuple[list[str], int]:
        done: list[str] = []

        async def clean_up() -> None:
            await asyncio.sleep(0.05)
            done.append("teardown")

        async def start() -> None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                torn = asyncio.create_task(clean_up(), name=f"{TEARDOWN}wvm-2")
                await asyncio.shield(torn)
                raise

        before = asyncio.all_tasks()
        starting = asyncio.create_task(start())
        await asyncio.sleep(0)
        count = await lifecycle._finish_stray_tasks(0.5, before, teardown=1.0)
        done.append("cancelled" if starting.cancelled() else "running")
        return done, count

    assert asyncio.run(scenario()) == (["teardown", "cancelled"], 2)


def test_a_teardown_that_overruns_its_time_is_cancelled_with_the_rest() -> None:
    """A teardown gets its time, not more: one that is still running then is cancelled before the pool closes."""
    from agent_runner.registry import TEARDOWN  # noqa: PLC0415

    async def scenario() -> tuple[bool, int]:
        async def endless() -> None:
            await asyncio.Event().wait()

        before = asyncio.all_tasks()
        torn = asyncio.create_task(endless(), name=f"{TEARDOWN}wvm-3")
        count = await lifecycle._finish_stray_tasks(0.5, before, teardown=0.01)
        return torn.cancelled(), count

    assert asyncio.run(scenario()) == (True, 1)


def test_the_store_is_stopped_once_by_whichever_path_comes_first() -> None:
    calls: list[str] = []
    stop = lifecycle._once(lambda: calls.append("stop"))
    stop()
    stop()
    assert calls == ["stop"]


def test_the_exit_watchdog_ends_a_process_that_does_not_end() -> None:
    """HOT-59: whatever still runs after the supervisor returned, the process ends with its code."""
    ended: list[int] = []
    order: list[str] = []
    log = io.StringIO()
    # the daemon log's waiting lines are written first (`logstamp.Background.close`), then its own line
    out = Background(log)
    out.write("runner.supervisor stopped\n")

    def drain() -> None:
        out.close()
        order.append("log")

    watchdog = lifecycle.ExitWatchdog(0.01, lambda: order.append("store"), log, hard_exit=ended.append, drain=drain)
    watchdog.arm(75)
    watchdog.thread.join(5)
    assert (ended, order) == ([75], ["log", "store"])
    assert log.getvalue().endswith("runner.supervisor stopped\nrunner.exit_forced code=75 after_s=0.01\n")
    cancelled = lifecycle.ExitWatchdog(60, lambda: order.append("never"), log, hard_exit=ended.append)
    cancelled.arm(0)
    cancelled.cancel()
    cancelled.thread.join(5)
    never_armed = lifecycle.ExitWatchdog(0.0, lambda: order.append("never"), log, hard_exit=ended.append)
    never_armed.cancel()
    never_armed.thread.join(5)
    assert not cancelled.thread.is_alive()
    assert not never_armed.thread.is_alive()
    assert (ended, order) == ([75], ["log", "store"])


def test_the_exit_watchdog_is_armed_without_starting_a_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-02: the daemon that had to end itself could start no thread any more. The watchdog's thread exists
    before; arming it starts none (a refused start here would fail the test)."""
    ended: list[int] = []
    log = io.StringIO()
    watchdog = lifecycle.ExitWatchdog(0.01, lambda: None, log, hard_exit=ended.append)

    def refused(_self: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refused)
    watchdog.arm(75)
    watchdog.thread.join(5)
    assert ended == [75]


def test_the_exit_watchdog_survives_a_broken_log_and_store_stop() -> None:
    """The log and the stop of the store are best effort: the process still ends with its code."""

    class Broken(io.StringIO):
        def write(self, _text: str) -> int:
            raise OSError("closed")

    def stop() -> None:
        raise RuntimeError("store")

    ended: list[int] = []
    watchdog = lifecycle.ExitWatchdog(0.0, stop, Broken(), hard_exit=ended.append)
    watchdog.arm(1)
    watchdog.thread.join(5)
    assert ended == [1]


RESTART_TASK = """
import asyncio, itertools, threading
from agent_runner.registry import TaskSpec
from agent_runner.selfcheck import tasks

def refused(_thread):
    raise RuntimeError("can't start new thread")

async def run(context):
    await asyncio.to_thread(lambda: None)  # the loop's default executor exists, as in the daemon
    ticks = itertools.count(0, 30)
    looks = []

    def look():
        looks.append(1)
        if len(looks) == 3:  # from here on the process can start no thread, as on the night of the finding
            threading.Thread.start = refused
        return "threads"

    # the system refuses every probe; the clock moves 30 s per round: the third round restarts the daemon
    await tasks.watch(
        context, probe_s=0.0, clock=lambda: float(next(ticks)), look_once=look, thread_limit=lambda _log: None
    )

TASKS = [TaskSpec("self-check", run)]
"""


def test_run_ends_with_75_when_the_process_can_no_longer_start_threads(
    monkeypatch: pytest.MonkeyPatch,
    *,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    area_package: Callable[[dict[str, str]], str],
    store_tools: tuple[ClusterTools, list[str]],
) -> None:
    """2026-12-02: every work VM step failed for 27 minutes with `can't start new thread` until a person restarted the
    daemon. Now its check of itself ends it after a minute of refusals with exit 75, through the graceful stop (pool
    closed, store stopped), so launchd's `KeepAlive` starts a new process - also when closing the event loop cannot
    start the thread `asyncio.run` wants for the default executor. The executor's threads were then never shut down,
    and the interpreter's exit would wait for one that hangs: the exit watchdog stays armed and ends the process."""
    tools, calls = store_tools
    pkg = area_package({"selfcheck/tasks.py": RESTART_TASK})
    ended: list[int] = []
    monkeypatch.setattr(lifecycle, "EXIT_GRACE_S", 0.05)
    captured = make_host(env_for(runner_home), cluster=tools, package=pkg, hard_exit=ended.append)
    start = threading.Thread.start
    try:
        assert run_cli(["run"], captured.host) == 75
    finally:
        threading.Thread.start = start  # type: ignore[method-assign]
    deadline = time.monotonic() + 5
    while not ended and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ended == [75]
    text = captured.stderr.getvalue()
    assert "runner.alert pass_failing area=selfcheck pass=probe reason=threads" in text
    assert "runner.alert self_restart reason=threads failed_s=60" in text
    assert "runner.supervisor restart_requested reason=threads" in text
    assert text.index("restart_requested") < text.index("runner.supervisor stopped")
    assert "runner.loop_close_failed code=75 error=RuntimeError reason=threads_exhausted at=" in text
    assert "runner.exit_forced code=75" in text
    assert calls.count("stop pg") == 1  # the watchdog's stop of the store is the main path's, run once
    assert calls[-1] == "stop pg"


def test_run_raises_when_the_loop_fails_before_the_daemon_decided_its_code(
    monkeypatch: pytest.MonkeyPatch,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    store_tools: tuple[ClusterTools, list[str]],
) -> None:
    """Only a failure after the daemon decided its exit code is set aside; one before it ends the run as before. A
    daemon that never decided to end (never armed its watchdog) ends on its own way: the watchdog is cancelled."""
    tools, calls = store_tools

    async def broken(*_args: object, **_keywords: object) -> int:
        raise RuntimeError("the pool did not open")

    ended: list[int] = []
    monkeypatch.setattr(lifecycle, "_serve", broken)
    monkeypatch.setattr(lifecycle, "EXIT_GRACE_S", 0.01)
    captured = make_host(env_for(runner_home), cluster=tools, hard_exit=ended.append)
    assert run_cli(["run"], captured.host) == 1
    time.sleep(0.2)
    assert ended == []
    assert "loop_close_failed" not in captured.stderr.getvalue()
    assert calls[-1] == "stop pg"


def test_a_daemon_that_fails_after_it_decided_to_end_keeps_its_exit_watchdog(
    monkeypatch: pytest.MonkeyPatch,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    store_tools: tuple[ClusterTools, list[str]],
) -> None:
    """Review of the self-check: `_serve` armed the watchdog and then failed (the stray tasks, the close of the pool).
    The executor's threads may never have been shut down, so the watchdog stays armed and ends the process."""
    tools, _calls = store_tools

    async def armed_then_broken(*_args: object, arm_exit: Callable[[int], None], **_keywords: object) -> int:
        arm_exit(1)
        raise RuntimeError("the pool did not close")

    ended: list[int] = []
    monkeypatch.setattr(lifecycle, "_serve", armed_then_broken)
    monkeypatch.setattr(lifecycle, "EXIT_GRACE_S", 0.01)
    captured = make_host(env_for(runner_home), cluster=tools, hard_exit=ended.append)
    assert run_cli(["run"], captured.host) == 1
    deadline = time.monotonic() + 5
    while not ended and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ended == [1]
    assert "runner.exit_forced code=1" in captured.stderr.getvalue()


def test_run_org_device_refuses_openrouter_key(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, tmp_path: Path
) -> None:
    enroll(runner_home, "org")
    key = tmp_path / "or.key"
    key.write_text(SECRET, encoding="utf-8")
    os.chmod(key, 0o600)
    captured = make_host(env_for(runner_home, AGENT_RUNNER_OPENROUTER_KEY_FILE=str(key)))
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=config_invalid name=OPENROUTER_KEY_FILE\n"


def test_run_failed_migration(
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    store_tools: tuple[ClusterTools, list[str]],
    runner_dsn: str,
) -> None:
    tools, calls = store_tools
    with psycopg.connect(runner_dsn, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA runner")
        conn.execute("CREATE TABLE runner.scope_key (squatter int)")
    captured = make_host(env_for(runner_home), cluster=tools)
    assert run_cli(["run"], captured.host) == 1
    assert captured.stdout.getvalue() == 'runner.migrate result="failed 0001_runner"\n'
    first, last = captured.stderr.getvalue().splitlines()
    assert re.fullmatch(r"ts=\S+ runner\.files limit=\d+ need=\d+ wanted=\d+", first)  # HOT-61, before the store
    assert last == "runner.error code=migration_failed name=0001_runner"
    assert calls[-1] == "stop pg"


def test_run_identity_error(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    write_keys(runner_home, generate_keys())
    captured = make_host(env_for(runner_home))
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=identity_incomplete\n"


def test_cli_module_constants() -> None:
    assert (cli.EXIT_OK, cli.EXIT_FAILURE, cli.EXIT_USAGE) == (0, 1, 2)
    assert isinstance(RunnerError("x"), Exception)


# --- real process -----------------------------------------------------------------------------------------------

DAEMON_ON_MACOS = (
    "import sys\n"
    "from agent_runner.__main__ import main\n"
    "from agent_runner.host import Host\n"
    "sys.exit(main(['run'], Host(platform='darwin')))\n"
)
"""`python -m agent_runner run` with the host's platform set to macOS."""


def test_real_daemon_process_stops_on_sigterm(env_for: Callable[..., dict[str, str]], runner_home: Path) -> None:
    """`python -m agent_runner run` with its own initdb cluster; SIGTERM ends it with exit 0 within 10 s."""
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    # The VM tasks (VM-02) run too: a prefix of its own keeps them away from any Lima instance of this machine.
    env["AGENT_RUNNER_VM_PREFIX"] = "wp-daemon-test-"
    for name, value in os.environ.items():
        if name in ("AGENT_PG_BIN", "HOME", "TMPDIR") or name.startswith("COVERAGE"):
            env[name] = value
    # The runner runs on macOS only (R-3.6, `config.check_platform`): the real process is told it runs there, as the
    # host of every in-process test is, so the test also runs on the Linux runners of CI (ADR-552).
    proc = subprocess.Popen(
        [sys.executable, "-c", DAEMON_ON_MACOS],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        lines: list[str] = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 1.0)
            if ready:
                line = proc.stdout.readline()
                if not line:
                    break
                lines.append(line)
                if line.startswith("runner.run "):
                    break
        assert lines[0] == f'runner.migrate result="{APPLIED}"\n'
        # the number of tasks grows as areas register them
        assert re.fullmatch(r"runner\.run tasks=\d+ enrolled=no\n", lines[1])
        assert len(lines) == 2
        time.sleep(0.2)
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=15) == 0
        assert time.monotonic() - started < 10
        assert proc.stderr is not None
        assert "runner.supervisor stopped" in proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert (runner_home / "pg" / "port").is_file()
    assert cluster_running(runner_home / "pg") is False


# --- root and broken-state handling -----------------------------------------------------------------------------


def test_run_as_root_is_refused(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    captured = make_host(env_for(runner_home), geteuid=lambda: 0)
    assert run_cli(["run"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=run_as_root\n"
    assert not runner_home.exists()


def installed_plist(path: Path, user: object = "runner", env: object = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = {
        "Label": "swiss.dfx.agent-runner",
        "UserName": user,
        "EnvironmentVariables": env if env is not None else {"AGENT_RUNNER_HOME": "/srv/runner", "PATH": "/usr/bin"},
    }
    path.write_bytes(plistlib.dumps(data))


def test_uninstall_as_root_delegates_to_the_runner_account(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    captured = make_host(env, geteuid=lambda: 0)
    plist = captured.host.launch_daemons_dir / "swiss.dfx.agent-runner.plist"
    installed_plist(plist)
    fake_tools.answers["sudo"] = [(0, "runner.uninstall service=absent cleaners=0 store=deleted identity=kept\n", "")]
    assert run_cli(["uninstall", "--keep-identity"], captured.host) == 0
    assert not plist.exists()
    assert fake_tools.calls == [
        ("launchctl", ["bootout", "system/swiss.dfx.agent-runner"]),
        (
            "sudo",
            [
                "-u",
                "runner",
                "-H",
                "--",
                "/usr/bin/env",
                "-i",
                "AGENT_RUNNER_HOME=/srv/runner",
                f"HOME={captured.host.account('runner').home}",  # what launchd gives the daemon: Lima needs it
                "LOGNAME=runner",
                "PATH=/usr/bin",
                "USER=runner",
                sys.executable,
                "-m",
                "agent_runner",
                "uninstall",
                "--keep-identity",
            ],
        ),
    ]
    assert captured.stdout.getvalue() == "runner.uninstall service=removed user=runner identity=kept\n"
    assert "runner.uninstall_step runner.uninstall service=absent" in captured.stderr.getvalue()


def test_uninstall_as_root_gives_the_account_step_the_environment_launchd_builds(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    """10.12.: the plist has no `HOME` and `env -i` dropped the one of `sudo -H`, so `limactl` stopped and the VM
    cleaner failed (`uninstall_failed vm-instances`). The account's `HOME`, `USER`, `LOGNAME` and `SHELL` come from the
    account database below the plist's variables; a variable the plist sets wins, as with launchd."""
    entry = Account(uid=501, gid=20, home=Path("/var/runner-home"), shell="/bin/zsh")
    captured = make_host(env_for(runner_home), geteuid=lambda: 0, account=lambda name: entry)
    plist = runner_home / "swiss.dfx.agent-runner.plist"
    installed_plist(plist, env={"AGENT_RUNNER_HOME": "/srv/runner", "PATH": "/usr/bin", "USER": "plist-user"})
    fake_tools.answers["sudo"] = [(0, "", "")]
    assert run_cli(["uninstall"], captured.host) == 0
    argv = fake_tools.calls[-1][1]
    assert argv[argv.index("-i") + 1 : argv.index(sys.executable)] == [
        "AGENT_RUNNER_HOME=/srv/runner", "HOME=/var/runner-home", "LOGNAME=runner", "PATH=/usr/bin", "SHELL=/bin/zsh",
        "USER=plist-user",
    ]  # fmt: skip
    installed_plist(plist, env={"HOME": "/var/elsewhere-home"})
    fake_tools.answers["sudo"] = [(0, "", "")]
    assert run_cli(["uninstall"], captured.host) == 0
    argv = fake_tools.calls[-1][1]
    assert "HOME=/var/elsewhere-home" in argv
    assert "HOME=/var/runner-home" not in argv


def test_uninstall_as_root_refuses_an_account_the_database_does_not_know(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    captured = make_host(env_for(runner_home), geteuid=lambda: 0)
    plist = runner_home / "swiss.dfx.agent-runner.plist"
    installed_plist(plist, user="ghost")  # the conftest's account database knows no `ghost`
    assert run_cli(["uninstall"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=service_user_invalid\n"
    assert plist.exists()  # nothing removed
    assert fake_tools.calls == []


def test_uninstall_as_root_failure_of_the_account_step(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    env = env_for(runner_home)
    captured = make_host(env, geteuid=lambda: 0)
    installed_plist(runner_home / "swiss.dfx.agent-runner.plist")
    fake_tools.answers["sudo"] = [(1, "", "runner.error code=store_unavailable\n")]
    assert run_cli(["uninstall"], captured.host) == 1
    err = captured.stderr.getvalue()
    assert "runner.uninstall_step runner.error code=store_unavailable" in err
    assert err.endswith("runner.error code=uninstall_failed name=runner_account\n")
    assert fake_tools.calls[0][1][-1] == "uninstall"


@pytest.mark.parametrize(
    ("user", "env"),
    [(None, None), (5, {"PATH": "/usr/bin"}), ("runner", "not a dict"), ("runner", {"PATH": 5}), ("root", {})],
)
def test_uninstall_as_root_needs_a_valid_plist(
    user: object,
    env: object,
    *,
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    fake_tools: Any,
) -> None:
    captured = make_host(env_for(runner_home), geteuid=lambda: 0)
    if user is not None:
        installed_plist(runner_home / "swiss.dfx.agent-runner.plist", user, env)
    assert run_cli(["uninstall"], captured.host) == 1
    code = "service_user_invalid" if user == "root" else "uninstall_as_root"
    assert captured.stderr.getvalue() == f"runner.error code={code}\n"
    assert fake_tools.calls == []


def test_uninstall_as_account_refuses_while_the_system_service_exists(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    enroll(runner_home)
    captured = make_host(env)
    installed_plist(captured.host.launch_daemons_dir / "swiss.dfx.agent-runner.plist")
    assert run_cli(["uninstall"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=service_installed\n"
    assert load_identity(runner_home) is not None
    assert fake_tools.calls == []


def test_uninstall_as_account_without_system_service(
    make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path, fake_tools: Any
) -> None:
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    enroll(runner_home)
    captured = make_host(env)
    assert run_cli(["uninstall"], captured.host) == 0
    assert captured.stdout.getvalue() == "runner.uninstall service=absent cleaners=1 store=deleted identity=deleted\n"
    assert not runner_home.exists()
    assert fake_tools.calls == []


@pytest.mark.parametrize("euid", [0, 501])
def test_service_uninstall_as_root_removes_the_profile_wrapper(
    make_host: Callable[..., Any],
    env_for: Callable[..., dict[str, str]],
    runner_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    euid: int,
) -> None:
    """The py-spy wrapper and its sudoers rule (05-runner.md section 5.6) leave with the service, only as root."""
    calls: list[bool] = []

    def remove() -> bool:
        calls.append(True)
        return True

    monkeypatch.setattr(profiling_install, "remove", remove)
    env = env_for(runner_home)
    del env["PYTEST_CURRENT_TEST"]
    captured = make_host(env, geteuid=lambda: euid)
    assert run_cli(["service", "uninstall"], captured.host) == 0
    assert calls == ([True] if euid == 0 else [])


@pytest.mark.parametrize("damage", ["keys_only", "bad_mode", "garbage"])
def test_uninstall_removes_a_broken_identity(
    damage: str, make_host: Callable[..., Any], env_for: Callable[..., dict[str, str]], runner_home: Path
) -> None:
    write_keys(runner_home, generate_keys())
    key = runner_home / "keys" / "device.key"
    if damage == "bad_mode":
        os.chmod(key, 0o644)
    elif damage == "garbage":
        os.chmod(key, 0o600)
        key.write_text("garbage", encoding="utf-8")
    captured = make_host(env_for(runner_home))
    assert run_cli(["service", "uninstall"], captured.host) == 0
    assert run_cli(["uninstall"], captured.host) == 0
    assert not runner_home.exists()


def test_unexpected_exception_prints_only_its_type(
    area_package: Callable[[dict[str, str]], str], make_host: Callable[..., Any]
) -> None:
    pkg = area_package(
        {
            "greet/cli.py": (
                "def boom(args, ctx):\n    raise ValueError('password=hunter2')\n"
                "def register(subparsers):\n    subparsers.add_parser('boom').set_defaults(handler=boom)\n"
            )
        }
    )
    captured = make_host(package=pkg)
    assert run_cli(["boom"], captured.host) == 1
    assert captured.stderr.getvalue() == "runner.error code=internal name=ValueError\n"
    json_run = make_host(package=pkg)
    assert run_cli(["--json", "boom"], json_run.host) == 1
    assert json.loads(json_run.stdout.getvalue())["error"] == {"code": "internal", "name": "ValueError"}
