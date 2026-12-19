"""Registry of the `_total` counters of 08-monitoring.md section 3 (one place that names every counter, its help text
and where its value comes from).

Device counters are read from the daemon at each sample; the areas that count them keep the numbers themselves:

| Metric | Source |
|---|---|
| `agent_runner_device_verify_failures_total` | `orgs.audit.counters(context)["verify_failures"]` (RUN-03) |
| `agent_runner_device_metrics_dropped_total` | samples older than 48 h dropped before the push (`metrics.outbox`) |
| `agent_runner_device_outbox_rejected_total` | `sync.push.Pusher.rejected`: items the hub refused (HOT-44) |
| `agent_runner_vm_start_failures_total` | `VmEnv.start_failures` of the shared VM manager (VM-02), else 0 |
| `agent_runner_vm_placements_total{reason}` | `VmEnv.placements` of the shared VM manager (HOT-32), else 0 |
| `agent_runner_vm_room_checks_total{result}` | `VmEnv.room_checks` of the shared VM manager (HOT-32), else 0 |
| `agent_runner_device_reads_slow_total` | `sessions.readwatch.watch_for(context).slow` (HOT-46) |
| `agent_runner_device_target_moved_idle_total` | `github.moved_target.counts(context).found` (ADR-497) |
| `agent_runner_github_identity_foreign_total` | `github.identity.foreign_counts(context).total` (ADR-628) |
| `agent_runner_operator_github_connects_total` | `github.operator.state_for(context).connects` (KOR-27) |
| `agent_runner_operator_github_connect_failures_total` | `github.operator.state_for(context).failures` (KOR-27) |
| `agent_runner_workvm_starts_total` | `WorkVms.start_times.starts` (`metrics.workvm`) |
| `agent_runner_workvm_cold_starts_total` | `WorkVms.start_times.cold` (`metrics.workvm`) |
| `agent_runner_device_start_timeouts_total` | `startguard.counts.timeouts(context)` (HOT-42) |
| `agent_runner_workvm_start_failures_total` | `WorkVms.start_times.failures` (`metrics.workvm`, HOT-42) |
| `agent_runner_workvm_start_<phase>_seconds_total` | `WorkVms.start_times.seconds[<phase>]` (`metrics.workvm`) |
| `agent_runner_workvm_step_failures_total` | `WorkVms.step_failures` (`metrics.workvm`) |
| `agent_runner_device_loop_stalls_total` | `loopwatch.stalls(context)`: the `loop_stalled` alerts of `loop-watch` |
| `agent_runner_device_task_wipe_failures_total` | `taskwipe.wipe.stats(context).failures` (ADR-776) |
| `agent_runner_device_self_check_failures_total{reason}` | `SelfCheck.failures[<reason>]` (`selfcheck.check`) |
| `agent_runner_device_self_restarts_total{reason}` | `SelfCheck.restarts[<reason>]`, kept in the store across daemons |

The restarts count also the reasons `metrics_stalled` and `metrics_stuck` the `metrics` watchdog asks for.

Session counters come from the guest's `GET /v1/metrics` (cgroup and journal counts of the guest, contracts/changes/
RUN-15.md); a counter the guest does not send is left out for that session.

Counters live in the daemon's memory: a restart starts them at 0 again, which Prometheus' `rate`/`increase` treat as
a counter reset. The one exception is `agent_runner_device_self_restarts_total`, kept in the store: until the daemon
has read it its value is None and the series is left out of the textfile.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agent_runner.github import identity as github_identity
from agent_runner.github import moved_target
from agent_runner.github import operator as operator_github
from agent_runner.metrics import loopwatch, workvm
from agent_runner.orgs import audit
from agent_runner.selfcheck import check as selfcheck
from agent_runner.sessions import readwatch
from agent_runner.startguard import counts as start_counts
from agent_runner.sync import runtime as sync_runtime
from agent_runner.taskwipe import wipe as taskwipe
from agent_runner.vm import tasks as vm_tasks
from agent_runner.workvm.manager import START_PHASES

PHASE_HELP = {
    "queue": "waiting in the capacity queue for a free slot, RAM and disk",
    "clone": "cloning from the slot's base of the work image",
    "boot": "booting the clone",
    "ready": "until the job helper in the VM answered",
}


@dataclass(frozen=True)
class DeviceCounter:
    name: str
    help: str
    read: Callable[[Any, int], float | None]
    """The value, or None while it is not known (the series is left out)."""
    labels: tuple[tuple[str, str], ...] = ()

    @property
    def key(self) -> str:
        """The key of the value in `device_values`: the name, with the labels for a labelled series."""
        if not self.labels:
            return self.name
        return self.name + "{" + ",".join(f'{label}="{value}"' for label, value in self.labels) + "}"


@dataclass(frozen=True)
class SessionCounter:
    name: str
    help: str
    field: str
    labels: tuple[tuple[str, str], ...] = ()


def _verify_failures(context: Any, _dropped: int) -> int:
    return int(audit.counters(context)[audit.VERIFY_FAILURES])


def _dropped(_context: Any, dropped: int) -> int:
    return dropped


def _vm_start_failures(context: Any, _dropped: int) -> int:
    manager = vars(context).get(vm_tasks.MANAGER_KEY)
    return int(manager.env.start_failures) if manager is not None else 0


def _vm_count(field: str, key: str) -> Callable[[Any, int], int]:
    """A count the shared VM manager keeps by key (`VmEnv.placements`, `VmEnv.room_checks`), else 0."""

    def read(context: Any, _dropped: int) -> int:
        manager = vars(context).get(vm_tasks.MANAGER_KEY)
        return int(getattr(manager.env, field).get(key, 0)) if manager is not None else 0

    return read


PLACEMENT_REASONS = ("preferred", "room", "restart", "replaced", "new_vm", "refused")
"""Reasons of a session placement (`vm.lifecycle`, HOT-32): a preferred VM, a running VM with measured room, a
restarted or replaced stopped VM, a new VM (pool or clone), or refused (`capacity_exhausted` and other refusals)."""
ROOM_RESULTS = ("room", "full", "disk", "unmeasured", "size", "golden", "cordoned", "crowded")
"""Results of the room check of a VM before a placement: room, full (measured), its guest's free disk below
`VM_DISK_FREE_MIN_MIB` (ADR-539), not measured (its guest did not
answer, no room), an older size (takes no new session), an older golden while a newer one is ready (takes no new task;
a running one still does when no VM of the newest golden can be made), closed for new sessions by an operator
(`agent-runner vm cordon`, a requested `vm replace`), crowded by the hub's soft target of open sessions (room, but
held back as the last resort, `vm.density`, ADR-1872)."""


def _start_timeouts(context: Any, _dropped: int) -> int:
    return start_counts.timeouts(context)


def _outbox_rejected(context: Any, _dropped: int) -> int:
    """Outbox items the hub acknowledged as `rejected` (`sync.push.Pusher.rejected`, HOT-44), 0 without a runtime."""
    built = vars(context).get(sync_runtime.ATTRIBUTE)
    return int(built.pusher.rejected) if built is not None else 0


def _reads_slow(context: Any, _dropped: int) -> int:
    return readwatch.watch_for(context).slow


def _operator_connects(context: Any, _dropped: int) -> int:
    return operator_github.state_for(context).connects


def _operator_failures(context: Any, _dropped: int) -> int:
    return operator_github.state_for(context).failures


def _self_check(read_count: Callable[[Any, str], int | None], reason: str) -> Callable[[Any, int], int | None]:
    """A count of one reason of the daemon's check of itself (`selfcheck.check`: refused probes, restarts)."""

    def read(context: Any, _dropped: int) -> int | None:
        return read_count(context, reason)

    return read


