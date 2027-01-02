"""U-RUN-metrics sinks: textfile renderer (HELP/TYPE, escaping, IDs-only labels, cardinality), atomic write with mode
0644, hub samples against the contract, the 48 h drop rule and the counter registry (08-monitoring.md sections 2-4)."""

from __future__ import annotations

import asyncio
import os
import stat
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_guest.schema import SchemaSet
from agent_runner import vm_size
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import identity as github_identity
from agent_runner.github import operator as operator_github
from agent_runner.metrics import counters, guestdisk, loopwatch, memory, outbox, textfile, vmdisk
from agent_runner.metrics.device import DeviceValues
from agent_runner.metrics.session import SessionEntry
from agent_runner.metrics.snapshot import DeviceEntry, Snapshot, VmEntry
from agent_runner.metrics.workvm import WorkvmEntry
from agent_runner.orgs import audit
from agent_runner.selfcheck.check import ATTRIBUTE as SELF_CHECK
from agent_runner.selfcheck.check import COUNTED_REASONS
from agent_runner.selfcheck.check import REASONS as SELF_CHECK_REASONS
from agent_runner.sessions import readwatch
from agent_runner.startguard import counts as start_counts
from agent_runner.store.pool import open_pool
from agent_runner.sync import outbox as sync_outbox
from agent_runner.sync.runtime import ATTRIBUTE as SYNC_RUNTIME
from agent_runner.sync.runtime import SyncRuntime
from agent_runner.taskwipe.wipe import stats as taskwipe_stats
from agent_runner.vm import tasks as vm_tasks
from agent_runner.vm.capacity import Capacity
from agent_runner.workvm import service as workvm_service
from agent_runner.workvm.manager import Deps, StartTimes, WorkVms
from agent_runner.workvm.runremains import Reading

from .conftest import FIXTURES

REPO = Path(__file__).parents[4]
STORAGE_KEY = bytes(range(32))
DEVICE_ID = "01930014-0000-7000-8000-000000000014"
WG = "01930002-0000-7000-8000-00000000000a"
S1 = "01a1ee56-5e00-7003-8f1b-340691d99f03"
S2 = "01a1ee56-5e00-7003-8f1b-340691d99f04"
AT = datetime(2026, 11, 21, 12, 0, 0, 250000, tzinfo=UTC)
FULL = {
    "cpu_usage_usec": 2500000,
    "mem_current_bytes": 734003200,
    "mem_max_bytes": 4294967296,
    "tasks_current": 17,
    "io_read_bytes": 1052672,
    "io_write_bytes": 4194304,
    "workspace_bytes": 123,
    "oom_kills": 1,
    "hook_denies": 2,
    "hook_errors": 0,
    "sandbox_denials": 3,
    "egress_denied": 9,
    "model_input_tokens": 1200,
    "model_output_tokens": 300,
    "model_request_bytes": 4096,
    "model_response_bytes": 2048,
}


def snapshot(**overrides: Any) -> Snapshot:
    values = DeviceValues(1.5, 10 * 1024**3, 32 * 1024**3, 100, 1000, 5, 6, 3600, True)
    device = DeviceEntry(
        values=values,
        capacity=Capacity(
            budget_mib=65536,
            used_mib=16384,
            pool_ready=1,
            room_mib=49152,
            room_now_mib=49152,
        ),
        hub_connected=True,
        sync_fatal=False,
        backlog=3,
        counters={"agent_runner_device_verify_failures_total": 2, "agent_runner_device_metrics_dropped_total": 0,
                  "agent_runner_device_outbox_rejected_total": 0, "agent_runner_vm_start_failures_total": 1,
                  "agent_runner_operator_github_connects_total": 0,
                  "agent_runner_operator_github_connect_failures_total": 0,
                  "agent_runner_device_reads_slow_total": 0,
                  "agent_runner_device_loop_stalls_total": 0,
                  "agent_runner_device_task_wipe_failures_total": 0,
                  "agent_runner_github_identity_foreign_total": 0,
                  "agent_runner_workvm_starts_total": 3, "agent_runner_workvm_cold_starts_total": 1,
                  "agent_runner_device_start_timeouts_total": 0,
                  "agent_runner_workvm_start_failures_total": 0,
                  "agent_runner_workvm_start_queue_seconds_total": 0.5,
                  "agent_runner_workvm_start_clone_seconds_total": 12.25,
                  "agent_runner_workvm_start_boot_seconds_total": 30.0,
                  "agent_runner_workvm_start_ready_seconds_total": 4.125,
                  "agent_runner_workvm_step_failures_total": 0,
                  **{f'agent_runner_device_self_check_failures_total{{reason="{reason}"}}': 0
                     for reason in SELF_CHECK_REASONS},
                  **{f'agent_runner_device_self_restarts_total{{reason="{reason}"}}': 0
                     for reason in COUNTED_REASONS},
                  **{f'agent_runner_vm_placements_total{{reason="{reason}"}}': {"room": 7, "new_vm": 2}.get(reason, 0)
                     for reason in counters.PLACEMENT_REASONS},
                  **{f'agent_runner_vm_room_checks_total{{result="{result}"}}': {"room": 7, "full": 1}.get(result, 0)
                     for result in counters.ROOM_RESULTS}},
    )  # fmt: skip
    running = VmEntry(
        vm_id="vm-0a1b2c3d",
        wg_id=WG,
        state="running",
        probe_ok=True,
        cpu_ratio=0.75,
        memory_bytes=1500000000,
        memory_limit_bytes=8 * 1024**3,
        disk_used_bytes=3049128 * 1024,
        disk_limit_bytes=20 * 1024**3,
        uptime_seconds=120,
        net_rx_bytes=1000,
        net_tx_bytes=2000,
        sessions={"working": 1, "stopped": 1},
        disk=vmdisk.Judged(free_bytes=3 * 1024**3, total_bytes=20 * 1024**3, min_bytes=4 * 1024**3),
    )
    pool = replace(running, vm_id="vm-0000beef", wg_id=None, state="pool", probe_ok=False, cpu_ratio=None,
                   memory_bytes=None, sessions={}, disk=None)  # fmt: skip
    stopped = replace(running, vm_id="vm-0000dead", state="stopped", probe_ok=None, sessions={}, cpu_ratio=None,
                      memory_bytes=None, disk_used_bytes=None, uptime_seconds=None, net_rx_bytes=None,
                      net_tx_bytes=None, cordoned=True, disk=None)  # fmt: skip
    working = SessionEntry(S1, "vm-0a1b2c3d", "working", 300, 0.5, FULL, True, False)
    ended = SessionEntry(S2, "vm-0a1b2c3d", "stopped", 60, None, {**FULL, "egress_denied": None}, False, True)
    base = Snapshot(wall=1795600000.25, at=AT, device=device, vms=(running, pool, stopped), sessions=(working, ended))
    return replace(base, **overrides)


