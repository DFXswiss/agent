"""U-RUN-files (HOT-61, 05-runner.md section 1.1): the daemon's open-file limit is derived from what it may hold, raised
at start, logged, watched at 70 % and named when a task runs out of descriptors."""

from __future__ import annotations

import asyncio
import errno
import io
import os
import resource
from pathlib import Path
from typing import Any

import pytest

from agent_runner import files, registry
from agent_runner.metrics import tasks
from agent_runner.store.pool import host_mib, store_size
from agent_runner.vm.capacity import MEMORY_OVERCOMMIT, vm_footprint_mib


def test_the_need_counts_the_store_the_vms_and_a_base() -> None:
    assert files.max_vms(0) == 1
    assert files.need(118, 0) == 256 + 118 + 16
    assert MEMORY_OVERCOMMIT == 2  # the values below follow from it
    assert vm_footprint_mib(2048) == 2256
    assert files.max_vms(64 * 1024) == 58
    assert files.max_vms(512 * 1024) == 464


def test_the_numbers_of_the_night_of_the_finding() -> None:
    """HOT-61, 2026-12-02: a pool of 542 connections, up to 60 work VMs and 10 session VMs, 244 descriptors open shortly
    before the outage (118 store connections, 38 VMs). Need and limit leave a wide reserve over all of it."""
    needed = files.need(542, 512 * 1024)
    assert needed == 256 + 542 + 16 * 464 == 8222
    assert files.max_vms(512 * 1024) >= 60 + 10
    assert files.limit_for(needed) == 33792
    # measured: 244 descriptors with 118 store connections and 38 VMs - scaled to the full pool and 70 VMs
    measured = 244 + (542 - 118) + (70 - 38) * 3
    assert files.limit_for(needed) > 30 * measured
    assert files.limit_for(needed) * files.ALERT_SHARE > 20 * measured  # the 70 % alarm comes long before the end


@pytest.mark.parametrize(("needed", "limit"), [(1, 10240), (2560, 10240), (2561, 11264), (5000, 20480)])
def test_the_limit_is_four_times_the_need_at_least_10240_in_steps_of_1024(needed: int, limit: int) -> None:
    assert files.limit_for(needed) == limit


def test_the_plist_limit_follows_the_hosts_memory() -> None:
    assert files.plist_connections(512 * 1024) == 64 + 512 + 32
    assert files.plist_limit(64 * 1024) == 10240
    assert files.plist_limit(512 * 1024) == 33792
    assert files.plist_limit() >= files.FLOOR
    assert files.host_mib() == host_mib()


@pytest.mark.parametrize("memory", [0, 8 * 1024, 31 * 1024, 32 * 1024, 64 * 1024, 512 * 1024])
def test_the_plist_bound_is_never_below_the_daemons_pool(memory: int) -> None:
    """`files` does not import `store.pool` (psycopg stays out of the agent tool): its bound must keep up with the pool
    the daemon opens - with the daemon's real number of tasks - so the plist's limit is never below the daemon's."""
    tasks = len(registry.tasks())
    assert tasks <= files.TASK_ALLOWANCE
    assert files.plist_connections(memory) >= store_size(None, tasks, memory)
    assert files.plist_limit(memory) >= files.limit_for(files.need(store_size(None, tasks, memory), memory))


def test_the_memory_query_reports_0_when_the_system_does_not_say(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_name: str) -> int:
        raise ValueError("unknown")

    monkeypatch.setattr(os, "sysconf", refuse)
    assert files.host_mib() == 0


class Limits:
    """`resource.getrlimit`/`setrlimit` of RLIMIT_NOFILE; `refuse` lists the values the system refuses."""

    def __init__(self, soft: int, hard: int, refuse: tuple[int, ...] = ()) -> None:
        self.soft, self.hard, self.refuse = soft, hard, refuse
        self.calls: list[tuple[int, int]] = []

    def get(self, _which: int) -> tuple[int, int]:
        return self.soft, self.hard

    def set(self, _which: int, value: tuple[int, int]) -> None:
        self.calls.append(value)
        if value[0] in self.refuse:
            raise ValueError("not allowed")
        self.soft = value[0]


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> Any:
    def make(soft: int, hard: int, refuse: tuple[int, ...] = ()) -> Limits:
        found = Limits(soft, hard, refuse)
        monkeypatch.setattr(resource, "getrlimit", found.get)
        monkeypatch.setattr(resource, "setrlimit", found.set)
        return found

    return make


def test_the_soft_limit_is_raised_up_to_the_hard_limit(limits: Any) -> None:
    infinity = resource.RLIM_INFINITY
    found = limits(256, infinity)
    assert files.raise_limit(20480) == 20480
    assert found.calls == [(20480, infinity)]
    found = limits(256, 4096)
    assert files.raise_limit(20480) == 4096  # never above the hard limit
    found = limits(30000, infinity)
    assert files.raise_limit(20480) == 30000  # never lowered
    assert found.calls == []
    found = limits(infinity, infinity)
    assert files.raise_limit(20480) == infinity
    found = limits(20480, 20480)
    assert files.raise_limit(40960) == 20480  # the hard limit is reached already: nothing to set
    assert found.calls == []