DEVICE_COUNTERS = (
    DeviceCounter(
        "agent_runner_device_verify_failures_total",
        "Inbound data the runner refused after verification (events, logs, wraps, requests).",
        _verify_failures,
    ),
    DeviceCounter(
        "agent_runner_device_metrics_dropped_total",
        "Metric samples dropped because they were older than 48 h before they could be pushed to the hub.",
        _dropped,
    ),
    DeviceCounter(
        "agent_runner_device_outbox_rejected_total",
        "Outbox items the hub refused (rejected); the runner log names kind, code and for sessions both states.",
        _outbox_rejected,
    ),
    DeviceCounter(
        "agent_runner_vm_start_failures_total",
        "Failed attempts to clone or start a Lima VM.",
        _vm_start_failures,
    ),
    *(
        DeviceCounter(
            "agent_runner_vm_placements_total",
            "Session placements on workgroup VMs by reason (room measured on a running VM, new VM, refused, ...).",
            _vm_count("placements", reason),
            (("reason", reason),),
        )
        for reason in PLACEMENT_REASONS
    ),
    *(
        DeviceCounter(
            "agent_runner_vm_room_checks_total",
            "Room checks of running or stopped workgroup VMs before a placement by result (room, full, ...).",
            _vm_count("room_checks", result),
            (("result", result),),
        )
        for result in ROOM_RESULTS
    ),
    DeviceCounter(
        "agent_runner_operator_github_connects_total",
        "GitHub connections made with the operator's GitHub token (approved users).",
        _operator_connects,
    ),
    DeviceCounter(
        "agent_runner_operator_github_connect_failures_total",
        "GitHub connections with the operator's GitHub token that failed.",
        _operator_failures,
    ),
    DeviceCounter(
        "agent_runner_device_reads_slow_total",
        "Platform calls of sessions (reads, work VM calls, operation requests) taken or answered more than 30 s late.",
        _reads_slow,
    ),
    DeviceCounter(
        "agent_runner_device_target_moved_idle_total",
        "Turn ends of sessions that named a moved target branch as the reason to wait while GitHub reported no"
        " conflict (ADR-497).",
        moved_target.found_total,
    ),
    DeviceCounter(
        "agent_runner_github_identity_foreign_total",
        "GitHub steps refused because they named another person's own GitHub account than the task owner's (ADR-628).",
        github_identity.foreign_total,
    ),
    DeviceCounter(
        "agent_runner_workvm_starts_total",
        "Work VMs started (from the warm pool or cloned on demand).",
        workvm.starts,
    ),
    DeviceCounter(
        "agent_runner_workvm_cold_starts_total",
        "Work VMs cloned and booted on demand (not from the warm pool).",
        workvm.cold_starts,
    ),
    DeviceCounter(
        "agent_runner_device_start_timeouts_total",
        "Session starts ended because the agent made no progress or took too long (agent_start_timeout).",
        _start_timeouts,
    ),
    DeviceCounter(
        "agent_runner_workvm_start_failures_total",
        "Work VM starts that failed in Lima or in the ready check (new, stopped and pool VMs).",
        workvm.start_failures,
    ),
    *(
        DeviceCounter(
            f"agent_runner_workvm_start_{phase}_seconds_total",
            f"Seconds work VM starts spent {PHASE_HELP[phase]}.",
            workvm.start_seconds(phase),
        )
        for phase in START_PHASES
    ),
    DeviceCounter(
        "agent_runner_workvm_step_failures_total",
        "Steps of the work VM passes (health, idle, reconcile, ...) that failed unexpectedly.",
        workvm.step_failures,
    ),
    DeviceCounter(
        "agent_runner_device_loop_stalls_total",
        "Stalls of the runner's event loop above one second (runner.alert loop_stalled).",
        loopwatch.stalls,
    ),
    DeviceCounter(
        "agent_runner_device_task_wipe_failures_total",
        "Failed attempts to wipe a closed task from the device (runner.alert task_wipe_failed; retried, ADR-776).",
        taskwipe.failures_total,
    ),
    *(
        DeviceCounter(
            "agent_runner_device_self_check_failures_total",
            "Probes of the runner process (a thread, a pipe, a process) the system refused, by reason.",
            _self_check(selfcheck.failures, reason),
            (("reason", reason),),
        )
        for reason in selfcheck.REASONS
    ),
    *(
        DeviceCounter(
            "agent_runner_device_self_restarts_total",
            "Times the runner ended itself for a restart by reason, over all daemons of the device (stored).",
            _self_check(selfcheck.restarts, reason),
            (("reason", reason),),
        )
        for reason in selfcheck.COUNTED_REASONS
    ),
)