# -- textfile -----------------------------------------------------------------------------------------------------


def test_rendered_textfile_matches_the_promtool_checked_sample() -> None:
    """`fixtures/agent_runner.prom` is the sample `promtool check metrics` (Prometheus 3.11.0) passed on
    (board report RUN-15; the two gauges of the outbox scope queues were added by KOR-10 in the same form, checked by
    reading; the work VM start counters were added with their sample and passed `promtool check metrics` 3.11.0
    again, and so did the gauge `agent_runner_vm_cordoned` with the room check result `cordoned`, and the three gauges
    of the free disk inside a VM with the room check result `disk`, ADR-539, with promtool 3.11.0, and the counter of
    the event loop's stalls with the reason `memory` of the daemon's check of itself, 2026-12-04, with promtool
    3.11.0, and the restart reason `decisions` of the reconcile step `decisions`, #1966, with promtool 3.11.0); the
    renderer must keep producing exactly it."""
    text = textfile.render(textfile.metrics_of(snapshot()))
    assert text == (FIXTURES / "agent_runner.prom").read_text(encoding="utf-8")


def test_a_counter_not_known_yet_is_left_out() -> None:
    """The stored restarts of the daemon's check of itself are None until it read them: no series rather than a 0
    that would look like a counter reset."""
    found = snapshot()
    unknown = {key: None if "self_restarts" in key else value for key, value in found.device.counters.items()}
    text = textfile.render(textfile.metrics_of(replace(found, device=replace(found.device, counters=unknown))))
    assert "agent_runner_device_self_restarts_total" not in text
    assert 'agent_runner_device_self_check_failures_total{reason="threads"} 0' in text


def test_vms_set_aside_are_counted_for_the_alert() -> None:
    """HOT-34: the alert `agent-runner-vm-broken` watches this gauge (VMs set aside after a failed restart)."""
    found = snapshot()
    found = replace(found, device=replace(found.device, vms_broken=2))
    assert "\nagent_runner_device_vms_broken 2\n" in textfile.render(textfile.metrics_of(found))


def test_the_threads_of_the_daemon_are_exported_when_measured() -> None:
    """2026-12-02: the alert `agent-runner-threads-high` watches this gauge; without a count it is left out."""
    found = snapshot()
    assert found.device.threads is None
    assert "agent_runner_process_threads" not in textfile.render(textfile.metrics_of(found))
    found = replace(found, device=replace(found.device, threads=16365))
    text = textfile.render(textfile.metrics_of(found))
    assert "\n# TYPE agent_runner_process_threads gauge\nagent_runner_process_threads 16365\n" in text


def test_the_memory_of_the_daemon_is_exported_when_measured() -> None:
    """2026-12-04: the alert `agent-runner-memory-high` watches this gauge; without a reading it is left out, never
    reported as 0."""
    found = snapshot()
    assert found.device.memory_bytes is None
    assert "agent_runner_process_memory_bytes" not in textfile.render(textfile.metrics_of(found))
    found = replace(found, device=replace(found.device, memory_bytes=6227702579))
    text = textfile.render(textfile.metrics_of(found))
    gauge = "\n# TYPE agent_runner_process_memory_bytes gauge\nagent_runner_process_memory_bytes 6227702579\n"
    assert gauge in text


def test_what_ended_test_runs_left_is_exported_when_known() -> None:
    """ADR-5898 step 2: the alert `agent-runner-run-remains` watches the count; while it is not known both gauges are
    left out, never reported as 0."""
    found = snapshot()
    assert "agent_runner_device_run_remains" not in textfile.render(textfile.metrics_of(found))
    for left in (Reading(0, 0), Reading(2, 4096)):
        text = textfile.render(textfile.metrics_of(replace(found, device=replace(found.device, run_remains=left))))
        assert f"\nagent_runner_device_run_remains {left.count}\n" in text
        assert f"\nagent_runner_device_run_remains_bytes {left.bytes}\n" in text


