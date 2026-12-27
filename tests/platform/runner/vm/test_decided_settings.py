"""The VM manager reads the hub's decisions where it uses them (ADR-820, WP-00; `vm.pool.DecidedVmSettings`): it starts
and keeps its running VMs - heartbeat, health, idle stop - while `vm_size` is missing (a device without a class, whose
hub names none), and refuses only the work that needs the size: no pool VM, no slots counted in a size of its own."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_runner import decisions
from agent_runner.config import load_config
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import VmSettings
from tests.platform.runner import decided

from .guests import Harness

WITHOUT_SIZE = {name: value for name, value in decided.PLATFORM.items() if not name.startswith("vm_size.")}


def _settings(tmp_path: Path) -> VmSettings:
    config = load_config({}, platform="darwin", require=frozenset(), expand_user=lambda _p: str(tmp_path))
    return VmSettings.from_config(config)


def test_the_settings_read_each_decision_when_used(tmp_path: Path) -> None:
    settings = _settings(tmp_path)  # built before any decision is there, as at a daemon's start
    decided.install(None, base=None)
    assert (settings.size_known(), settings.pool_known()) == (False, False)
    with pytest.raises(decisions.DecisionMissing, match="decision_missing decisions"):
        _ = settings.vm_idle_seconds
    decided.install(None, base=WITHOUT_SIZE)
    assert (settings.size_known(), settings.pool_known()) == (False, True)
    assert (settings.vm_idle_seconds, settings.pool_size, settings.operator_root) == (1800, 1, True)
    with pytest.raises(decisions.DecisionMissing, match=r"decision_missing vm_size\.cpus"):
        _ = settings.cpus
    decided.install({"idle.vm_s": 600})
    assert (settings.size_known(), settings.cpus, settings.memory_mib, settings.vm_idle_seconds) == (True, 4, 8192, 600)


def test_a_vm_manager_runs_its_vms_without_vm_size(harness: Harness, tmp_path: Path) -> None:
    decided.install(None, base=WITHOUT_SIZE)
    harness.settings = _settings(tmp_path)

    async def body(manager: VmManager) -> Any:
        env = manager.env
        report = await manager.report()
        held = (env.pool_size(), env.pool_unknown(), manager.pool.disk_in_flight(), await manager.pool.purge(None))
        return report, held

    report, held = harness.run(body)
    # the heartbeat goes on: no slots in a size of the device's own and no pool cores while the hub names no size
    assert (report["vm_slots_total"], report["vm_slots_free"]) == (0, 0)
    assert "vm_pool_cpus" not in report
    # the pool fills nothing and gives nothing back
    assert held == (0, True, 0, 0)
