"""What a task has consumed (ADR-477; 11-agent-access.md section 8.4; twin of `web/src/core/consumption/consumption.ts`
and the task tab "Consumption").

- `task usage --task`: `GET /v1/tasks/{task}/consumption` as the hub sends it - the summary over all the task's
  sessions and work VMs (AI requests and tokens, per model; the real charges `charged_micro_usd` beside the comparison
  value `value_micro_usd` with its bases, never money spent; the runtime; CPU core seconds, mean and peak; memory mean,
  peak and GiB-hours, null when never measured) and the breakdown per session and per work VM - plus `runtime`: the
  sessions' runtime and that of the task's work VMs and dedicated Macs from their sealed `workvm.state` and `mac.state`
  events, opened and verified like the chat (`workvm.workvm_runtime`, `mac.mac_runtime`; the hub never sees them) -
  and `machines`: the test runs and work VM jobs with their waiting and run time, result and reserved size, and their
  summary with the reserved core-hours and GiB-hours, from the sealed `test.run`, `workvm.run` and `workvm.state`
  events (`agent_platform.machines`, ADR-477 section 6). A reservation is never shown as use.

The hub's answer carries `equivalent` (ADR-477 section 7), per session and for the task: the USD equivalent at market
prices - the tokens' comparison value plus the reserved vCPUs, memory, disk and Mac time and the network egress, each
at the market price of its time; a quantity without a price is named (`unpriced`) and left out of the total. A
comparison value, never money spent. `market-prices --org`: the market price list with the source of every price
(`GET /v1/orgs/{org}/market-prices`, admins).

`cost-warning --org`: the thresholds of the cost warning (`GET /v1/orgs/{org}/cost-warning`): the task owner gets the
notification `task.cost` once a task's USD equivalent or its model requests reach one; each says whether it is the
platform's default (150 USD, 2,000 requests). An admin changes them with `--usd <USD>`, `--requests <count>` or
`--default usd|requests` (`PUT`, the other threshold kept as it is).

An answer of another task or without the summary's counts or its equivalent is `response_invalid`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from agent_platform import mac, machines, testruns, workvm
from agent_platform.account import Account, unverified
from agent_platform.billing import number
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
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
    total = answer.get("total")
    if (
        answer.get("task_id") != task
        or not isinstance(total, dict)
        or any(number(total.get(n)) is None for n in COUNTS)
        or not isinstance(total.get("equivalent"), dict)
        or number(total["equivalent"].get("total_micro_usd")) is None
    ):
        raise unverified("response_invalid")
    found, left_out = _bodies(account, task)
    # every state in log order, as the web's `workvmRuntime`: a stopped VM has ended its running time
    vms = [body for _ts, body in found[workvm.STATE_KIND]]
    macs = [body for _ts, body in found[mac.STATE_KIND]]
    now = workvm.now_ms()
    vm_runtime = workvm.workvm_runtime(vms, now)
    measured = machines.measured_workvms(answer.get("workvms"))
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
        "machines": machines.machines(
            found[testruns.RUN_KIND], found[workvm.RUN_KIND], found[workvm.STATE_KIND], now, measured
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


WARNING_KEYS = ("usd_micro", "requests", "usd_micro_default", "requests_default")
MICRO = Decimal(1_000_000)


def _warning(answer: dict[str, Any]) -> dict[str, Any]:
    """The thresholds of a cost-warning answer (`response_invalid` without their form)."""
    found = {key: answer.get(key) for key in WARNING_KEYS}
    valid = all(isinstance(found[key], int) and not isinstance(found[key], bool) for key in WARNING_KEYS[:2]) and all(
        isinstance(found[key], bool) for key in WARNING_KEYS[2:]
    )
    if not valid:
        raise unverified("response_invalid")
    return found


def _micro_usd(value: str) -> int:
    """USD (`150`, `12.5`) as positive micro-USD; `invalid_argument` otherwise."""
    try:
        amount = Decimal(value) * MICRO
    except InvalidOperation:
        raise PlatformError("invalid_argument") from None
    if not amount.is_finite() or amount != amount.to_integral_value() or amount < 1:
        raise PlatformError("invalid_argument")
    return int(amount)


def cost_warning(
    account: Account, org: str, *, usd: str | None = None, requests: int | None = None, default: Sequence[str] = ()
) -> dict[str, Any]:
    """`cost-warning --org` (module docstring): the thresholds of the cost warning; with `--usd`, `--requests` or
    `--default usd|requests` an admin changes them (`PUT`, the unchanged threshold kept as it is)."""
    path = f"/v1/orgs/{segment(uuid_argument(org))}/cost-warning"
    current = _warning(account.call("GET", path))
    if usd is None and requests is None and not default:
        return {"org_id": org, **current}
    if (
        (requests is not None and requests < 1)
        or (usd is not None and "usd" in default)
        or (requests is not None and "requests" in default)
    ):
        raise PlatformError("invalid_argument")
    body = {
        "usd_micro": None if current["usd_micro_default"] else current["usd_micro"],
        "requests": None if current["requests_default"] else current["requests"],
    }
    if usd is not None:
        body["usd_micro"] = _micro_usd(usd)
    if requests is not None:
        body["requests"] = requests
    for name in default:
        body["usd_micro" if name == "usd" else "requests"] = None
    return {"org_id": org, **_warning(account.call("PUT", path, body))}


def _cost_warning(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return cost_warning(account, args.org, usd=args.usd, requests=args.requests, default=args.default or ())


def _usage(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return task_usage(account, args.task)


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
    sub = tree.command(
        tree.commands,
        "cost-warning",
        _cost_warning,
        "when a task owner is warned that a task gets expensive: USD equivalent, model requests (admins change it)",
        example="agent-platform cost-warning --org <org_id> [--usd 150] [--requests 2000] [--default usd|requests]",
        words=(
            "kostenwarnung warnung teuer schwelle grenze anfragen gegenwert"
            " cost warning expensive threshold limit requests equivalent notify"
        ),
        trim="first",
    )
    sub.add_argument("--org", required=True)
    sub.add_argument("--usd", help="the threshold of the USD equivalent, in USD")
    sub.add_argument("--requests", type=int, help="the threshold of the model requests")
    sub.add_argument("--default", action="append", choices=("usd", "requests"), help="back to the platform's default")