@pytest.mark.parametrize("left", [Reading(0, 0), Reading(2, 4096)])
def test_what_ended_test_runs_left_reaches_the_hub_that_takes_it(left: Reading) -> None:
    """An older hub names no `report_run_remains` and would refuse the fields; a reading that is not known is absent."""
    found = snapshot()
    known = replace(found, device=replace(found.device, run_remains=left, reports_run_remains=True))
    device, *others = outbox.samples_of(known, DEVICE_ID, known.sessions)
    assert (device["run_remains"], device["run_remains_bytes"]) == (left.count, left.bytes)
    assert not any("run_remains" in sample for sample in others)
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": [device, *others]}) == []
    for changes in ({"reports_run_remains": False}, {"run_remains": None}):
        silent = replace(known, device=replace(known.device, **changes))  # type: ignore[arg-type]
        assert not {"run_remains", "run_remains_bytes"} & outbox.samples_of(silent, DEVICE_ID, [])[0].keys()


def test_every_metric_has_help_and_type_and_labels_are_ids() -> None:
    text = textfile.render(textfile.metrics_of(snapshot(), spend={"day": 1.25}))
    names = {line.split()[2] for line in text.splitlines() if line.startswith("# HELP")}
    assert names == {line.split()[2] for line in text.splitlines() if line.startswith("# TYPE")}
    assert 'agent_runner_device_model_spend_usd{window="day"} 1.25' in text
    expected = {
        "agent_runner_textfile_timestamp_seconds", "agent_runner_device_up", "agent_runner_device_hub_connected",
        "agent_runner_device_sync_fatal", "agent_runner_device_outbox_backlog",
        "agent_runner_device_outbox_held", "agent_runner_device_outbox_held_scopes",
        "agent_runner_device_vm_memory_budget_bytes",
        "agent_runner_device_vm_memory_used_bytes", "agent_runner_device_pool_ready",
        "agent_runner_device_capacity_low", "agent_runner_device_vms_broken",
        "agent_runner_device_verify_failures_total",
        "agent_runner_device_metrics_dropped_total", "agent_runner_device_outbox_rejected_total",
        "agent_runner_vm_start_failures_total", "agent_runner_vm_placements_total", "agent_runner_vm_room_checks_total",
        "agent_runner_operator_github_connects_total", "agent_runner_operator_github_connect_failures_total",
        "agent_runner_device_reads_slow_total",
        "agent_runner_github_identity_foreign_total",
        "agent_runner_workvm_starts_total", "agent_runner_workvm_cold_starts_total",
        "agent_runner_workvm_start_failures_total", "agent_runner_device_start_timeouts_total",
        "agent_runner_workvm_start_queue_seconds_total", "agent_runner_workvm_start_clone_seconds_total",
        "agent_runner_workvm_start_boot_seconds_total", "agent_runner_workvm_start_ready_seconds_total",
        "agent_runner_workvm_step_failures_total", "agent_runner_device_loop_stalls_total",
        "agent_runner_device_task_wipe_failures_total",
        "agent_runner_device_self_check_failures_total",
        "agent_runner_device_self_restarts_total",
        "agent_runner_device_model_spend_usd", "agent_runner_vm_probe_ok", "agent_runner_vm_state",
        "agent_runner_vm_cpu_ratio", "agent_runner_vm_memory_bytes", "agent_runner_vm_memory_limit_bytes",
        "agent_runner_vm_disk_used_bytes", "agent_runner_vm_disk_limit_bytes", "agent_runner_vm_uptime_seconds",
        "agent_runner_vm_cordoned", "agent_runner_vm_guest_disk_free_bytes",
        "agent_runner_vm_guest_disk_min_free_bytes", "agent_runner_vm_disk_low",
        "agent_runner_vm_network_receive_bytes_total", "agent_runner_vm_network_transmit_bytes_total",
        "agent_runner_vm_sessions", "agent_runner_session_cpu_ratio", "agent_runner_session_memory_bytes",
        "agent_runner_session_memory_limit_bytes", "agent_runner_session_workspace_bytes",
        "agent_runner_session_runtime_seconds", "agent_runner_session_io_read_bytes_total",
        "agent_runner_session_io_write_bytes_total", "agent_runner_session_oom_kills_total",
        "agent_runner_session_hook_denies_total", "agent_runner_session_hook_errors_total",
        "agent_runner_session_sandbox_denials_total", "agent_runner_session_egress_denied_total",
        "agent_runner_session_model_tokens_total",
    }  # fmt: skip
    assert names == expected
    labelled = [line[line.index("{") + 1 : line.index("}")] for line in text.splitlines() if "{" in line]
    labels = {pair.split("=")[0] for inner in labelled for pair in inner.split(",")}
    assert labels == {"vm", "wg", "state", "session", "direction", "window", "reason", "result"}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        name = line.split("{")[0].split()[0]
        if name.endswith("_total"):
            assert f"# TYPE {name} counter" in text


def test_without_spend_the_metric_is_left_out_and_unmeasured_values_too() -> None:
    text = textfile.render(textfile.metrics_of(snapshot()))
    assert "agent_runner_device_model_spend_usd" not in text
    assert 'agent_runner_vm_memory_bytes{vm="vm-0000beef"' not in text
    assert 'agent_runner_vm_probe_ok{vm="vm-0000dead"' not in text  # stopped VMs have no probe series
    assert 'agent_runner_vm_probe_ok{vm="vm-0000beef",wg=""} 0' in text
    assert f'agent_runner_session_egress_denied_total{{vm="vm-0a1b2c3d",session="{S2}"}}' not in text
    assert f'agent_runner_session_cpu_ratio{{vm="vm-0a1b2c3d",session="{S2}"}}' not in text


