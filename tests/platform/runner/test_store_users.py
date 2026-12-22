"""U-RUN-store (05-runner.md section 1.4): the users of the runner's cluster and the daemon's watch.

Right after an installation the maintenance run asks `agent-runner status` while the daemon starts: the command found
the cluster stopped, started it, and stopped it again when it was done - under the daemon, which then ran without its
database (PostgreSQL logged a "fast shutdown request"). A command now stops a cluster it started only when nobody else
uses it (`store_user`, `stop_if_unused`), and the daemon starts a cluster that is gone again (`store-watch`)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_cli import pg
from agent_runner import registry
from agent_runner.errors import RunnerError
from agent_runner.spawner import SpawnRefused
from agent_runner.store import cluster, tasks
from agent_runner.store.cluster import (
    ClusterTools,
    cluster_running,
    device_tools,
    lock_path,
    stop_if_unused,
    store_owner,
    store_user,
)
from agent_runner.store.migrate import migrate
from agent_runner.vm import cli as vm_cli


@pytest.fixture
def store_dsn(runner_dsn: str) -> str:
    """A migrated runner store."""
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn


def _tools(stops: list[Path], *, running: Any = None, ensure: Any = None, dsn: str = "") -> ClusterTools:
    """Tools of a shared server, or with `running` those of the device's own cluster (watched)."""
    return ClusterTools(
        ensure=ensure or (lambda _path: "postgresql://unused"),
        stop=stops.append,
        create_database=lambda _admin, _name: dsn,
        exists=lambda _path: True,
        own_server=running is not None,
        running=running or (lambda _path: True),
    )


def test_a_command_never_stops_the_cluster_the_daemon_uses(tmp_path: Path, store_dsn: str) -> None:
    stops: list[Path] = []
    config = type("Config", (), {"pg_dir": tmp_path / "pg"})()
    ctx = type("Ctx", (), {"host": type("Host", (), {"cluster": _tools(stops, dsn=store_dsn)})()})()
    # the daemon starts while the command runs and becomes a user of the cluster
    with contextlib.ExitStack() as daemon:
        with vm_cli.store(config, ctx, running=lambda _path: False) as dsn:
            assert dsn == store_dsn
            daemon.enter_context(store_user(config.pg_dir))
        assert stops == []
    # alone, the command stops the cluster it started, as before
    with vm_cli.store(config, ctx, running=lambda _path: False):
        pass
    assert stops == [config.pg_dir]
    # a cluster that ran before the command is never stopped by it
    with vm_cli.store(config, ctx, running=lambda _path: True):
        pass
    assert stops == [config.pg_dir]
    assert lock_path(config.pg_dir) == tmp_path / "store.lock"
    assert lock_path(config.pg_dir).stat().st_mode & 0o777 == 0o600


def test_stop_if_unused_backs_off_while_another_user_holds_the_cluster(tmp_path: Path) -> None:
    stops: list[Path] = []
    pg_dir = tmp_path / "home" / "pg"  # the home is created when missing
    with store_user(pg_dir):
        assert stop_if_unused(pg_dir, _tools(stops)) is False
    assert stop_if_unused(pg_dir, _tools(stops)) is True
    assert stops == [pg_dir]


