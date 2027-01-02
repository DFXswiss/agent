"""Shared fixtures of the runner suites (ADR-027 section 6; owner RUN-01).

PostgreSQL is real: `AGENT_RUNNER_TEST_PG` names an admin DSN of a running server, otherwise one ephemeral cluster
is created per session with `initdb` (pattern of the legacy `tests/conftest.py`). Every test that asks for
`runner_dsn` gets its own empty database `t_run_<hex>`, dropped afterwards, and with `migrated_dsn` its own migrated
store (a copy, `storecopy`). A test may start a cluster of its own, also
where the suite runs as root (`_cluster_programs`).

External tools are injected (07-testing.md section 1): `fake_tools` records argv lists and answers from a script,
`fake_clock` is a monotonic clock that only moves when the code under test sleeps, `make_host` builds a `Host`
with all of them and a valid environment.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import os
import pwd
import shlex
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_cli.pg import PgError, _bin, create_database, drop_database, ensure_cluster, stop_cluster
from agent_runner import taskkeys
from agent_runner.contexts import involvement, offload
from agent_runner.encoding import b64u_encode
from agent_runner.github import review_records
from agent_runner.host import Account, Host
from agent_runner.model import ordered
from agent_runner.quota import claims
from agent_runner.sync import outbox as runner_outbox
from agent_runner.terminal import attached
from agent_runner.vm import capacity as vm_capacity
from tests.platform import timing_guard
from tests.platform.contracts.audit_rows import audit_refusal
from tests.platform.runner import storecopy

TEST_PG_ENV = "AGENT_RUNNER_TEST_PG"
# A syntactically valid Ed25519 public key (32 bytes, b64u); public test data, not a secret.
ROOT_KEY = b64u_encode(bytes(range(32)))


@pytest.fixture(autouse=True)
def _host_memory_unmeasured(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner's tests do not read the memory of the machine they run on (`vm_stat`, ADR-364): without the probe the
    capacity counts the promise, so every test sees the same host; a test that measures passes its own reading."""
    monkeypatch.setattr(vm_capacity, "VM_STAT", "/nonexistent/vm_stat")
    monkeypatch.setattr(vm_capacity, "HELD", vm_capacity.HeldReading())


@pytest.fixture(autouse=True)
def _no_wait_for_the_next_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start whose ordered access the runner's own check refused takes the hub's next order for `ordered.NEXT_S`,
    looking every `ordered.POLL_S` (ADR-818 section 5). No hub answers in a test, so that time is nothing but lost -
    and with a clock that only moves when the code sleeps it would never end. A test of it sets the times itself."""
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)
    monkeypatch.setattr(ordered, "POLL_S", 0.0)


@pytest.fixture(autouse=True)
def _elected_at_an_older_hub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Towards a hub without `subscriptions.renewal_claims` a device renews a subscription login only while the state it
    reads right before names it (`quota.claims`). The suites give a poller its state by hand, so that hub names the
    device here; `quota/test_passing_renewal_failures.py` sets the real reading."""

    async def named(_context: Any, _owner: str) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(claims, "named_now", named)


@pytest.fixture(autouse=True)
def _task_keys(tmp_path_factory: pytest.TempPathFactory) -> Iterator[taskkeys.TaskKeys]:
    """The task keys of the test (`agent_runner.taskkeys`, ADR-776 section 2a), in a directory of its own, as the daemon
    installs those of its home."""
    keys = taskkeys.TaskKeys(tmp_path_factory.mktemp("taskkeys") / "keys" / "tasks")
    taskkeys.install(keys)
    yield keys
    taskkeys.install(None)


@pytest.fixture(autouse=True)
def _archive_workers() -> Iterator[None]:
    """The worker processes of the archive check (`contexts.offload`, HOT-40) end with the test that started them."""
    yield
    offload.shutdown()


CLUSTER_ACCOUNT = "nobody"
"""The account PostgreSQL's programs run as where the suite runs as root (`_cluster_programs`)."""


