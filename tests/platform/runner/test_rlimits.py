"""U-RUN-rlimits: each daemon of the platform on a runner device bounds itself at its start (ADR-2020 section 6 L2 and
L3, package ML-02).

2026-12-22: a production runner device's process IDs advanced by about 500 every 20 seconds while its directory service
stopped answering, and its macOS could no longer be logged into for 13 hours. The daemons now lower their own limits
with setrlimit(2), soft and hard alike, never through launchd's keys, which launchd.plist(5) documents as setting the
machine's `kern.maxfiles`, `kern.maxfilesperproc`, `kern.maxproc` and `kern.maxprocperuid` as well. The system calls are
a double here: a test process never lowers its own limits."""

from __future__ import annotations

import io
import resource

import pytest

from agent_runner import files, rlimits
from agent_runner.store import pool

INFINITY = resource.RLIM_INFINITY
NPROC, NOFILE, CORE = resource.RLIMIT_NPROC, resource.RLIMIT_NOFILE, resource.RLIMIT_CORE


class Limits:
    """`resource.getrlimit`/`setrlimit` per resource; `refuse` lists the (resource, value) pairs the system refuses."""

    def __init__(self, limits: dict[int, tuple[int, int]], refuse: frozenset[tuple[int, int]] = frozenset()) -> None:
        self.limits = dict(limits)
        self.refuse = refuse
        self.calls: list[tuple[int, tuple[int, int]]] = []

    def get(self, which: int) -> tuple[int, int]:
        return self.limits[which]

    def set(self, which: int, value: tuple[int, int]) -> None:
        self.calls.append((which, value))
        if (which, value[0]) in self.refuse:
            raise ValueError("not allowed")
        self.limits[which] = value


@pytest.fixture
def system(monkeypatch: pytest.MonkeyPatch) -> Limits:
    """A macOS daemon's start: launchd's soft limits below unlimited hard ones."""
    found = Limits({NPROC: (2666, 4000), NOFILE: (256, INFINITY), CORE: (0, INFINITY)})
    monkeypatch.setattr(resource, "getrlimit", found.get)
    monkeypatch.setattr(resource, "setrlimit", found.set)
    return found


def test_only_a_macos_daemon_bounds_itself() -> None:
    assert rlimits.active("darwin", {}) is True
    assert rlimits.active("linux", {}) is False  # the central executor's unit keeps its own `LimitNOFILE`
    assert rlimits.active("darwin", {"PYTEST_CURRENT_TEST": "x"}) is False
    assert rlimits.active() is False  # this test process


def test_bound_sets_soft_and_hard_alike_never_above_the_hard_limit(system: Limits) -> None:
    assert rlimits.bound(NOFILE, 10240) == 10240
    assert system.limits[NOFILE] == (10240, 10240)
    assert rlimits.bound(NPROC, 8192) == 4000  # never above the hard limit
    assert system.limits[NPROC] == (4000, 4000)
    assert rlimits.bound(NPROC, 1024) == 1024  # lowered
    assert system.limits[NPROC] == (1024, 1024)
    assert rlimits.bound(CORE, 0) == 0
    assert system.limits[CORE] == (0, 0)


def test_a_refused_value_lowers_to_the_soft_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A soft limit above the system's per-process maximum is refused: both become the current soft limit, which an
    unprivileged process may always set; when that is refused too, the limits stay."""
    found = Limits({NOFILE: (256, INFINITY)}, refuse=frozenset({(NOFILE, 10240)}))
    monkeypatch.setattr(resource, "getrlimit", found.get)
    monkeypatch.setattr(resource, "setrlimit", found.set)
    assert rlimits.bound(NOFILE, 10240) == 256
    assert found.calls == [(NOFILE, (10240, 10240)), (NOFILE, (256, 256))]
    found = Limits({NOFILE: (256, INFINITY)}, refuse=frozenset({(NOFILE, 10240), (NOFILE, 256)}))
    monkeypatch.setattr(resource, "getrlimit", found.get)
    monkeypatch.setattr(resource, "setrlimit", found.set)
    assert rlimits.bound(NOFILE, 10240) == INFINITY
    assert found.limits[NOFILE] == (256, INFINITY)


def test_unlimited_soft_limits_and_linuxs_minus_one_count_as_no_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unlimited soft limit gives no second value: a refused first one is tried once (and stays refused)."""
    found = Limits({NOFILE: (INFINITY, -1)}, refuse=frozenset({(NOFILE, 10240)}))
    monkeypatch.setattr(resource, "getrlimit", found.get)
    monkeypatch.setattr(resource, "setrlimit", found.set)
    assert rlimits.bound(NOFILE, 10240) == -1
    assert found.calls == [(NOFILE, (10240, 10240))]