def test_the_daemon_restarts_and_starts_its_cluster_only_alone(tmp_path: Path) -> None:
    """HOT-61's restart of an inherited cluster (and the restarts for files and connections) stopped a cluster a
    `status` beside the starting daemon used - fault 4 from the other side. The daemon now waits for that command,
    holds the lock alone while it restarts and starts the cluster, and is a shared user afterwards."""
    pg_dir = tmp_path / "pg"
    stops: list[Path] = []
    events: list[str] = []
    shared = threading.Event()
    done = threading.Event()

    def daemon() -> None:
        with store_owner(pg_dir, lambda: events.append("waiting")) as share:
            events.append("alone")
            events.append(f"command_stops={stop_if_unused(pg_dir, _tools(stops))}")
            share()
            shared.set()
            done.wait(5)

    with store_user(pg_dir):  # the command uses the cluster when the daemon starts
        thread = threading.Thread(target=daemon)
        thread.start()
        deadline = time.monotonic() + 5
        while events != ["waiting"] and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
        assert events == ["waiting"]  # nothing restarted under the command
    assert shared.wait(5)
    assert events == ["waiting", "alone", "command_stops=False"]
    with store_user(pg_dir):  # shared now: other users come in at once
        pass
    assert stop_if_unused(pg_dir, _tools(stops)) is False
    done.set()
    thread.join(5)
    assert stop_if_unused(pg_dir, _tools(stops)) is True
    assert stops == [pg_dir]
    # alone from the start: no wait
    with store_owner(pg_dir, lambda: events.append("waited again")) as share:
        share()
    assert "waited again" not in events


def test_an_owner_without_a_waiting_callback_waits_for_the_user_as_well(tmp_path: Path) -> None:
    pg_dir = tmp_path / "pg"
    alone = threading.Event()

    def daemon() -> None:
        with store_owner(pg_dir):
            alone.set()

    with store_user(pg_dir):
        thread = threading.Thread(target=daemon)
        thread.start()
        assert not alone.wait(0.2)  # the command still uses the cluster
    assert alone.wait(5)
    thread.join(5)


def test_an_unusable_lock_is_store_unavailable(tmp_path: Path) -> None:
    (tmp_path / "store.lock").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RunnerError) as caught, store_user(tmp_path / "pg"):
        pass
    assert caught.value.code == "store_unavailable"
    with pytest.raises(RunnerError) as caught, store_owner(tmp_path / "pg"):
        pass
    assert caught.value.code == "store_unavailable"


class Context:
    def __init__(self, tmp_path: Path, tools: ClusterTools) -> None:
        self.host = type("Host", (), {"cluster": tools})()
        self.config = type("Config", (), {"pg_dir": tmp_path / "pg"})()
        self.log = io.StringIO()
        self.stopping = asyncio.Event()
        self.checked = 0

        async def check() -> None:
            self.checked += 1

        self.pool = type("Pool", (), {"check": staticmethod(check)})()


def test_the_daemon_starts_a_cluster_that_is_gone_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    alive = {"value": True}
    started: list[Path] = []

    def start(pg_dir: Path, _tools: Any) -> str:
        started.append(pg_dir)
        alive["value"] = True
        return "dsn"

    monkeypatch.setattr(tasks, "start_store", start)
    context = Context(tmp_path, _tools([], running=lambda _path: alive["value"]))

    async def run() -> list[str]:
        found = [await tasks.check_once(context)]
        alive["value"] = False  # stopped from outside
        found.append(await tasks.check_once(context))
        found.append(await tasks.check_once(context))
        return found

    assert asyncio.run(run()) == ["running", "restarted", "running"]
    assert started == [tmp_path / "pg"]
    assert context.checked == 1
    assert "runner.store restarted" in context.log.getvalue()


def test_a_failed_restart_is_tried_again_and_a_probe_error_counts_as_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_pg_dir: Path, _tools: Any) -> str:
        raise RunnerError("store_unavailable")

    def broken(_path: Path) -> bool:
        raise OSError("gone")

    monkeypatch.setattr(tasks, "start_store", refuse)
    context = Context(tmp_path, _tools([], running=broken))
    assert asyncio.run(tasks.check_once(context)) == "restart_failed"
    assert "runner.store restart_failed code=store_unavailable" in context.log.getvalue()