@pytest.fixture(scope="session", autouse=True)
def _cluster_programs(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """`initdb` and `pg_ctl` for a suite that runs as root (the test VM of `test.run`): both refuse root, so a test
    that starts a cluster of its own finds them (`AGENT_PG_BIN`) as programs that start the real ones as
    `CLUSTER_ACCOUNT`. The files stay below root's private `tmp_path` and those the runner writes stay root's, so the
    account keeps the one capability to reach them (`CAP_DAC_OVERRIDE`). Without root nothing changes; without an
    installed PostgreSQL a test that needs one still fails with its own message."""
    if sys.platform == "darwin" or os.geteuid() != 0:  # macOS has no `setpriv`; no suite runs as root there
        yield
        return
    account = pwd.getpwnam(CLUSTER_ACCOUNT)
    become = (
        f"setpriv --reuid={account.pw_uid} --regid={account.pw_gid} --clear-groups"
        " --inh-caps=+dac_override --ambient-caps=+dac_override"
    )
    programs = tmp_path_factory.mktemp("pg-bin")
    with pytest.MonkeyPatch.context() as patch:
        with contextlib.suppress(PgError):
            for name in ("initdb", "pg_ctl"):
                program = programs / name
                program.write_text(f'#!/bin/sh\nexec {become} -- {shlex.quote(_bin(name))} "$@"\n', encoding="utf-8")
                program.chmod(0o755)
            patch.setenv("AGENT_PG_BIN", str(programs))
        yield


@contextlib.contextmanager
def own_cluster(data: Path, *, measuring: bool) -> Iterator[str]:
    """Admin DSN of a cluster in `data` that ends with the block. Its `fsync` and `full_page_writes` are off, as in the
    throwaway servers of the CI (`scripts/ci_postgres_throwaway.sql`), except in a `measuring` run of the response
    times, whose times contain the waits for the disk as in production."""
    dsn = ensure_cluster(data)
    try:
        if not measuring:
            with psycopg.connect(dsn, autocommit=True) as admin:
                admin.execute("ALTER SYSTEM SET fsync = off")
                admin.execute("ALTER SYSTEM SET full_page_writes = off")
                admin.execute("SELECT pg_catalog.pg_reload_conf()")
        yield dsn
    finally:
        stop_cluster(data)


@contextlib.contextmanager
def pg_admin(config: pytest.Config, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Admin DSN of the test PostgreSQL server: the one `TEST_PG_ENV` names, else a cluster of this run's own, set up
    for what the run of `config` is (`own_cluster`)."""
    configured = os.environ.get(TEST_PG_ENV)
    if configured:
        yield configured
        return
    with own_cluster(tmp_path_factory.mktemp("runner-pg"), measuring=timing_guard.measuring(config)) as dsn:
        yield dsn


@pytest.fixture(scope="session")
def runner_pg_admin(pytestconfig: pytest.Config, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Admin DSN of the test PostgreSQL server of this session (`pg_admin`)."""
    with pg_admin(pytestconfig, tmp_path_factory) as dsn:
        yield dsn


@pytest.fixture
def runner_dsn(runner_pg_admin: str) -> Iterator[str]:
    """DSN of a fresh, empty database for one test."""
    name = "t_run_" + uuid.uuid4().hex[:12]
    dsn = create_database(runner_pg_admin, name)
    yield dsn
    drop_database(runner_pg_admin, name)


@pytest.fixture(scope="session")
def runner_template(runner_pg_admin: str) -> Iterator[str]:
    """The migrated store of this test process that `migrated_dsn` copies (`storecopy.store_template`)."""
    with storecopy.store_template(runner_pg_admin) as name:
        yield name


@pytest.fixture
def migrated_dsn(runner_pg_admin: str, runner_template: str) -> Iterator[str]:
    """DSN of a migrated store for one test: a database of its own, as `migrate` leaves that of `runner_dsn`."""
    with storecopy.store_copy(runner_pg_admin, runner_template) as dsn:
        yield dsn


@pytest.fixture
def runner_home(tmp_path: Path) -> Path:
    """A not yet existing runner home below a private temporary directory."""
    base = tmp_path / "rh"
    base.mkdir(mode=0o700)
    return base / "home"


def runner_env(home: Path, **extra: str) -> dict[str, str]:
    """A valid environment for the daemon commands (test mode, loopback hub)."""
    env = {
        "AGENT_RUNNER_HOME": str(home),
        "AGENT_RUNNER_HUB_URL": "http://127.0.0.1:9",
        "AGENT_RUNNER_PLATFORM_ROOT_KEY": ROOT_KEY,
        "AGENT_RUNNER_TEST_MODE": "1",
        "PYTEST_CURRENT_TEST": "runner",
        "PATH": "/usr/bin:/bin",
    }
    env.update(extra)
    return env


@dataclass
class FakeTools:
    """Records every tool call; `answers[tool]` is a list of (returncode, stdout, stderr), consumed in order."""

    calls: list[tuple[str, list[str]]] = field(default_factory=list)
    answers: dict[str, list[tuple[int, str, str]]] = field(default_factory=dict)
    chowns: list[tuple[Path, int, int]] = field(default_factory=list)

    def chown(self, path: Path, uid: int, gid: int) -> None:
        self.chowns.append((path, uid, gid))

    def runner(self, name: str) -> Callable[[Sequence[str]], subprocess.CompletedProcess[str]]:
        def call(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            self.calls.append((name, list(argv)))
            queue = self.answers.get(name) or [(0, "", "")]
            code, out, err = queue.pop(0) if len(queue) > 1 else queue[0]
            return subprocess.CompletedProcess([name, *argv], code, out, err)

        return call


@pytest.fixture
def fake_tools() -> FakeTools:
    return FakeTools()


@dataclass
class FakeClock:
    """Monotonic test clock; `sleep` advances it and yields to the event loop."""

    now: float = 1000.0
    sleeps: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@dataclass
class Captured:
    host: Host
    stdout: io.StringIO
    stderr: io.StringIO


@pytest.fixture
def make_host(fake_tools: FakeTools, fake_clock: FakeClock, tmp_path: Path) -> Callable[..., Captured]:
    """Factory of a fully injected `Host`; keyword arguments override fields."""

    def build(env: dict[str, str] | None = None, **overrides: object) -> Captured:
        out, err = io.StringIO(), io.StringIO()
        fields: dict[str, object] = {
            "env": env if env is not None else {},
            "platform": "darwin",
            "stdout": out,
            "stderr": err,
            "launchctl": fake_tools.runner("launchctl"),
            "limactl": fake_tools.runner("limactl"),
            "tmux": fake_tools.runner("tmux"),
            "ssh": fake_tools.runner("ssh"),
            "launch_daemons_dir": tmp_path / "LaunchDaemons",
            "clock": fake_clock,
            "sleep": fake_clock.sleep,
            "install_signals": False,
            "user": lambda: "runner",
            "program": lambda: [sys.executable, "-m", "agent_runner", "run"],
            "cli": lambda: [sys.executable, "-m", "agent_runner"],
            "sudo": fake_tools.runner("sudo"),
            "geteuid": lambda: 501,
            "account": lambda name: (
                None if name == "ghost" else Account(uid=501, gid=20, home=tmp_path / "users" / name)
            ),
            "chown": fake_tools.chown,
        }
        fields.update(overrides)
        return Captured(host=Host(**fields), stdout=out, stderr=err)  # type: ignore[arg-type]

    return build


@pytest.fixture
def area_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, str]], str]:
    """Create an importable test root package with area sub-packages; returns its name.

    The argument maps `<area>/<module>.py` to source text; every area directory gets an `__init__.py`.
    """
    counter = iter(range(1_000_000))

    def make(files: dict[str, str]) -> str:
        name = f"runner_test_pkg_{uuid.uuid4().hex[:8]}_{next(counter)}"
        root = tmp_path / "pkgs" / name
        root.mkdir(parents=True)
        (root / "__init__.py").write_text("", encoding="utf-8")
        for relative, text in files.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            init = path.parent / "__init__.py"
            if not init.exists():
                init.write_text("", encoding="utf-8")
            path.write_text(text, encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path / "pkgs"))
        return name

    return make


