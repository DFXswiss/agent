"""U-RUN-vm on demand (rule of HOT-50: a VM when one is needed; ADR-074, ADR-308): an own device builds no golden
until a VM session needs one, and an update removes the goldens such a device made for nothing.

Lima is the fake of `guests.py` with real guest control processes, the store a real PostgreSQL database."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest

from agent_runner.errors import RunnerError
from agent_runner.vm import demand, tasks
from agent_runner.vm.golden import BUILD_LOCK
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.on_demand import OnDemand

from .guests import NOW, ORG, PREFIX, WG_A, Harness


class Build:
    """The background `image build`: running until `done`."""

    def __init__(self) -> None:
        self.started = 0
        self.done = False

    def __call__(self) -> Build:
        self.started += 1
        self.done = False
        return self

    def poll(self) -> int | None:
        return 0 if self.done else None


def own(manager: VmManager, home: Path, build: Build | None = None) -> OnDemand:
    manager.on_demand = OnDemand(manager.env, home, build=build or Build())
    return manager.on_demand


def test_the_marker(tmp_path: Path) -> None:
    assert demand.wanted(tmp_path) is False
    assert demand.mark(tmp_path) is True
    assert demand.mark(tmp_path) is False
    assert demand.wanted(tmp_path) is True
    assert demand.marker(tmp_path).stat().st_mode & 0o777 == 0o600


def test_an_own_device_reports_room_until_a_vm_session_asks_and_then_builds(harness: Harness, tmp_path: Path) -> None:
    build = Build()

    async def body(manager: VmManager) -> tuple[Any, ...]:
        on_demand = own(manager, tmp_path, build)
        quiet = await manager.report()  # no golden, no demand: the hub may place a VM session here
        with pytest.raises(RunnerError) as waiting:
            await manager.ensure_vm(ORG, WG_A)
        with pytest.raises(RunnerError):
            await manager.ensure_vm(ORG, WG_A)  # the build runs: not started twice
        building = await manager.report()  # the demand waits for the build: no room, as every device without one
        build.done = True
        await on_demand.want()  # a later demand after a finished build starts it again
        return quiet, waiting.value, building

    quiet, waiting, building = harness.run(body)
    assert quiet["memory_free_mib"] > 0
    assert (waiting.code, waiting.name) == ("capacity_exhausted", "golden")
    assert building["memory_free_mib"] == 0
    assert demand.wanted(tmp_path)
    assert build.started == 2
    assert [line for line in harness.logs if line[0] == "vm.golden_wanted"] == [("vm.golden_wanted", {})]


def test_a_platform_device_waits_for_its_golden_as_before(harness: Harness) -> None:
    async def body(manager: VmManager) -> dict[str, object]:
        with pytest.raises(RunnerError):
            await manager.ensure_vm(ORG, WG_A)
        return await manager.report()

    report = harness.run(body)
    assert report["memory_free_mib"] == 0
    assert harness.fake.ops().count("clone") == 0


def test_the_update_removes_the_goldens_nobody_asked_for(harness: Harness, tmp_path: Path) -> None:
    records = tmp_path / "golden"
    records.mkdir()
    (records / "g1.json").write_text("{}")
    harness.add_golden("g1", minute=1)
    harness.add_golden("cachetag", state="retired")
    harness.sql("UPDATE runner.golden SET lima_name = 'cache-golden-cachetag' WHERE version = 'cachetag'")
    harness.reserve("vm-0000aaaa")

    async def body(manager: VmManager) -> tuple[list[str], dict[str, int], dict[str, int]]:
        reserve = await manager.reserve_pass()  # the reserve VM the first version kept goes first: it names g1
        manager.env.golden_records = records
        on_demand = own(manager, tmp_path / "home")
        (tmp_path / "home").mkdir()
        removed = await on_demand.clean_pass()
        again = await on_demand.clean_pass()
        return reserve, removed, again

    reserve, removed, again = harness.run(body)
    assert reserve == ["vm-0000aaaa"]
    assert removed == {"goldens": 2}
    assert again == {"goldens": 0}
    assert harness.live() == []
    assert harness.sql("SELECT version FROM runner.golden") == []
    assert list(records.iterdir()) == []
    deleted = [argv[-1] for argv, _timeout in harness.fake.calls if argv[0] == "delete"]
    assert f"{PREFIX}golden-g1" in deleted
    assert "cache-golden-cachetag" not in deleted  # a shared cache is never deleted here
    assert ("vm.on_demand_removed", {"goldens": 2}) in harness.logs


def test_a_device_where_a_vm_session_ran_keeps_its_golden(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden("g1")
    harness.session("vm-00000001", WG_A, "stopped")

    async def body(manager: VmManager) -> dict[str, int]:
        return await own(manager, tmp_path).clean_pass()

    assert harness.run(body) == {}
    assert demand.wanted(tmp_path)
    assert [row["version"] for row in harness.sql("SELECT version FROM runner.golden")] == ["g1"]
    assert ("vm.golden_wanted", {"reason": "used"}) in harness.logs
    assert harness.run(body) == {}  # wanted: nothing to look at


def test_nothing_is_removed_while_a_release_runs_or_a_vm_names_the_golden(
    harness: Harness, tmp_path: Path, store_dsn: str
) -> None:
    harness.add_golden("g1")

    async def body(manager: VmManager) -> dict[str, int]:
        return await own(manager, tmp_path).clean_pass()

    with psycopg.connect(store_dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (BUILD_LOCK,))
        assert harness.run(body, reconcile=False) == {}
        conn.execute("SELECT pg_advisory_unlock(%s)", (BUILD_LOCK,))
    harness.add_golden("g2", state="building", minute=2)
    assert harness.run(body, reconcile=False) == {}
    harness.sql("DELETE FROM runner.golden WHERE version = 'g2'")
    # a stopped VM of no workgroup still names g1: its row stays
    harness.sql(
        "INSERT INTO runner.vm (id, lima_name, golden_version, state, control_token_hash, cpus, memory_mib, created_at)"
        " VALUES ('vm-0000000c', 'z-arp', 'g1', 'stopped', 'x', 4, 8192, %s)",
        (NOW,),
    )
    assert harness.run(body, reconcile=False) == {"goldens": 0}
    assert [row["version"] for row in harness.sql("SELECT version FROM runner.golden")] == ["g1"]


def test_an_instance_lima_cannot_delete_is_logged(harness: Harness, tmp_path: Path) -> None:
    harness.add_golden("g1")
    harness.fake.fail["delete"] = (1, "", "delete failed\n")

    async def body(manager: VmManager) -> dict[str, int]:
        return await own(manager, tmp_path).clean_pass()

    assert harness.run(body, reconcile=False) == {"goldens": 1}
    assert [line[1] for line in harness.logs if line[0] == "vm.golden_remove_failed"] == [
        {"version": "g1", "code": "lima_failed"}
    ]


def test_the_manager_of_an_own_device_gets_the_on_demand_golden(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []

    class Popen:
        def __init__(self, argv: list[str], **options: Any) -> None:
            started.append(argv)
            assert options["start_new_session"] is True
            assert options["env"] == {"AGENT_RUNNER_HOME": "/x"}

    monkeypatch.setattr(subprocess, "Popen", Popen)
    context = type("Ctx", (), {"host": type("Host", (), {"env": {"AGENT_RUNNER_HOME": "/x"}})()})()
    tasks.start_build(context)
    assert started == [[sys.executable, "-m", "agent_runner", "image", "build", "--json"]]
