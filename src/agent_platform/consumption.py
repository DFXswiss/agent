"""What a task has consumed (ADR-477; 11-agent-access.md section 8.4; twin of `web/src/core/consumption/consumption.ts`
and the task tab "Consumption").

- `task usage --task`: `GET /v1/tasks/{task}/consumption` as the hub sends it - the summary over all the task's
  sessions and work VMs (AI requests and tokens, per model; the real charges `charged_micro_usd` beside the comparison
  value `value_micro_usd` with its bases, never money spent; the runtime; CPU core seconds, mean and peak; memory mean,
  peak and GiB-hours, null when never measured) and the breakdown per session and per work VM - plus `runtime`: the
  sessions' runtime and that of the task's work VMs and dedicated Macs from their sealed `workvm.state` and `mac.state`
  events, opened and verified like the chat (`workvm.workvm_runtime`, `mac.mac_runtime`; the hub never sees them) -
  and `machines`: the test runs and work VM jobs with their waiting and run time, result and reserved size (the cores
  and memory a record of the VM packages names; for an older record of a size name the hub's `sizes`, history), and
  their summary, from the sealed `test.run`, `workvm.run` and `workvm.state`
  events (`agent_platform.machines`, ADR-477 section 6). The reserved capacity is the hub's (`total.equivalent`); a
  reservation is never shown as use. The summary also carries the figures of the web's usage strip, as the hub sends
  them: `cache_tokens` and `context_share` (the current main session's share of its context window), from the same
  hub function as the strip's own figures, so the tool prints what the strip shows. Every session of the breakdown
  carries `subscriptions` beside its per-model figures: the Claude subscriptions that served it, each named
  as the user may read it, the one in use now (or `none` with the session's access) and the tokens no subscription
  holds (`subscriptions.session_served`, ADR-103 section 5; null from an older hub).

The hub's answer carries `equivalent` (ADR-477 section 7), per session and for the task: the USD equivalent at market
prices - the tokens' comparison value plus the reserved vCPUs, memory, disk and Mac time and the network egress, each
at the market price of its time; a quantity without a price is named (`unpriced`) and left out of the total. A
comparison value, never money spent. `market-prices --org`: the market price list with the source of every price
(`GET /v1/orgs/{org}/market-prices`, admins).

An answer of another task, without the summary's counts or its equivalent, with `sizes` that is no object (it may be
absent: a hub of the VM packages names no sizes), or without a list of session rows is `response_invalid`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_platform import mac, machines, subscriptions, testruns, weblinks, workvm
from agent_platform.account import Account, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.eventio import open_all, pull, uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import task_row
from agent_runner.crypto.log.state import WG

COUNTS = ("sessions", "workvms", "requests", "tokens", "value_micro_usd", "charged_micro_usd", "runtime_ms")


PARSERS: dict[str, Callable[[object], dict[str, Any] | None]] = {
    workvm.STATE_KIND: workvm.parse_state,
    mac.STATE_KIND: mac.parse_state,
    testruns.RUN_KIND: testruns.parse_run,
    workvm.RUN_KIND: workvm.parse_run,
}
"""The sealed events of a task's machines, each with the parser of its body."""


def _bodies(account: Account, task: str) -> tuple[dict[str, list[tuple[str, dict[str, Any]]]], dict[str, int]]:
    """Per kind of `PARSERS` the task's valid bodies with the time of their event (verified, in log order), and the
    counts of what was left out."""
    wg = str(task_row(account, task)["wg_id"])
    items, _last = pull(account, wg, {"kinds": ",".join(PARSERS), "task": task})
    events, skipped = open_all(account, find_org(account, wg), (WG, wg), items)
    found: dict[str, list[tuple[str, dict[str, Any]]]] = {kind: [] for kind in PARSERS}
    invalid = locked = 0
    for event in sorted(events, key=lambda item: int(item["seq"])):
        if event.get("locked"):
            locked += 1
            continue
        if event["task"] != task or event["kind"] not in PARSERS:
            skipped += 1  # slipped in by the hub
            continue
        body = PARSERS[event["kind"]](event.get("body"))
        if body is None:
            invalid += 1
            continue
        found[event["kind"]].append((str(event["ts"]), body))
    return found, {"locked": locked, "invalid": invalid, "unverified": skipped}