TOKENS_HELP = "Model tokens of the session (input: input and cache tokens, output: output and thinking tokens)."
SESSION_COUNTERS = (
    SessionCounter("agent_runner_session_io_read_bytes_total", "Bytes read by the session unit.", "io_read_bytes"),
    SessionCounter("agent_runner_session_io_write_bytes_total", "Bytes written by the session unit.", "io_write_bytes"),
    SessionCounter("agent_runner_session_oom_kills_total", "Processes of the session killed for memory.", "oom_kills"),
    SessionCounter("agent_runner_session_hook_denies_total", "Hook denies and blocks of the session.", "hook_denies"),
    SessionCounter("agent_runner_session_hook_errors_total", "Hook handler failures of the session.", "hook_errors"),
    SessionCounter(
        "agent_runner_session_sandbox_denials_total",
        "Failed tool calls of the session whose result names a kernel refusal (EACCES/EPERM).",
        "sandbox_denials",
    ),
    SessionCounter(
        "agent_runner_session_egress_denied_total", "Refused egress packets of the session.", "egress_denied"
    ),
    SessionCounter(
        "agent_runner_session_model_tokens_total", TOKENS_HELP, "model_input_tokens", (("direction", "input"),)
    ),
    SessionCounter(
        "agent_runner_session_model_tokens_total", TOKENS_HELP, "model_output_tokens", (("direction", "output"),)
    ),
)


def device_values(context: Any, dropped: int) -> dict[str, float | None]:
    return {counter.key: counter.read(context, dropped) for counter in DEVICE_COUNTERS}
