"""Credit and usage charges (11-agent-access.md section 8.4, 12-billing.md sections 6 and 9, ADR-062; twin of
`web/src/core/billing/billing.ts`, the page "Credit and usage" of the organization and the task tab "Costs").

- `billing --org`: `GET /v1/orgs/{org}/billing`: the balance, whether the credit is used up (`exhausted`) and whether
  billing is active (a price list is in force), the customer prices the hub computed for that list
  (`price_list.customer`: per million tokens after the factor of the platform access, per package of 1 CPU core,
  2 GiB RAM and 15 GiB disk and hour, RAM and disk included, `package_usd_per_hour`, and the hour of a dedicated Mac,
  `mac_usd_per_hour`, the price of `mac_packages` packages, both as the hub derived them; an older list's per-size
  hours without the `default` size still show as history), the credit history and the consumption per day and per
  workgroup of the last 30 days, each row with the hub's `total_micro_usd`. A credit of kind `referral` (ADR-1104)
  names the referred customers as `referral_invite_ids`: the platform user invitations the reader's organization
  created.
- `task charges --task`: `GET /v1/tasks/{task}/charges`: the charges of the task per session (model tokens and VM
  runtime) and the total.

Both show `people` when the hub sends it (ADR-083 section 2): the consumption per person who triggered it, `user_id`
null for unattributed consumption; the charges stay booked to the organization. A hub without it sends no `people`
and the tool shows none.

Amounts are micro-USD as the hub sends them. An answer the web client would call malformed (no finite balance, no
boolean `exhausted`/`billing_active`, no finite total) is `response_invalid`; rows that do not have the web's form are
left out, as the web leaves them out. There is no payment and no top-up: the operator adds credit, the tool only reads.
A hub of an older release has no billing routes and answers `not_found`.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from agent_platform import weblinks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment

CONSUMPTION = ("tokens_micro_usd", "runtime_micro_usd", "total_micro_usd", "tokens", "runtime_ms")


def number(value: object) -> float | None:
    """A finite JSON number (`num` of the web: a boolean or a string is none)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        return None
    return value


def consumption(row: dict[str, Any]) -> dict[str, float] | None:
    found = {name: number(row.get(name)) for name in CONSUMPTION}
    return None if any(value is None for value in found.values()) else {k: v for k, v in found.items() if v is not None}


def _rows(value: object, make: Callable[[dict[str, Any]], dict[str, Any] | None]) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    made = (make(row) for row in value if isinstance(row, dict))
    return [row for row in made if row is not None]


def _keyed(key: str, out: str) -> Callable[[dict[str, Any]], dict[str, Any] | None]:
    """A consumption row named by the text field `key` (shown as `out`), with the hub's total."""

    def make(row: dict[str, Any]) -> dict[str, Any] | None:
        found = consumption(row)
        if found is None or not isinstance(row.get(key), str):
            return None
        return {out: row[key], **found}

    return make


def _person(row: dict[str, Any]) -> dict[str, Any] | None:
    """A `charge_person` row with the hub's total (`user_id` a text or null)."""
    found = consumption(row)
    user = row.get("user_id")
    if found is None or not (user is None or isinstance(user, str)):
        return None
    return {"user_id": user, **found}


def _people(answer: dict[str, Any]) -> dict[str, Any]:
    """`{"people": [...]}` when the hub sent the list, else nothing."""
    listed = answer.get("people")
    return {"people": _rows(listed, _person)} if isinstance(listed, list) else {}


