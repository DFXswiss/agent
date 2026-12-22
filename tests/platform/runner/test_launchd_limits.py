"""U-RUN-launchd-limits: the hard launchd limits of the platform's LaunchDaemons on a runner device (ADR-2020 section 6
L2 and L3, package ML-02).

2026-12-22: a production runner device's process IDs advanced by about 500 every 20 seconds while its directory service
stopped answering, and its macOS could no longer be logged into for 13 hours. Each daemon of the platform now names the
same soft and hard limits, so a runaway of the platform stops at its own account or process."""

from __future__ import annotations

import plistlib

import pytest

from agent_runner import files, launchd_limits
from agent_runner.store import pool


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"AGENT_RUNNER_STORE_CONNECTIONS": ""}, None),
        ({"AGENT_RUNNER_STORE_CONNECTIONS": "many"}, None),
        ({"AGENT_RUNNER_STORE_CONNECTIONS": "-5"}, None),
        ({"AGENT_RUNNER_STORE_CONNECTIONS": " 300 "}, 300),
    ],
)
def test_the_store_setting_of_a_plists_environment(env: dict[str, str], expected: int | None) -> None:
    assert launchd_limits.configured_connections(env) == expected


def test_the_counted_connections_are_the_default_pools_bound_or_a_larger_setting() -> None:
    default = files.plist_connections(16384)
    assert default == 112
    assert launchd_limits.connections(16384) == default
    assert launchd_limits.connections(16384, 50) == default  # a smaller pool needs no fewer
    assert launchd_limits.connections(16384, 900) == 900


def test_the_store_backends_beside_the_pool_are_the_stores_own() -> None:
    """`launchd_limits` does not import `store.pool` (psycopg); its count of the backends beside the pool is the
    pool's own (`server_connections`)."""
    assert launchd_limits.STORE_EXTRA_CONNECTIONS == pool.OUTSIDE_RESERVE + pool.SUPERUSER_RESERVE
    assert pool.server_connections(100) == 100 + launchd_limits.STORE_EXTRA_CONNECTIONS


def test_the_runners_process_need_counts_its_largest_build_out() -> None:
    # 16 GiB: 14 VMs of 2 GiB with their host share (`files.max_vms`), a pool of 112 connections
    assert files.max_vms(16384) == 14
    assert launchd_limits.runner_process_need(16384, 112) == 64 + 256 + (16 + 112 + 9) + 4 * 14 == 513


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
    assert launchd_limits.runner_process_limit(memory, pool_size) == dedicated
    assert launchd_limits.runner_process_limit(memory, pool_size, shared=True) == shared
    assert dedicated % launchd_limits.PROCESS_STEP == 0
    assert shared % launchd_limits.PROCESS_STEP == 0


def test_the_runners_process_limit_lies_above_its_need_below_the_ceiling() -> None:
    for memory in (4096, 16384, 32768, 65536, 98304):
        pool_size = files.plist_connections(memory)
        need = launchd_limits.runner_process_need(memory, pool_size)
        limit = launchd_limits.runner_process_limit(memory, pool_size)
        assert need * launchd_limits.PROCESS_FACTOR <= limit <= launchd_limits.PROCESS_CEILING


def test_the_runners_limits_are_soft_and_hard_alike() -> None:
    limits = launchd_limits.runner_limits(16384)
    expected = {"NumberOfProcesses": 1280, "NumberOfFiles": files.plist_limit(16384), "Core": 0}
    assert limits == {"SoftResourceLimits": expected, "HardResourceLimits": expected}
    assert limits["SoftResourceLimits"] is not limits["HardResourceLimits"]  # two dictionaries in the plist
    assert expected["NumberOfFiles"] == files.FLOOR
    big = launchd_limits.runner_limits(524288, 1000, shared=True)["HardResourceLimits"]
    assert big == {"NumberOfProcesses": 4096, "NumberOfFiles": files.limit_for(files.need(1000, 524288)), "Core": 0}
    assert big["NumberOfFiles"] == 34816  # 4 x (256 + 1000 + 16 x 464 VMs), rounded up to 1024


def test_the_runners_limits_without_a_memory_are_this_hosts() -> None:
    memory = files.host_mib()
    assert launchd_limits.runner_limits() == launchd_limits.runner_limits(memory)
    assert launchd_limits.runner_limits()["HardResourceLimits"]["NumberOfFiles"] == files.plist_limit()


def test_the_root_daemons_have_no_process_count() -> None:
    """The kernel exempts user ID 0 from `RLIMIT_NPROC`: a root daemon is bound by its open files and core files."""
    limits = {"NumberOfFiles": files.OPEN_MAX, "Core": 0}
    assert launchd_limits.root_daemon_limits() == {"SoftResourceLimits": limits, "HardResourceLimits": limits}


def test_the_ci_controllers_limits() -> None:
    limits = {"NumberOfProcesses": 128, "NumberOfFiles": 10240, "Core": 0}
    assert launchd_limits.ci_limits() == {"SoftResourceLimits": limits, "HardResourceLimits": limits}


def test_every_file_limit_covers_the_runners_need_and_every_count_is_a_number_launchd_takes() -> None:
    """Even if launchd wrote a daemon's hard limits into the system's maxima (as launchd.plist(5) says for a system
    daemon, module docstring), the runner's need still fits: every file limit is at least the runner's floor."""
    every = [
        launchd_limits.root_daemon_limits(),
        launchd_limits.ci_limits(),
        launchd_limits.runner_limits(16384),
        launchd_limits.runner_limits(16384, shared=True),
    ]
    for limits in every:
        hard = limits["HardResourceLimits"]
        assert hard["NumberOfFiles"] >= files.FLOOR >= files.need(files.plist_connections(524288), 524288)
        assert hard.get("NumberOfProcesses", launchd_limits.CI_PROCESSES) >= launchd_limits.CI_PROCESSES
        assert plistlib.loads(plistlib.dumps(limits)) == limits  # integers launchd reads