def test_cardinality_only_listed_sessions_have_series() -> None:
    text = textfile.render(textfile.metrics_of(snapshot(sessions=())))
    assert "agent_runner_session_" not in text
    assert text.count("agent_runner_vm_state{") == 3 * 5


def test_render_escapes_label_values_and_help_and_merges_names() -> None:
    first = textfile.Metric("x_total", "counter", "line\\one\nline two")
    first.add((("vm", 'a"b\\c\nd'),), 1)
    first.add((), None)
    second = textfile.Metric("x_total", "gauge", "ignored")
    second.add((("vm", "e"),), 2.5)
    empty = textfile.Metric("empty", "gauge", "never shown")
    flag = textfile.Metric("flag", "gauge", "bool")
    flag.add((), False)
    assert textfile.render([first, second, empty, flag]) == (
        "# HELP x_total line\\\\one\\nline two\n"
        "# TYPE x_total counter\n"
        'x_total{vm="a\\"b\\\\c\\nd"} 1\n'
        'x_total{vm="e"} 2.5\n'
        "# HELP flag bool\n"
        "# TYPE flag gauge\n"
        "flag 0\n"
    )


def test_write_atomic_replaces_the_file_with_mode_0644(tmp_path: Path) -> None:
    os.umask(0o077)
    try:
        target = textfile.write_atomic(tmp_path, "first 1\n")
        assert target == tmp_path / "agent_runner.prom"
        textfile.write_atomic(tmp_path, "second 2\n")
    finally:
        os.umask(0o022)
    assert target.read_text(encoding="utf-8") == "second 2\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert sorted(item.name for item in tmp_path.iterdir()) == ["agent_runner.prom"]
    assert not textfile.TEMP_PREFIX.endswith(".prom")


def test_write_atomic_never_leaves_a_partial_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    textfile.write_atomic(tmp_path, "good 1\n")
    seen: list[str] = []

    def short(descriptor: int, data: bytes) -> int:
        seen.extend(item.name for item in tmp_path.iterdir() if item.name != "agent_runner.prom")
        return 1

    monkeypatch.setattr("agent_runner.metrics.textfile.os.write", short)
    with pytest.raises(OSError, match="short write"):
        textfile.write_atomic(tmp_path, "bad 2\n")
    monkeypatch.undo()
    assert len(seen) == 1
    assert seen[0].startswith(".agent_runner.prom.")
    assert not seen[0].endswith(".prom")

    def refuse(source: str, target: Path) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr("agent_runner.metrics.textfile.os.replace", refuse)
    with pytest.raises(PermissionError):
        textfile.write_atomic(tmp_path, "bad 3\n")
    assert sorted(item.name for item in tmp_path.iterdir()) == ["agent_runner.prom"]
    assert (tmp_path / "agent_runner.prom").read_text(encoding="utf-8") == "good 1\n"


# -- hub samples --------------------------------------------------------------------------------------------------


def test_samples_match_the_outbox_contract() -> None:
    snap = snapshot()
    samples = outbox.samples_of(snap, DEVICE_ID, snap.sessions)
    schemas = SchemaSet(str(REPO / "contracts"))
    assert schemas.errors("outbox/metrics.json", {"samples": samples}) == []
    device, running, pool, stopped, working, ended = samples
    assert device["entity_kind"] == "device"
    assert device["ts"] == "2026-11-21T12:00:00.250Z"
    assert device["free_mem_bytes"] == (65536 - 16384) * 1024 * 1024
    assert "free_vm_slots" not in device  # no number of VM places (contracts/changes/VM-SLOTS.md)
    assert (device["state"], device["reachable"]) == ("active", True)
    assert (running["reachable"], running["state"], running["cpu_ratio"]) == (True, "running", 0.75)
    assert (pool["reachable"], stopped["reachable"]) == (False, False)
    assert (working["net_rx_bytes"], working["net_tx_bytes"], working["disk_used_bytes"]) == (2048, 4096, 123)
    assert (ended["state"], ended["reachable"], ended["uptime_seconds"]) == ("stopped", False, 60)
    fatal = replace(snap, device=replace(snap.device, sync_fatal=True))
    assert outbox.samples_of(fatal, DEVICE_ID, [])[0]["state"] == "sync_fatal"
    unknown = SessionEntry(S1, "vm-0a1b2c3d", "requested", 0, None, None, False, False)
    assert outbox.samples_of(snap, DEVICE_ID, [unknown])[-1]["mem_used_bytes"] is None
    assert "cpus" not in running  # a VM entry without its vCPUs (an older snapshot) leaves the field out
    assert "vm_queue" not in device  # no admission read: no queue reported


