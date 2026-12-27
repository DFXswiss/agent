"""U-RUN-pool `agent-runner pool status` (05-runner.md sections 1.2, 3.2, 3.4) end to end through `run_cli`: a
stand-in `limactl` on `PATH`, the store a real PostgreSQL database behind injected cluster tools."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.cli import run_cli
from agent_runner.store.cluster import ClusterTools
from agent_runner.vm import capacity, cli_pool
from tests.platform.runner import decided

from .conftest import STATE_ENV, FakeLimactl, install_binary

PREFIX = "wp-cli-"


@pytest.fixture
def status(
    make_host: Callable[..., Any], store_dsn: str, runner_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:
    # 64 GiB: the host's base need is 4 GiB (ADR-075 addendum 4), 60 GiB hold 7 VMs of 8 GiB plus their host share
    monkeypatch.setattr(capacity, "physical_memory_mib", lambda: 32768 + 4 * 8192)
    fake = FakeLimactl(lima_dir=tmp_path / "lima")
    state = tmp_path / "limactl.json"
    install_binary(tmp_path / "bin")
    exists = {"value": True}

    def call(*extra: str, **env: str) -> tuple[int, str, str]:
        fake.save(state)
        tools = ClusterTools(
            ensure=lambda path: "postgresql://unused",
            stop=lambda path: None,
            create_database=lambda admin, name: store_dsn,
            exists=lambda path: exists["value"],
        )
        values = {
            "AGENT_RUNNER_HOME": str(runner_home),
            "AGENT_RUNNER_VM_PREFIX": PREFIX,
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
            STATE_ENV: str(state),
            **env,
        }
        captured = make_host(values, cluster=tools)
        code = run_cli(["pool", "status", *extra], captured.host)
        return code, captured.stdout.getvalue(), captured.stderr.getvalue()

    call.fake = fake  # type: ignore[attr-defined]
    call.exists = exists  # type: ignore[attr-defined]
    call.dsn = store_dsn  # type: ignore[attr-defined]
    return call


def sql(dsn: str, query: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(query)


def test_status_without_store(status: Any) -> None:
    status.exists["value"] = False
    code, out, err = status()
    assert (code, err) == (0, "")
    # no store, so no daemon applied the hub's switch yet (ADR-1824): nothing is kept and nothing filled
    assert out.splitlines() == [
        "runner.pool size=0 ready=0 golden=none refill=held warm=unknown",
        "runner.capacity budget_mib=61440 used_mib=0 slots_total=7 slots_free=7 pool_ready=0 capacity_low=no",
    ]


@pytest.mark.parametrize("left_over", ["0", "4"])
def test_status_ignores_a_left_over_pool_setting(status: Any, left_over: str) -> None:
    """ADR-009 addendum: an old AGENT_RUNNER_POOL_SIZE is no config_invalid and does not change the size of 1."""
    sql(status.dsn, "INSERT INTO runner.sync_state (key, value) VALUES ('warm_pool', 'on')")
    code, out, err = status(AGENT_RUNNER_POOL_SIZE=left_over)
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "runner.pool size=1 ready=0 golden=none refill=no_golden warm=on"


def test_status_while_a_test_holds_the_pool_empty(status: Any) -> None:
    """The hub's `pool.session` 0 holds the pool empty (ADR-820; formerly `TEST_POOL_EMPTY` of the device)."""
    status.exists["value"] = False
    decided.install({"pool.session": 0})
    code, out, err = status(AGENT_RUNNER_TEST_MODE="1")
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "runner.pool size=0 ready=0 golden=none refill=disabled warm=unknown"


def test_status_before_the_hubs_first_decisions(status: Any) -> None:
    """Before the daemon kept the hub's first decisions (ADR-820) the command still answers, as `doctor status`: it
    names the missing decision, keeps no pool and counts no slots in a size of the device's own; no hub is asked."""
    decided.install(base=None)  # no first device state: the autouse fixture's decisions are dropped for this test
    status.exists["value"] = False
    code, out, err = status()
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "runner.pool.decisions missing=decisions",
        "runner.pool size=0 ready=0 golden=none refill=disabled warm=unknown",
        "runner.capacity budget_mib=61440 used_mib=0 slots_total=unknown slots_free=unknown pool_ready=0"
        " capacity_low=no",
    ]


def test_status_while_the_hubs_switch_is_off(status: Any) -> None:
    """ADR-1824: the daemon applied the switch `warm_vm_pool` off; the device keeps no warm VM and fills none."""
    sql(status.dsn, "INSERT INTO runner.sync_state (key, value) VALUES ('warm_pool', 'off')")
    code, out, err = status()
    assert (code, err) == (0, "")
    assert out.splitlines()[0] == "runner.pool size=0 ready=0 golden=none refill=off warm=off"


def test_status_with_pool_vms(status: Any) -> None:
    sql(
        status.dsn,
        "INSERT INTO runner.sync_state (key, value) VALUES ('warm_pool', 'on');"
        " INSERT INTO runner.golden (version, lima_name, claude_version, guest_version, image_digest, built_at, state)"
        " VALUES ('g1', 'wp-cli-golden-g1', '2.1.330', '0.1.0', 'sha256:x', now(), 'ready');"
        " INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib,"
        " created_at)"
        " VALUES ('vm-00000001', 'wp-cli-arp-00000011', 'g1', 'pool', 'h', 4, 8192, '2026-11-21T12:00:00Z'),"
        " ('vm-00000002', 'wp-cli-arp-00000012', 'g1', 'pool', 'h', 4, 8192, '2026-11-21T12:00:01Z'),"
        " ('vm-00000003', 'wp-cli-arp-00000013', 'g1', 'stopped', 'h', 4, 8192, '2026-11-21T12:00:02Z')",
    )
    status.fake.add("wp-cli-arp-00000011", status="Running")
    code, out, err = status()
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "runner.pool.vm vm_id=vm-00000001 lima_name=wp-cli-arp-00000011 golden_version=g1"
        " created_at=2026-11-21T12:00:00Z instance=Running",
        "runner.pool.vm vm_id=vm-00000002 lima_name=wp-cli-arp-00000012 golden_version=g1"
        " created_at=2026-11-21T12:00:01Z instance=missing",
        "runner.pool size=1 ready=2 golden=g1 refill=full warm=on",
        "runner.capacity budget_mib=61440 used_mib=16800 slots_total=7 slots_free=5 pool_ready=2 capacity_low=no",
    ]


def test_refill_states() -> None:
    assert cli_pool.refill_state(0, 0, "g", True) == "disabled"
    assert cli_pool.refill_state(1, 0, None, True) == "no_golden"
    assert cli_pool.refill_state(1, 1, "g", False) == "full"
    assert cli_pool.refill_state(1, 0, "g", True) == "pending"
    assert cli_pool.refill_state(1, 0, "g", False) == "no_capacity"
    # ADR-1824: the hub's switch off, or not known yet
    assert cli_pool.refill_state(1, 0, "g", True, "off") == "off"
    assert cli_pool.refill_state(1, 0, "g", True, "unknown") == "held"
    assert cli_pool.refill_state(0, 0, "g", True, "off") == "disabled"
    assert cli_pool.refill_state(1, 0, "g", True, "unreadable") == "off"