def task_usage(account: Account, task: str) -> dict[str, Any]:
    """`task usage` (module docstring)."""
    task = uuid_argument(task)
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/consumption")
    total, rows = answer.get("total"), answer.get("sessions")
    if (
        answer.get("task_id") != task
        or not isinstance(rows, list)
        or not all(isinstance(row, dict) for row in rows)
        or not isinstance(total, dict)
        or any(number(total.get(n)) is None for n in COUNTS)
        or not isinstance(total.get("equivalent"), dict)
        or number(total["equivalent"].get("total_micro_usd")) is None
        or not isinstance(answer.get("sizes", {}), dict)
    ):
        raise unverified("response_invalid")
    found, left_out = _bodies(account, task)
    # every state in log order, as the web's `workvmRuntime`: a stopped VM has ended its running time
    vms = [body for _ts, body in found[workvm.STATE_KIND]]
    macs = [body for _ts, body in found[mac.STATE_KIND]]
    now = workvm.now_ms()
    vm_runtime = workvm.workvm_runtime(vms, now)
    measured = machines.measured_workvms(answer.get("workvms"))
    sizes = answer.get("sizes", {})
    names = subscriptions.OwnNames(account)
    shown = [{**row, "subscriptions": subscriptions.session_served(row.get("subscriptions"), names)} for row in rows]
    return {
        **answer,
        "sessions": shown,
        "runtime": {
            "sessions_ms": total["runtime_ms"],
            "workvms_ms": vm_runtime["ms"],
            "workvms": vm_runtime["vms"],
            "macs_ms": mac.mac_runtime(macs, now),
            "macs": len(mac.current(macs)),
            "running": vm_runtime["running"]
            or any(state["state"] == "assigned" for state in mac.current(macs).values()),
        },
        "machines": machines.machines(
            found[testruns.RUN_KIND],
            found[workvm.RUN_KIND],
            found[workvm.STATE_KIND],
            now,
            sizes=sizes,
            measured=measured,
        ),
        **left_out,
    }


def market_prices(account: Account, org: str) -> dict[str, Any]:
    """`market-prices --org` (module docstring): every price with its source, and the one in force per resource."""
    answer = account.call("GET", f"/v1/orgs/{segment(uuid_argument(org))}/market-prices")
    listed, in_force = answer.get("prices"), answer.get("in_force")
    if not isinstance(listed, list) or not isinstance(in_force, dict):
        raise unverified("response_invalid")
    rows = [row for row in listed if isinstance(row, dict) and isinstance(row.get("source"), dict)]
    return {"org_id": org, "currency": "USD", "prices": rows, "in_force": in_force, "invalid": len(listed) - len(rows)}


def _usage(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return weblinks.first(account, args.task, lambda: task_usage(account, args.task))


def _prices(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return market_prices(account, args.org)


def register(tree: Tree) -> None:
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "usage",
        _usage,
        "what the task has consumed: tokens per model, USD equivalent, charges, runtime, CPU, memory, per session",
        example="agent-platform task usage --task <task_id>",
        words=(
            "verbrauch kosten token tokens cpu ram speicher arbeitsspeicher laufzeit kernzeit modell sitzungen"
            " usd gegenwert marktpreis"
            " consumption cost memory runtime core time model sessions usage spend how much equivalent market price"
        ),
        then="agent-platform task charges --task <task_id>",
        trim="first",
    )
    sub.add_argument("--task", required=True)
    sub = tree.command(
        tree.commands,
        "market-prices",
        _prices,
        "the market prices of the USD equivalent with their sources (admins)",
        example="agent-platform market-prices --org <org_id>",
        words="marktpreise preisliste quelle gegenwert market prices price list source equivalent vcpu memory disk",
        trim="first",
    )
    sub.add_argument("--org", required=True)