def _record(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _token_price(row: dict[str, Any]) -> dict[str, Any] | None:
    given = (number(row.get("input_usd_per_million")), number(row.get("output_usd_per_million")))
    if not isinstance(row.get("model"), str) or given[0] is None or given[1] is None:
        return None
    return {"model": row["model"], "input_usd_per_million": given[0], "output_usd_per_million": given[1]}


def _hourly(row: dict[str, Any]) -> dict[str, Any] | None:
    usd = number(row.get("usd_per_hour"))
    return None if not isinstance(row.get("size"), str) or usd is None else {"size": row["size"], "usd_per_hour": usd}


def customer_prices(customer: object) -> dict[str, Any]:
    """The customer prices the hub computed for the price list in force (`price_list.customer`, `customerPrices` of
    the web): USD per million tokens per model; the runtime price of one package of 1 CPU core, 2 GiB RAM and 15 GiB
    disk per hour, RAM and disk included (`per_package_hour`, price list key `runtime.per_package_hour`, owner rule
    of 2026-12-14; null for a list without it); the hour of a dedicated Mac (`mac_usd_per_hour`, the price of
    `mac_packages` packages - both as the hub derived them, null when it names none) and the hourly rows the hub names
    besides them (the per-size prices of an older list, history); malformed rows are left out. Nothing is computed
    here (rule E-58): every figure is the hub's."""
    found = _record(customer)
    packages = found.get("mac_packages")
    return {
        "token_prices": _rows(found.get("tokens"), _token_price),
        "package_usd_per_hour": number(found.get("per_package_hour")),
        "mac_usd_per_hour": number(found.get("mac_usd_per_hour")),
        "mac_packages": packages if type(packages) is int and packages > 0 else None,
        "hourly": _rows(found.get("hourly"), _hourly),
    }


def _credit(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row.get("at"), str) or not isinstance(row.get("kind"), str):
        return None
    invites = _record(row.get("referral")).get("invite_ids")
    named = [invite for invite in invites if isinstance(invite, str)] if isinstance(invites, list) else []
    return {
        "at": row["at"],
        "kind": row["kind"],
        "amount_micro_usd": number(row.get("amount_micro_usd")),
        "balance_micro_usd": number(row.get("balance_micro_usd")),
        "reason": row["reason"] if isinstance(row.get("reason"), str) else None,
        **({"referral_invite_ids": named} if named else {}),
    }


def org_billing(account: Account, org: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/orgs/{segment(uuid_argument(org))}/billing")
    balance = number(answer.get("balance_micro_usd"))
    exhausted, active = answer.get("exhausted"), answer.get("billing_active")
    if balance is None or not isinstance(exhausted, bool) or not isinstance(active, bool):
        raise unverified("response_invalid")
    listed = answer.get("price_list") if isinstance(answer.get("price_list"), dict) else None
    return {
        "org_id": org,
        "balance_micro_usd": balance,
        "exhausted": exhausted,
        "billing_active": active,
        "price_list_version": None if listed is None else number(listed.get("version")),
        **customer_prices(None if listed is None else listed.get("customer")),
        "credits": _rows(answer.get("credits"), _credit),
        "days": _rows(answer.get("days"), _keyed("day", "day")),
        "workgroups": _rows(answer.get("workgroups"), _keyed("wg_id", "wg_id")),
        **_people(answer),
    }


def task_charges(account: Account, task: str) -> dict[str, Any]:
    answer = account.call("GET", f"/v1/tasks/{segment(uuid_argument(task))}/charges")
    total = number(answer.get("total_micro_usd"))
    if total is None:
        raise unverified("response_invalid")
    return {
        "task_id": task,
        "total_micro_usd": total,
        "sessions": _rows(answer.get("sessions"), _keyed("session_id", "session_id")),
        **_people(answer),
    }


def _billing(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return org_billing(account, args.org)


def _charges(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return weblinks.first(account, args.task, lambda: task_charges(account, args.task))


def register(tree: Tree) -> None:
    text = "an org's credit balance, prices, credit history and consumption (amounts in micro-USD)"
    sub = tree.command(
        tree.commands,
        "billing",
        _billing,
        text,
        example="agent-platform billing --org <org_id>",
        words=(
            "abrechnung guthaben rechnung kosten monat monatlich preise verbrauch credit balance invoice prices usage "
            "cost month monthly micro-usd"
        ),
        trim="first",
    )
    sub.add_argument("--org", required=True)
    group = tree.group("task", "tasks (sealed and opened on this computer)")
    sub = tree.command(
        group,
        "charges",
        _charges,
        "the task's charges per session and the total",
        example="agent-platform task charges --task <task_id>",
        words="kosten aufgabenkosten tokens laufzeit preis cost price spend usage",
        trim="first",
    )
    sub.add_argument("--task", required=True)