def test_the_memory_inside_vms_reaches_the_hub_and_the_textfile() -> None:
    """08-monitoring.md section 1.1: the memory inside a workgroup VM and a work VM with its light and alarms, in the
    samples (against the contract) and as the gauges the alert rule watches; a VM without it has neither."""
    snap = snapshot()
    running, pool, stopped = snap.vms
    tight = memory.judge(
        memory.VmMemory(8 * 1024**3, 512 * 1024**2, psi_some_avg60=0.13, psi_full_avg60=0.05, oom_kills=0), False
    )
    calm = memory.judge(memory.VmMemory(8 * 1024**3, 5 * 1024**3, swap_total_bytes=0), False)
    work = WorkvmEntry("wvm-0a1b2c3d", S1, "running", 0.5, None, 8 * 1024**3, None, 50 * 1024**3, 60, None, None, 4)
    found = replace(snap, vms=(replace(running, memory=tight), pool, stopped), workvms=(replace(work, memory=calm),))
    samples = outbox.samples_of(found, DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    by_id = {sample["entity_id"]: sample for sample in samples}
    expected: dict[str, Any] = {
        "guest_mem_total_bytes": 8 * 1024**3,
        "guest_mem_available_bytes": 512 * 1024**2,
        "mem_reserve_bytes": 820 * 1024**2,
        "swap_total_bytes": None,
        "mem_psi_some_avg10": None,
        "mem_psi_some_avg60": 0.13,
        "mem_psi_full_avg10": None,
        "mem_psi_full_avg60": 0.05,
        "oom_kills": 0,
        "mem_state": "full",
        "mem_alarms": ["reserve", "pressure"],
    }
    assert {key: by_id["vm-0a1b2c3d"][key] for key in expected} == expected
    assert (by_id["wvm-0a1b2c3d"]["mem_state"], by_id["wvm-0a1b2c3d"]["mem_alarms"]) == ("ok", [])
    assert "mem_state" not in by_id["vm-0000beef"]
    text = textfile.render(textfile.metrics_of(found))
    assert 'agent_runner_vm_guest_memory_available_bytes{vm="vm-0a1b2c3d",kind="agent"} 536870912' in text
    assert 'agent_runner_vm_guest_memory_reserve_bytes{vm="wvm-0a1b2c3d",kind="work"} 859832320' in text
    pressure = 'agent_runner_vm_memory_pressure_percent{vm="vm-0a1b2c3d",kind="agent",level="some",window="60s"}'
    assert f"{pressure} 0.13" in text
    assert f"{pressure.replace('some', 'full')} 0.05" in text
    assert 'agent_runner_vm_memory_state{vm="vm-0a1b2c3d",kind="agent",state="full"} 1' in text
    assert 'agent_runner_vm_memory_alarm{vm="vm-0a1b2c3d",kind="agent"} 1' in text
    assert 'agent_runner_vm_memory_alarm{vm="wvm-0a1b2c3d",kind="work"} 0' in text
    assert 'agent_runner_vm_guest_swap_total_bytes{vm="wvm-0a1b2c3d",kind="work"} 0' in text
    assert 'agent_runner_vm_oom_kills_total{vm="vm-0a1b2c3d",kind="agent"} 0' in text
    assert "vm-0000beef" not in text.split("agent_runner_vm_guest_memory_available_bytes")[1].split("# HELP")[0]


def test_vm_samples_carry_vcpus_and_the_broken_state() -> None:
    """The platform overview shows the vCPUs of every VM and work VM and the VMs set aside after a failed restart
    (`runner.vm_broken`, HOT-34): their samples carry the state `broken`, the textfile keeps the VM state."""
    snap = snapshot()
    running, pool, stopped = snap.vms
    broken = replace(stopped, cpus=2, broken=True)
    work = WorkvmEntry("wvm-0a1b2c3d", S1, "stopped", None, None, 8 * 1024**3, None, 50 * 1024**3, None, None, None, 4)
    found = replace(snap, vms=(replace(running, cpus=4), pool, broken), workvms=(work,))
    samples = outbox.samples_of(found, DEVICE_ID, [])
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    by_id = {sample["entity_id"]: sample for sample in samples}
    assert (by_id["vm-0a1b2c3d"]["cpus"], by_id["vm-0a1b2c3d"]["state"]) == (4, "running")
    assert (by_id["vm-0000dead"]["cpus"], by_id["vm-0000dead"]["state"]) == (2, "broken")
    assert "cpus" not in by_id["vm-0000beef"]
    assert by_id["wvm-0a1b2c3d"] | {"ts": None} == {
        "entity_kind": "workvm",
        "entity_id": "wvm-0a1b2c3d",
        "ts": None,
        "session_id": S1,
        "cpu_ratio": None,
        "mem_used_bytes": None,
        "mem_limit_bytes": 8 * 1024**3,
        "disk_used_bytes": None,
        "disk_limit_bytes": 50 * 1024**3,
        "net_rx_bytes": None,
        "net_tx_bytes": None,
        "uptime_seconds": None,
        "reachable": True,
        "state": "stopped",
        "free_mem_bytes": None,
        "cpus": 4,
        **outbox.NO_CPU,  # a stopped work VM is not probed: its CPU health fields are null (CPU-HEALTH)
        # DISK-SERIES (#1865): a stopped work VM's guest cannot answer, and its host read says why it has no figure
        "disk_host_probe": "not_running",
        **guestdisk.Reading(guestdisk.NOT_RUNNING).fields(),
        # the device's volume figures belong to device samples alone
        "disk_avail_bytes": None,
        "host_work_total_bytes": None,
        "host_work_used_bytes": None,
        "host_work_avail_bytes": None,
    }
    assert 'agent_runner_vm_state{vm="vm-0000dead",wg="' in textfile.render(textfile.metrics_of(found))


def test_the_device_sample_carries_the_vm_start_queue() -> None:
    """VM-QUEUE: the device sample carries the admission's report, and only the device sample."""
    queue = {
        "counts": {"session": 0, "work": 1, "ci": 0},
        "entries": [
            {
                "kind": "work",
                "task_id": "01930000-0000-7000-8000-0000000000a1",
                "memory_mib": 8192,
                "cpus": 4,
                "since": "2026-11-21T11:59:00.000Z",
                "reason": "turn",
                "hold": False,
            }
        ],
    }
    snap = snapshot(vm_queue=queue)
    samples = outbox.samples_of(snap, DEVICE_ID, snap.sessions)
    assert SchemaSet(str(REPO / "contracts")).errors("outbox/metrics.json", {"samples": samples}) == []
    assert samples[0]["vm_queue"] == queue
    assert all("vm_queue" not in sample for sample in samples[1:])


class FakePusher:
    def __init__(self) -> None:
        self.notified = 0
        self.rejected = 0

    def notify(self) -> None:
        self.notified += 1


def sync_runtime(key: bytes = STORAGE_KEY) -> SyncRuntime:
    return SyncRuntime(client=None, pusher=FakePusher(), ws=None, storage_key=key, wall=time.time)  # type: ignore[arg-type]


def sample(index: int) -> dict[str, Any]:
    return {"entity_id": index}


async def stored(pool: Any) -> tuple[list[list[dict[str, Any]]], list[int]]:
    async with pool.connection() as conn:
        items = await sync_outbox.load_batch(conn, STORAGE_KEY, 0, 1000)
        cur = await conn.execute("SELECT jsonb_array_length(samples) FROM runner.metric_pending ORDER BY id")
        pending = [int(row[0]) for row in await cur.fetchall()]
    return [item.body["samples"] for item in items if item.item_kind == "metrics"], pending


def test_sink_stores_rounds_while_disconnected_and_drops_after_48_h(store_dsn: str) -> None:
    sink, sync = outbox.OutboxSink(), sync_runtime()

    async def body() -> tuple[list[int], tuple[list[list[dict[str, Any]]], list[int]], tuple[Any, list[int]]]:
        pool = await open_pool(store_dsn)
        try:
            results = [
                await sink.offer(pool, sync, 0.0, [sample(1), sample(2)], connected=False, backlog=0),
                await sink.offer(pool, sync, 100.0, [sample(3)], connected=True, backlog=outbox.BACKLOG_LIMIT),
            ]
            held = await stored(pool)
            results.append(
                await sink.offer(pool, sync, outbox.MAX_AGE_S + 50.0, [sample(4)], connected=True, backlog=0)
            )
            return results, held, await stored(pool)
        finally:
            await pool.close()

    results, held, after = asyncio.run(body())
    assert results == [0, 0, 2]
    assert held == ([], [2, 1])
    assert sink.dropped == 2  # the round taken at 0 s was older than 48 h when it could be pushed
    assert after == ([[sample(3), sample(4)]], [])
    assert sync.pusher.notified == 1  # type: ignore[attr-defined]


def test_sink_moves_a_bounded_number_of_samples_per_round(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "MOVE_SAMPLES", 7)
    monkeypatch.setattr(outbox, "HELD_SAMPLES", 1)
    monkeypatch.setattr(outbox, "MAX_SAMPLES", 2)
    sink, sync = outbox.OutboxSink(), sync_runtime()
    rounds = [[sample(3 * index + offset) for offset in range(3)] for index in range(4)]

    async def body() -> tuple[list[int], tuple[list[list[dict[str, Any]]], list[int]]]:
        pool = await open_pool(store_dsn)
        try:
            moved = [await sink.offer(pool, sync, 1.0, batch, connected=False, backlog=0) for batch in rounds[:3]]
            moved.append(await sink.offer(pool, sync, 2.0, rounds[3], connected=True, backlog=0))
            return moved, await stored(pool)
        finally:
            await pool.close()

    moved, (items, pending) = asyncio.run(body())
    assert moved == [0, 0, 0, 7]  # the two newest rounds and what fits of the third, in their order
    newest = rounds[1][:1] + rounds[2] + rounds[3]
    assert items == [newest[:2], newest[2:4], newest[4:6], newest[6:]]
    assert pending == [3, 2]


def test_the_least_of_held_samples_counts_over_the_held_rounds(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A small held round before a large one does not use up what a round moves of the held ones at least."""
    monkeypatch.setattr(outbox, "MOVE_SAMPLES", 8)
    monkeypatch.setattr(outbox, "HELD_SAMPLES", 4)
    sink, sync = outbox.OutboxSink(), sync_runtime()
    large, small, live = ([sample(100 * turn + index) for index in range(size)] for turn, size in enumerate((6, 1, 7)))

    async def body() -> tuple[int, tuple[list[list[dict[str, Any]]], list[int]]]:
        pool = await open_pool(store_dsn)
        try:
            for batch in (large, small):
                await sink.offer(pool, sync, 1.0, batch, connected=False, backlog=0)
            return await sink.offer(pool, sync, 2.0, live, connected=True, backlog=0), await stored(pool)
        finally:
            await pool.close()

    moved, (items, pending) = asyncio.run(body())
    assert moved == 11  # the current round and four held samples of two rounds
    assert items == [large[:3] + small + live]
    assert pending == [3]


@pytest.mark.parametrize("live", [4, 9], ids=["beside the current round", "a current round over the bound"])
def test_a_held_round_that_never_fits_goes_out_in_parts(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, live: int
) -> None:
    """A held round of more samples than the current round leaves room for moves in parts, each of them once, also when
    the daemon starts again between two parts and when a move fails."""
    monkeypatch.setattr(outbox, "MOVE_SAMPLES", 8)
    monkeypatch.setattr(outbox, "HELD_SAMPLES", 2)
    sync = sync_runtime()
    held = [sample(index) for index in range(5)]
    rounds = [[sample(100 * turn + index) for index in range(live)] for turn in range(1, 6)]

    async def start(turn: int, batch: list[dict[str, Any]], *, connected: bool, runtime: SyncRuntime) -> int:
        pool = await open_pool(store_dsn)  # a sink and a pool of its own each time, as after a restart
        try:
            return await outbox.OutboxSink().offer(pool, runtime, float(turn), batch, connected=connected, backlog=0)
        finally:
            await pool.close()

    async def body() -> tuple[list[int], list[list[dict[str, Any]]], list[int]]:
        assert await start(0, held, connected=False, runtime=sync) == 0
        moved = [await start(1, rounds[0], connected=True, runtime=sync)]
        with pytest.raises(CryptoError):
            await start(2, rounds[1], connected=True, runtime=sync_runtime(b"short"))
        moved += [await start(turn, rounds[turn - 1], connected=True, runtime=sync) for turn in (3, 4, 5)]
        pool = await open_pool(store_dsn)
        try:
            return moved, *(await stored(pool))
        finally:
            await pool.close()

    moved, items, pending = asyncio.run(body())
    sent = [one["entity_id"] for item in items for one in item]
    kept = {one["entity_id"] for batch in (held, *rounds) for one in batch}
    assert len(sent) == len(set(sent)) == sum(moved)  # none twice
    assert set(sent) <= kept
    assert len(sent) + sum(pending) == len(kept)  # and none lost
    assert all(count > live for count in moved[:3])  # held samples go out with every round that finds some
    if live < outbox.MOVE_SAMPLES:
        assert set(sent) == kept
        assert pending == []


def test_sink_without_enrollment_stores_nothing_and_keeps_rows_when_the_outbox_fails(store_dsn: str) -> None:
    sink = outbox.OutboxSink()

    async def body() -> tuple[int, list[int]]:
        pool = await open_pool(store_dsn)
        try:
            skipped = await sink.offer(pool, None, 0.0, [sample(0)], connected=True, backlog=0)
            with pytest.raises(CryptoError):
                await sink.offer(pool, sync_runtime(b"short"), 1.0, [sample(1)], connected=True, backlog=0)
            return skipped, (await stored(pool))[1]
        finally:
            await pool.close()

    skipped, pending = asyncio.run(body())
    assert skipped == 0
    assert pending == [1]


# -- counter registry ---------------------------------------------------------------------------------------------


NO_STARTS = {
    "agent_runner_workvm_starts_total": 0,
    "agent_runner_workvm_cold_starts_total": 0,
    "agent_runner_workvm_start_failures_total": 0,
    "agent_runner_workvm_start_queue_seconds_total": 0.0,
    "agent_runner_device_start_timeouts_total": 0,
    "agent_runner_workvm_start_clone_seconds_total": 0.0,
    "agent_runner_workvm_start_boot_seconds_total": 0.0,
    "agent_runner_workvm_start_ready_seconds_total": 0.0,
    "agent_runner_workvm_step_failures_total": 0,
}


def self_check_values(found: dict[str, int], restarts: dict[str, int] | None) -> dict[str, int | None]:
    """The refused probes and the restarts of the daemon's check of itself by reason (0 when not counted); the
    restarts are None (left out) until the check has read them from the store."""
    return {
        **{
            f'agent_runner_device_self_check_failures_total{{reason="{key}"}}': found.get(key, 0)
            for key in SELF_CHECK_REASONS
        },
        **{
            f'agent_runner_device_self_restarts_total{{reason="{key}"}}': None
            if restarts is None
            else restarts.get(key, 0)
            for key in COUNTED_REASONS
        },
    }


def placement_values(placed: dict[str, int], checks: dict[str, int]) -> dict[str, int]:
    """The labelled placement counters of HOT-32 (every reason and result, 0 when not counted)."""
    return {
        **{f'agent_runner_vm_placements_total{{reason="{key}"}}': placed.get(key, 0) for key in PLACEMENTS},
        **{f'agent_runner_vm_room_checks_total{{result="{key}"}}': checks.get(key, 0) for key in ROOM_RESULTS},
    }


PLACEMENTS = ("preferred", "room", "restart", "replaced", "new_vm", "refused")
ROOM_RESULTS = ("room", "full", "disk", "unmeasured", "size", "golden", "cordoned", "withheld", "program")


def test_device_counters_read_their_sources() -> None:
    assert (counters.PLACEMENT_REASONS, counters.ROOM_RESULTS) == (PLACEMENTS, ROOM_RESULTS)
    context = SimpleNamespace()
    assert counters.device_values(context, 4) == {
        "agent_runner_device_verify_failures_total": 0,
        "agent_runner_device_metrics_dropped_total": 4,
        "agent_runner_device_outbox_rejected_total": 0,
        "agent_runner_vm_start_failures_total": 0,
        **placement_values({}, {}),
        "agent_runner_operator_github_connects_total": 0,
        "agent_runner_operator_github_connect_failures_total": 0,
        "agent_runner_device_reads_slow_total": 0,
        "agent_runner_github_identity_foreign_total": 0,
        **NO_STARTS,
        "agent_runner_device_loop_stalls_total": 0,
        "agent_runner_device_task_wipe_failures_total": 0,
        **self_check_values({}, None),
    }
    audit.counters(context)[audit.VERIFY_FAILURES] += 3
    env = SimpleNamespace(start_failures=2, placements={"room": 4, "new_vm": 1}, room_checks={"full": 1, "room": 4})
    vars(context)[vm_tasks.MANAGER_KEY] = SimpleNamespace(env=env)
    operator_github.state_for(context).connects += 5
    operator_github.state_for(context).failures += 1
    readwatch.watch_for(context).slow += 2
    github_identity.foreign_counts(context).total += 6  # ADR-628
    # the work VMs without a daemon: only the admission they register with (`Deps.admission`) and the size table of
    # the device's class (`Settings.sizes`, the disk of a pool entry the manager starts from, `WorkVms.pool_gib`) are
    # needed here
    settings = SimpleNamespace(sizes=vm_size.catalogue(vm_size.DEFAULT_CLASS))
    deps = SimpleNamespace(admission=SimpleNamespace(lock=asyncio.Lock(), counters={}), settings=settings)
    workvms = WorkVms(cast(Deps, deps))
    workvms.start_times = StartTimes(
        starts=3, cold=1, seconds={"queue": 0.25, "clone": 12.3456, "boot": 30.0, "ready": 4.0004}, failures=2
    )
    workvms.step_failures = 7
    workvm_service.install(context, workvms)
    # the daemon's check of itself: refused probes by reason
    vars(context)[SELF_CHECK] = SimpleNamespace(
        failures={**dict.fromkeys(SELF_CHECK_REASONS, 0), "threads": 4, "processes": 1},
        restarts={**dict.fromkeys(COUNTED_REASONS, 0), "threads": 2, "metrics_stalled": 1},
    )
    for _ in range(3):
        start_counts.count(context)
    # HOT-44: the items the hub rejected, as the pusher of the sync runtime counts them
    vars(context)[SYNC_RUNTIME] = SimpleNamespace(pusher=SimpleNamespace(rejected=17))
    vars(context)[loopwatch.ATTRIBUTE] = 6  # the `loop_stalled` alerts of `loop-watch` (2026-12-04)
    taskwipe_stats(context).failures += 2  # ADR-776: failed wipes of closed tasks
    assert counters.device_values(context, 0) == {
        "agent_runner_device_verify_failures_total": 3,
        "agent_runner_device_metrics_dropped_total": 0,
        "agent_runner_device_outbox_rejected_total": 17,
        "agent_runner_vm_start_failures_total": 2,
        **placement_values({"room": 4, "new_vm": 1}, {"full": 1, "room": 4}),
        "agent_runner_operator_github_connects_total": 5,
        "agent_runner_operator_github_connect_failures_total": 1,
        "agent_runner_device_reads_slow_total": 2,
        "agent_runner_github_identity_foreign_total": 6,
        "agent_runner_workvm_starts_total": 3,
        "agent_runner_workvm_cold_starts_total": 1,
        "agent_runner_workvm_start_failures_total": 2,
        "agent_runner_device_start_timeouts_total": 3,
        "agent_runner_workvm_start_queue_seconds_total": 0.25,
        "agent_runner_workvm_start_clone_seconds_total": 12.346,
        "agent_runner_workvm_start_boot_seconds_total": 30.0,
        "agent_runner_workvm_start_ready_seconds_total": 4.0,
        "agent_runner_workvm_step_failures_total": 7,
        "agent_runner_device_loop_stalls_total": 6,
        "agent_runner_device_task_wipe_failures_total": 2,
        # the restarts the watchdog of the `metrics` task asked for count with the check's own (2026-12-11)
        **self_check_values({"threads": 4, "processes": 1}, {"threads": 2, "metrics_stalled": 1}),
    }
    assert {counter.name for counter in counters.SESSION_COUNTERS} >= {"agent_runner_session_model_tokens_total"}
    assert (
        Counter(counter.name for counter in counters.SESSION_COUNTERS)["agent_runner_session_model_tokens_total"] == 2
    )


def test_the_guest_services_of_a_vm_are_gauges_for_the_alerts() -> None:
    """HOT-55: `agent-runner-guest-memory-high` and `-growing` watch these gauges; a VM whose guest reports no
    services has no series."""
    from agent_runner.metrics.parsers import GuestService  # noqa: PLC0415

    found = snapshot()
    services = {"control": GuestService(31_000_000, 12), "api": GuestService(22_000_000, 5)}
    found = replace(found, vms=(replace(found.vms[0], guest_services=services), *found.vms[1:]))
    text = textfile.render(textfile.metrics_of(found))
    labels = f'vm="vm-0a1b2c3d",wg="{WG}"'
    assert f'agent_runner_vm_guest_service_memory_bytes{{{labels},service="api"}} 22000000' in text
    assert f'agent_runner_vm_guest_service_memory_bytes{{{labels},service="control"}} 31000000' in text
    assert f'agent_runner_vm_guest_service_threads{{{labels},service="control"}} 12' in text
    assert "# TYPE agent_runner_vm_guest_service_memory_bytes gauge" in text
    series = [line for line in text.splitlines() if line.startswith("agent_runner_vm_guest_service_memory_bytes{")]
    assert len(series) == 2