def test_the_store_backends_beside_the_pool_are_the_stores_own() -> None:
    """`rlimits` does not import `store.pool` (psycopg); its count of the backends beside the pool is the pool's own."""
    assert rlimits.STORE_EXTRA_CONNECTIONS == pool.OUTSIDE_RESERVE + pool.SUPERUSER_RESERVE
    assert pool.server_connections(100) == 100 + rlimits.STORE_EXTRA_CONNECTIONS


def test_the_runners_process_need_counts_its_largest_build_out() -> None:
    # 16 GiB: 14 VMs of 2 GiB with their host share (`files.max_vms`), a pool of 112 connections
    assert files.max_vms(16384) == 14
    assert rlimits.runner_process_need(16384, 112) == 64 + 256 + (16 + 112 + 9) + 4 * 14 == 513


@pytest.mark.parametrize(
    ("memory", "dedicated", "shared"),
    [
        (8192, 1024, 3072),  # need 477: the floor; shared 954 + 2048 rounded up
        (16384, 1280, 3328),  # need 513: twice, rounded up to 256
        (65536, 1536, 3584),  # need 737
        (524288, 2048, 4096),  # need 2809: the ceilings win
    ],
)
def test_the_runners_process_limit(memory: int, dedicated: int, shared: int) -> None:
    pool_size = files.plist_connections(memory)
    assert rlimits.runner_process_limit(memory, pool_size) == dedicated
    assert rlimits.runner_process_limit(memory, pool_size, shared=True) == shared


def test_the_runners_process_limit_lies_above_its_need_below_the_ceiling() -> None:
    for memory in (4096, 16384, 32768, 65536, 98304):
        pool_size = files.plist_connections(memory)
        need = rlimits.runner_process_need(memory, pool_size)
        assert need * rlimits.PROCESS_FACTOR <= rlimits.runner_process_limit(memory, pool_size)
        assert rlimits.runner_process_limit(memory, pool_size) <= rlimits.PROCESS_CEILING


def test_the_runner_bounds_its_account_its_files_and_its_cores(system: Limits) -> None:
    log = io.StringIO()
    found = rlimits.bound_runner(112, 10240, log.write, memory_mib=16384, enabled=True)
    assert found == {"processes": 1280, "files": 10240, "core": 0}
    assert system.limits == {NPROC: (1280, 1280), NOFILE: (10240, 10240), CORE: (0, 0)}
    assert log.getvalue() == "runner.limits processes=1280 files=10240 core=0\n"


def test_an_own_devices_runner_counts_the_owners_session(system: Limits, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "host_mib", lambda: 16384)  # this host's memory when none is named
    found = rlimits.bound_runner(112, 10240, io.StringIO().write, shared=True, enabled=True)
    assert found == {"processes": 3328, "files": 10240, "core": 0}


def test_a_process_that_does_not_bound_itself_changes_nothing(system: Limits) -> None:
    log = io.StringIO()
    assert rlimits.bound_runner(112, 10240, log.write, enabled=False) is None
    assert rlimits.bound_runner(112, 10240, log.write) is None  # a test process (`active`)
    assert rlimits.bound_root(enabled=False) is None
    assert rlimits.bound_root() is None
    assert rlimits.bound_ci(log.write, enabled=False) is None
    assert rlimits.bound_ci(log.write) is None
    assert (system.calls, log.getvalue()) == ([], "")


def test_a_root_daemon_bounds_its_files_and_cores_never_its_processes(system: Limits) -> None:
    """The kernel exempts user ID 0 from `RLIMIT_NPROC`: a root daemon is bound by its open files and core files."""
    assert rlimits.bound_root(enabled=True) == {"files": 10240, "core": 0}
    assert [which for which, _ in system.calls] == [NOFILE, CORE]
    assert system.limits[NPROC] == (2666, 4000)


def test_the_ci_controller_bounds_its_account_its_files_and_its_cores(system: Limits) -> None:
    lines: list[str] = []
    assert rlimits.bound_ci(lines.append, enabled=True) == {"processes": 128, "files": 10240, "core": 0}
    assert lines == ["ci.limits processes=128 files=10240 core=0"]
    assert system.limits == {NPROC: (128, 128), NOFILE: (10240, 10240), CORE: (0, 0)}


def test_the_shell_lines_of_a_root_script() -> None:
    assert rlimits.shell_limits() == 'ulimit -c 0\nulimit -n 10240 2>/dev/null || ulimit -n "$(ulimit -S -n)"\n'
    assert rlimits.shell_limits(64).startswith("ulimit -c 0\nulimit -n 64 ")