def test_a_refused_probe_restarts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A probe whose `pg_ctl status` the starter refused gave no answer: the round restarts nothing, and the refusal is
    logged once per reason until the probe answers again."""
    started: list[Path] = []
    answers: list[Any] = [
        SpawnRefused("stdio_closed"),
        SpawnRefused("stdio_closed"),
        SpawnRefused("descriptors_unreadable"),
        True,
        SpawnRefused("stdio_closed"),
    ]

    def start(pg_dir: Path, _tools: Any) -> str:
        started.append(pg_dir)
        return "dsn"

    def probe(_path: Path) -> bool:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return bool(answer)

    monkeypatch.setattr(tasks, "start_store", start)
    context = Context(tmp_path, _tools([], running=probe))

    async def run() -> list[str]:
        return [await tasks.check_once(context) for _ in range(5)]

    assert asyncio.run(run()) == ["unknown", "unknown", "unknown", "running", "unknown"]
    assert (started, context.checked) == ([], 0)
    assert context.log.getvalue() == (
        "runner.store probe_refused reason=stdio_closed\n"
        "runner.store probe_refused reason=descriptors_unreadable\n"
        "runner.store probe_refused reason=stdio_closed\n"
    )


def test_a_probe_that_hangs_ends_at_its_time_limit_and_restarts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-22: `pg_ctl` of a production runner device hung for minutes in a user lookup of a stalled directory
    service. `pg_ctl status` now ends at `STATUS_TIMEOUT` (red before: no time limit, the call below waited for the
    hanging program), and the watch reads it as no answer: nothing is restarted, the line is logged once."""
    data = tmp_path / "pg"
    (data / "data").mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    pg_ctl = bindir / "pg_ctl"
    pg_ctl.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    pg_ctl.chmod(0o755)
    monkeypatch.setattr(pg, "cluster_exists", lambda _path: True)
    monkeypatch.setattr(pg, "_bin", lambda name: str(bindir / name))
    monkeypatch.setattr(cluster, "STATUS_TIMEOUT", 0.3)
    with pytest.raises(cluster.StatusTimeout):
        cluster_running(data)
    started: list[Path] = []

    def start(pg_dir: Path, _tools: Any) -> str:
        started.append(pg_dir)
        return "dsn"

    monkeypatch.setattr(tasks, "start_store", start)
    context = Context(tmp_path, _tools([], running=cluster_running))

    async def run() -> list[str]:
        return [await tasks.check_once(context) for _ in range(2)]

    assert asyncio.run(run()) == ["unknown", "unknown"]
    assert (started, context.checked) == ([], 0)
    assert context.log.getvalue() == "runner.store probe_refused reason=timeout\n"
    with pytest.raises(RunnerError) as caught:  # at the daemon's start: visible, never a hang
        cluster.restart_inherited(data, _tools([], running=cluster_running))
    assert caught.value.code == "store_unavailable"


def test_a_restart_with_a_pool_without_check_or_a_check_that_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pool's replacement of broken connections is optional and never fails the round."""
    monkeypatch.setattr(tasks, "start_store", lambda _pg_dir, _tools: "dsn")
    context = Context(tmp_path, _tools([], running=lambda _path: False))
    context.pool = object()
    assert asyncio.run(tasks.check_once(context)) == "restarted"

    async def failing() -> None:
        raise RuntimeError("pool")

    context.pool = type("Pool", (), {"check": staticmethod(failing)})()
    assert asyncio.run(tasks.check_once(context)) == "restarted"
    assert context.log.getvalue() == "runner.store restarted\nrunner.store restarted\n"


def test_the_watch_runs_until_the_daemon_stops_and_tools_without_a_probe_watch_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "WATCH_S", 0.01)
    rounds: list[int] = []

    def alive(_path: Path) -> bool:
        rounds.append(1)
        return True

    context = Context(tmp_path, _tools([], running=alive))

    async def run() -> None:
        asyncio.get_running_loop().call_later(0.1, context.stopping.set)
        await tasks.run_watch(context)

    asyncio.run(run())
    assert len(rounds) >= 2
    quiet = Context(tmp_path, _tools([]))
    asyncio.run(tasks.run_watch(quiet))  # returns at once
    assert asyncio.run(tasks.check_once(quiet)) == "unwatched"
    assert "store-watch" in [spec.name for spec in registry.tasks()]
    assert device_tools().running is cluster_running  # `pg_ctl status` through posix_spawn (test_spawner_call_sites)
    assert device_tools().own_server is True