@pytest.fixture(autouse=True)
def audit_rows_the_hub_stores(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every audit body the runner enqueues in a test is one the hub stores as it is (HOT-41): its outbox model and
    the audit chain's row check with the plaintext guard (`tests.platform.contracts.audit_rows`). A refusal is
    collected and fails the test at its end, also when the code under test swallowed an error of the enqueue."""
    refused: list[str] = []
    checked = runner_outbox.check_item

    def check(item_kind: str, body: object) -> dict[str, Any]:
        found = checked(item_kind, body)
        if item_kind == "audit":
            reason = audit_refusal(found)
            if reason is not None:
                refused.append(f"{found.get('action')}: {reason} (detail keys {sorted(found.get('detail') or {})})")
        return found

    monkeypatch.setattr(runner_outbox, "check_item", check)
    yield
    assert refused == [], f"the runner enqueued audit rows the hub refuses: {refused}"


@pytest.fixture
def env_for() -> Callable[..., dict[str, str]]:
    """`env_for(home, **extra)`: a valid daemon environment (see `runner_env`)."""
    return runner_env


@pytest.fixture
def root_key() -> str:
    return ROOT_KEY


@pytest.fixture
def no_fork(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every process start of the test must go through `posix_spawn` (`agent_runner.spawner`): `os.fork` and the
    fork-and-exec of `subprocess` fail with `AssertionError("fork")`, and the returned list names the program of every
    `os.posix_spawn` in order."""
    started: list[str] = []
    real = os.posix_spawn

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("fork")

    def spy(path: Any, argv: Any, env: Any, **kwargs: Any) -> int:
        started.append(os.fsdecode(path))
        return real(path, argv, env, **kwargs)

    monkeypatch.setattr(subprocess, "_fork_exec", refuse)
    monkeypatch.setattr(os, "fork", refuse)
    monkeypatch.setattr(os, "posix_spawn", spy)
    return started


@pytest.fixture(autouse=True)
def _records_switch_off() -> Iterator[None]:
    """`agent_runner.github.review_records.PUBLISHED` is process state: every test starts as after a device state of a
    hub with `records_decide` off (the comments decide), and a test of the records sets the switch itself."""
    review_records.PUBLISHED[0] = False
    yield
    review_records.PUBLISHED[0] = False


@pytest.fixture(autouse=True)
def _no_core_list_read() -> Iterator[None]:
    """`agent_runner.contexts.involvement.LAST_CORE` is process state: every test starts as a process that has read no
    list of the hub yet, so a succeeded push names no `written` unless the test reads the list itself."""
    involvement.LAST_CORE.clear()
    involvement.CORE_FAILED.clear()
    yield
    involvement.LAST_CORE.clear()
    involvement.CORE_FAILED.clear()


@pytest.fixture(autouse=True)
def _no_terminal_left_attached() -> Iterator[None]:
    """`agent_runner.terminal.attached` is process state: every test starts and ends without an attached terminal."""
    attached.clear()
    yield
    attached.clear()
