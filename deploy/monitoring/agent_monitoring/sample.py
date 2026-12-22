"""A sample textfile written by the runner's own renderer (`agent_runner.metrics.textfile`), for the test stack.

    python -m agent_monitoring.sample --dir DIR [--capacity-low] [--interval S --count N]

The snapshot has one device, a running VM with a working and an ended session, a pool VM whose probe failed, a
stopped VM, four work VM slots and one subscription that cannot be measured, so every metric of the table of
08-monitoring.md section 3 (with the ADR-042 name of the slot total and a daily model spend) has at least one series.
`--capacity-low` leaves no VM slot free (`agent_runner_device_capacity_low 1`) and puts the running VM below its memory
reserve (`agent_runner_vm_memory_alarm 1`) and its free disk minimum (`agent_runner_vm_disk_low 1`). The file is written
like the runner
writes it (`write_atomic`: temp file, mode 0644, `rename`), once, or `--count` times every `--interval` seconds with a
fresh timestamp and growing counters.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from agent_runner.github.quota import Sample
from agent_runner.metrics import counters, textfile, vmdisk
from agent_runner.metrics.device import DeviceValues
from agent_runner.metrics.memory import VmMemory, judge
from agent_runner.metrics.parsers import GuestService
from agent_runner.metrics.session import SessionEntry
from agent_runner.metrics.snapshot import DeviceEntry, Snapshot, VmEntry
from agent_runner.quota.need import Need
from agent_runner.selfcheck.check import COUNTED_REASONS as SELF_RESTART_REASONS
from agent_runner.selfcheck.check import REASONS as SELF_CHECK_REASONS
from agent_runner.sessions.gate import QueueState
from agent_runner.store.pool import PoolStats
from agent_runner.sync.http import LaneStats
from agent_runner.vm.capacity import Capacity
from agent_runner.workvm.manager import SlotState

WG = "01930002-0000-7000-8000-00000000000a"
SUBSCRIPTION = "01930099-0000-7000-8000-0000000000c1"
WORKING = "01a1ee56-5e00-7003-8f1b-340691d99f03"
ENDED = "01a1ee56-5e00-7003-8f1b-340691d99f04"
RUNNING_VM, POOL_VM, STOPPED_VM = "vm-0a1b2c3d", "vm-0000beef", "vm-0000dead"
GIB = 1024**3
SPEND = {"day": 1.25}


def snapshot(wall: float, step: int = 0, capacity_low: bool = False) -> Snapshot:
    """The sample at Unix time `wall`; counters grow with `step`."""
    capacity = Capacity(
        budget_mib=65536,
        used_mib=16384,
        slots_total=8,
        slots_free=0 if capacity_low else 6,
        pool_ready=1,
        # the RAM a new VM may take (HOT-50): none when the capacity is low, else what the free slots need
        room_mib=0 if capacity_low else 49152,
        room_now_mib=0 if capacity_low else 49152,
    )
    device = DeviceEntry(
        values=DeviceValues(1.5, 10 * GIB, 32 * GIB, 100 * GIB, 1000 * GIB, 5, 6, 3600, True),
        capacity=capacity,
        hub_connected=True,
        sync_fatal=False,
        backlog=3,
        counters={
            "agent_runner_device_verify_failures_total": 2,
            "agent_runner_device_metrics_dropped_total": 0,
            "agent_runner_device_outbox_rejected_total": 0,
            "agent_runner_vm_start_failures_total": 1,
            "agent_runner_operator_github_connects_total": 0,
            "agent_runner_operator_github_connect_failures_total": 0,
            "agent_runner_device_reads_slow_total": 0,
            "agent_runner_device_loop_stalls_total": 2 + step,
            "agent_runner_device_task_wipe_failures_total": 0,
            "agent_runner_device_target_moved_idle_total": 0,
            "agent_runner_github_identity_foreign_total": 0,
            "agent_runner_workvm_starts_total": 3 + step,
            "agent_runner_workvm_cold_starts_total": 1 + step,
            "agent_runner_workvm_start_failures_total": 0,
            "agent_runner_device_start_timeouts_total": 0,
            "agent_runner_workvm_start_queue_seconds_total": 0.5 + 2.0 * step,
            "agent_runner_workvm_start_clone_seconds_total": 12.25 + 12.0 * step,
            "agent_runner_workvm_start_boot_seconds_total": 30.0 + 25.0 * step,
            "agent_runner_workvm_start_ready_seconds_total": 4.125 + 4.0 * step,
            "agent_runner_workvm_step_failures_total": 0,
            # every reason of the daemon's check of itself, none refused
            **{
                f'agent_runner_device_self_check_failures_total{{reason="{reason}"}}': 0
                for reason in SELF_CHECK_REASONS
            },
            **{f'agent_runner_device_self_restarts_total{{reason="{reason}"}}': 0 for reason in SELF_RESTART_REASONS},
            # every placement reason and room check result (HOT-32): sessions in a VM with room, one full VM
            **{
                f'agent_runner_vm_placements_total{{reason="{reason}"}}': {"room": 7 + step, "new_vm": 2}.get(reason, 0)
                for reason in counters.PLACEMENT_REASONS
            },
            **{
                f'agent_runner_vm_room_checks_total{{result="{result}"}}': {"room": 7 + step, "full": 1}.get(result, 0)
                for result in counters.ROOM_RESULTS
            },
        },
        threads=180 + step,
        memory_bytes=(400 + step) * 1024**2,
    )
    running = VmEntry(
        vm_id=RUNNING_VM,
        wg_id=WG,
        state="running",
        probe_ok=True,
        cpu_ratio=0.75,
        memory_bytes=1_500_000_000,
        memory_limit_bytes=8 * GIB,
        disk_used_bytes=3 * GIB,
        disk_limit_bytes=20 * GIB,
        uptime_seconds=120 + 15 * step,
        net_rx_bytes=1000 + 4096 * step,
        net_tx_bytes=2000 + 2048 * step,
        sessions={"working": 1, "stopped": 1},
        # the memory inside the VM (08-monitoring.md section 1.1): enough reserve, or with `capacity_low` below its
        # reserve and alarmed (the alert `agent-runner-vm-memory`)
        memory=judge(
            VmMemory(
                total_bytes=8 * GIB,
                available_bytes=(GIB // 2) if capacity_low else 3 * GIB,
                free_bytes=GIB // 4,
                swap_total_bytes=0,
                psi_some_avg10=0.0,
                psi_some_avg60=0.0,
                psi_full_avg10=0.0,
                psi_full_avg60=0.0,
                oom_kills=0,
            ),
            oom_recent=False,
        ),
        guest_services={"control": GuestService(60_000_000 + 1000 * step, 30), "api": GuestService(30_000_000, 6)},
        # the free disk inside the VM (ADR-539): 12 GiB of 20, or with `capacity_low` below the minimum of 5 GiB and
        # alarmed (the alert `agent-runner-vm-disk-low`)
        disk=vmdisk.Judged(free_bytes=(GIB if capacity_low else 12 * GIB), total_bytes=20 * GIB, min_bytes=5 * GIB),
    )
    pool = replace(
        running,
        vm_id=POOL_VM,
        wg_id=None,
        state="pool",
        probe_ok=False,
        sessions={},
        memory=None,
        guest_services={},
        disk=None,
    )
    stopped = replace(
        running,
        vm_id=STOPPED_VM,
        state="stopped",
        probe_ok=None,
        cpu_ratio=None,
        memory_bytes=None,
        disk_used_bytes=None,
        uptime_seconds=None,
        net_rx_bytes=None,
        net_tx_bytes=None,
        sessions={},
        memory=None,
        disk=None,
    )
    values: dict[str, int | None] = {
        "cpu_usage_usec": 2_500_000,
        "mem_current_bytes": 734_003_200,
        "mem_max_bytes": 4 * GIB,
        "io_read_bytes": 1_052_672 + 8192 * step,
        "io_write_bytes": 4_194_304 + 16384 * step,
        "workspace_bytes": 123_456,
        "oom_kills": 1,
        "hook_denies": 2,
        "hook_errors": 0,
        "sandbox_denials": 1,
        "egress_denied": 9,
        "model_input_tokens": 1200 + 100 * step,
        "model_output_tokens": 300 + 25 * step,
    }
    sessions = (
        SessionEntry(WORKING, RUNNING_VM, "working", 300 + 15 * step, 0.5, values, True, False),
        SessionEntry(ENDED, RUNNING_VM, "stopped", 60, None, values, False, True),
    )
    at = datetime.fromtimestamp(wall, UTC)
    slots = SlotState(
        total=4,
        held=4 if capacity_low else 2,
        free=0 if capacity_low else 2,
        stopped=1,
        waiting=0,
        memory_free_mib=0 if capacity_low else 16384,
        cpu_load=0.25,
        disk_used_gib=150,
        kinds={"session": (1, 0), "work": (2, 0), "ci": (0, 0)},
        cpu_idle_cores=6.5,
    )
    store = (
        PoolStats(name="agent-runner", size=45, in_use=6, idle=2, waiting=0, timeouts=0, retired=3 + step),
        PoolStats(name="agent-runner-read", size=8, in_use=1, idle=2, waiting=0, timeouts=0, retired=0),
    )
    return Snapshot(
        wall=wall,
        at=at,
        device=device,
        vms=(running, pool, stopped),
        sessions=sessions,
        workvm_slots=slots,
        store=store,
        starts=QueueState(running=1 if step else 0, waiting=0, longest_wait_s=0.0),
        # GitHub's quota of one account (HOT-52): requests of a task's operation and of the conflict watch (type `keeper`)
        github=Sample(
            calls=(("github.commit", "contents", "counted", 4 + step), ("keeper", "pulls", "not_modified", 9 + step)),
            sessions=((WORKING, 4 + step),),
            budgets=(("account:1001", "core", 5000, 4987 - step, wall + 1800.0),),
            fallbacks=(("GET /repos/{r}/commits/*/check-runs", 1 + step),),  # ADR-798 addendum 1
            webhooks=(("events", 12 + step),),
            owners=(("keeper", "yes", 7 + step), ("keeper", "no", 2)),  # ADR-2032 S0: by the owner's hook
        ),
        # the lanes of the hub client (c92f3ca0): steering requests in flight, a bulk lane that rebuilt its pool once
        hub=(
            LaneStats("control", 2 + step, 100, 0, 0.0, 0, 0, 0),
            LaneStats("bulk", 1, 8, 0, 0.0, 3, 1, 1),
        ),
    )


def write(directory: Path, wall: float, step: int = 0, capacity_low: bool = False) -> Path:
    metrics = textfile.metrics_of(snapshot(wall, step, capacity_low), spend=SPEND, unmeasurable=unmeasurable(wall))
    return textfile.write_atomic(directory, textfile.render(metrics))


def unmeasurable(wall: float) -> list[tuple[str, float, Need]]:
    """One subscription that has not been measurable for ten minutes: its login waits for a check for humans."""
    return [(SUBSCRIPTION, wall - 600.0, Need("token_expired", "human_check"))]


def run(
    directory: Path,
    *,
    capacity_low: bool,
    count: int,
    interval: float,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    path = write(directory, clock(), 0, capacity_low)
    for step in range(1, count):
        sleep(interval)
        path = write(directory, clock(), step, capacity_low)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_monitoring.sample", description=__doc__.splitlines()[0])
    parser.add_argument("--dir", type=Path, required=True, help="the runner's TEXTFILE_DIR (must exist)")
    parser.add_argument("--capacity-low", action="store_true", help="no free VM slot")
    parser.add_argument("--count", type=int, default=1, help="number of writes (default 1)")
    parser.add_argument("--interval", type=float, default=15.0, help="seconds between writes (default 15)")
    args = parser.parse_args(argv)
    path = run(args.dir, capacity_low=args.capacity_low, count=max(args.count, 1), interval=args.interval)
    print(f"sample: wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
