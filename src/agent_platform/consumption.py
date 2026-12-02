"""What a task has consumed (ADR-477; 11-agent-access.md section 8.4; twin of `web/src/core/consumption/consumption.ts`
and the task tab "Consumption").

- `task usage --task`: `GET /v1/tasks/{task}/consumption` as the hub sends it - the summary over all the task's
  sessions and work VMs (AI requests and tokens, per model; the real charges `charged_micro_usd` beside the comparison
  value `value_micro_usd` with its bases, never money spent; the runtime; CPU core seconds, mean and peak; memory mean,
  peak and GiB-hours, null when never measured) and the breakdown per session and per work VM - plus `runtime`: the
  sessions' runtime and that of the task's work VMs and dedicated Macs from their sealed `workvm.state` and `mac.state`
  events, opened and verified like the chat (`workvm.workvm_runtime`, `mac.mac_runtime`; the hub never sees them).

An answer of another task or without the summary's counts is `response_invalid`. CPU and memory have no price: the
tool converts neither into money.
"""

from __future__ import annotations

from typing import Any

from agent_platform import mac, workvm
from agent_platform.account import Account, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.eventio import open_all, pull, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import task_row
from agent_runner.crypto.log.state import WG

COUNTS = ("sessions", "workvms", "requests", "tokens", "value_micro_usd", "charged_micro_usd", "runtime_ms")


def _states(account: Account, task: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """The task's work VM and Mac states (verified, in log order) and the counts of what was left out."""
    wg = str(task_row(account, task)["wg_id"])
    items, _last = pull(account, wg, {"kinds": f"{workvm.STATE_KIND},{mac.STATE_KIND}", "task": task})
    events, skipped = open_all(account, find_org(account, wg), (WG, wg), items)
    vms: list[dict[str, Any]] = []
    macs: list[dict[str, Any]] = []
    invalid = locked = 0
    for event in sorted(events, key=lambda found: int(found["seq"])):
        if event.get("locked"):
            locked += 1
            continue
        if event["task"] != task or event["kind"] not in (workvm.STATE_KIND, mac.STATE_KIND):
            skipped += 1  # slipped in by the hub
            continue
        is_vm = event["kind"] == workvm.STATE_KIND
        state = (workvm.parse_state if is_vm else mac.parse_state)(event.get("body"))
        if state is None:
            invalid += 1
            continue
        (vms if is_vm else macs).append(state)
    return vms, macs, {"locked": locked, "invalid": invalid, "unverified": skipped}


def task_usage(account: Account, task: str) -> dict[str, Any]:
    """`task usage` (module docstring)."""
    task = uuid_argument(task)
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/consumption")
    total = answer.get("total")
    if (
        answer.get("task_id") != task
        or not isinstance(total, dict)
        or any(number(total.get(n)) is None for n in COUNTS)
    ):
        raise unverified("response_invalid")
    vms, macs, left_out = _states(account, task)
    now = workvm.now_ms()
    vm_runtime = workvm.workvm_runtime(vms, now)
    return {
        **answer,
        "runtime": {
            "sessions_ms": total["runtime_ms"],
            "workvms_ms": vm_runtime["ms"],
            "workvms": vm_runtime["vms"],
            "macs_ms": mac.mac_runtime(macs, now),
            "macs": len(mac.current(macs)),
            "running": vm_runtime["running"]
            or any(state["state"] == "assigned" for state in mac.current(macs).values()),
        },
        **left_out,
    }


def _usage(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_usage(account, args.task)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "usage",
        _usage,
        "what the task has consumed: tokens per model, charges and comparison value, runtime, CPU, memory, per session",
        example="agent-platform task usage --task <task_id>",
        words=(
            "verbrauch kosten token tokens cpu ram speicher arbeitsspeicher laufzeit kernzeit modell sitzungen"
            " consumption cost memory runtime core time model sessions usage spend how much"
        ),
        then="agent-platform task charges --task <task_id>",
        trim="first",
    )
    sub.add_argument("--task", required=True)