def test_a_refused_limit_falls_back_to_open_max(limits: Any) -> None:
    found = limits(256, resource.RLIM_INFINITY, refuse=(20480,))
    assert files.raise_limit(20480) == files.OPEN_MAX
    assert [value for value, _ in found.calls] == [20480, files.OPEN_MAX]
    found = limits(256, resource.RLIM_INFINITY, refuse=(20480, files.OPEN_MAX))
    assert files.raise_limit(20480) == 256  # both refused: the limit stays


def test_the_start_raises_and_logs_the_limit(limits: Any) -> None:
    limits(256, resource.RLIM_INFINITY)
    log = io.StringIO()
    needed = files.need(100, 8192)
    assert files.start(100, log, memory_mib=8192) == (files.limit_for(needed), needed)
    assert log.getvalue() == f"runner.files limit=10240 need={needed} wanted=10240\n"
    limits(256, 300)
    log = io.StringIO()
    assert files.start(100, log, memory_mib=8192) == (300, needed)
    assert log.getvalue().splitlines()[1] == f"runner.alert open_files_limit_low limit=300 need={needed}"


def test_an_unlimited_soft_limit_raises_no_alarm_and_is_stored_as_a_number(limits: Any) -> None:
    limits(resource.RLIM_INFINITY, resource.RLIM_INFINITY)
    log = io.StringIO()
    needed = files.need(100, 8192)
    assert files.start(100, log, memory_mib=8192) == (files.UNLIMITED, needed)
    assert log.getvalue() == f"runner.files limit={files.UNLIMITED} need={needed} wanted=10240\n"


def test_the_start_uses_the_hosts_memory(limits: Any) -> None:
    limits(256, resource.RLIM_INFINITY)
    assert files.start(10, io.StringIO())[1] >= files.need(10, 0)


def test_open_descriptors_are_counted(tmp_path: Path) -> None:
    """The entries of the descriptor directory less the one the listing opens (a fixed directory here: the process's
    own count moves with threads and the garbage collector)."""
    for name in ("0", "1", "2", "3", "7"):
        (tmp_path / name).touch()
    assert files.count_open(str(tmp_path)) == 4
    real = files.count_open()
    assert real is not None
    assert real >= 3  # at least the standard streams
    assert files.count_open(str(tmp_path / "missing")) is None
    assert files.soft_limit() == resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def test_exhaustion_is_found_in_the_error_or_its_causes() -> None:
    assert files.exhausted(OSError(errno.EMFILE, "x")) == "EMFILE"
    assert files.exhausted(OSError(errno.ENFILE, "x")) == "ENFILE"
    assert files.exhausted(OSError(errno.ENOENT, "x")) is None
    assert files.exhausted(ValueError("x")) is None
    inner = OSError(errno.EMFILE, "x")
    outer = RuntimeError("context")
    outer.__context__ = inner
    assert files.exhausted(outer) == "EMFILE"
    deep: BaseException = OSError(errno.EMFILE, "x")
    for _ in range(10):
        wrapper = RuntimeError("layer")
        wrapper.__cause__ = deep
        deep = wrapper
    assert files.exhausted(deep) is None  # deeper than eight links is not searched


def test_the_alert_line_names_the_task_the_reason_and_the_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "count_open", lambda: 251)
    monkeypatch.setattr(files, "soft_limit", lambda: 256)
    assert files.alert_line("workvm", "EMFILE") == (
        "runner.alert open_files_exhausted task=workvm errno=EMFILE reason=too_many_open_files open=251 limit=256"
    )
    monkeypatch.setattr(files, "count_open", lambda: None)
    assert "reason=too_many_open_files_in_system open=unknown" in files.alert_line("workvm", "ENFILE")


def test_the_watch_warns_once_above_70_percent_and_again_after_falling_below_60() -> None:
    counts = iter([700, 701, 900, 650, 599, 701, None])
    log = io.StringIO()
    watch = files.Watch(log, count=lambda: next(counts), limit=lambda: 1000)
    for _ in range(7):
        watch.check()
    assert log.getvalue().splitlines() == [
        "runner.alert open_files_high open=701 limit=1000 percent=70",
        "runner.alert open_files_high open=701 limit=1000 percent=70",
    ]
    files.Watch(log, count=lambda: 5, limit=lambda: 0).check()  # no limit known: no alarm
    assert len(log.getvalue().splitlines()) == 2


class Context:
    def __init__(self) -> None:
        self.log = io.StringIO()
        self.stopping = asyncio.Event()


def test_the_task_files_watch_checks_until_the_daemon_stops() -> None:
    context = Context()
    seen: list[int] = []

    def count() -> int:
        seen.append(1)
        if len(seen) == 2:
            context.stopping.set()
        return 1

    asyncio.run(files.watch(context, check_s=0.0, count=count, limit=lambda: 10))
    assert len(seen) == 2
    assert ("files-watch", files.run) in [(spec.name, spec.run) for spec in tasks.TASKS]
    context = Context()
    context.stopping.set()
    asyncio.run(files.run(context))  # stops at once


def test_the_daemon_waits_with_no_select() -> None:
    """`select()` cannot take descriptors above 1023: no daemon code uses it."""
    root = Path(files.__file__).parent
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if "select.select" in (text := path.read_text(encoding="utf-8")) or "import select\n" in text
    ]
    assert offenders == []
    assert os.path.basename(files.FD_DIR) == "fd"
