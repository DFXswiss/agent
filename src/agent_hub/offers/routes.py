"""The public VM offers: `GET /v1/public/vm-offers` (anon; rule E-83 point 8, ADR-1085 D14; 03-api.md section 4.1).

Without sign-in the route answers what the public page shows and computes nothing of its own (rule E-58):

- `offers`: the twelve sizes of the class sold, M6 (`agent_hub.vm_size.catalogue`), each with its cores, RAM, disk and
  price per hour - its packages times `PER_PACKAGE_HOUR`; class M5, the operator's own workspace devices, is never
  offered (owner decision of 2026-12-14);
- `mac`: a dedicated Mac, a whole Mac mini, at `MAC_PACKAGES` packages per hour;
- `estimate`, only with both query parameters `agent_memory_gib` (the RAM one agent needs, 1 to 24) and `agents` (1 to
  `AGENTS_MAX`): each agent in a VM of its own of the fewest packages whose RAM holds it, their packages and their cost
  per hour and per month of `HOURS_PER_MONTH` hours; one parameter without the other, or a value outside its range, is
  `400 request_invalid` with the pointer of the parameter.

The prices are those of the price list `docs/platform/billing/price-list-2026-12-14.json` (ADR-1085 D11), kept here as
`PER_PACKAGE_HOUR` and `MAC_PACKAGES` (the docs directory is not installed with the package; a test compares them):
the page advertises them although billing is off and no price list is in force; `billing_active` says whether one is
in force now. Runtime is billed per millisecond (`billed_per`, `agent_hub.billing.prices.runtime_charge`).
"""

from __future__ import annotations

import asyncio
import math
from decimal import Decimal
from typing import Any

from agent_hub import vm_size
from agent_hub.billing import credit
from agent_hub.errors import HubError
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter

router = HubRouter()
PER_PACKAGE_HOUR = Decimal("0.072")
"""USD per package of class M6 and hour of the price list of 2026-12-14."""
MAC_PACKAGES = 12
"""The packages one hour of a dedicated Mac costs in that list."""
HOURS_PER_MONTH = 730
"""The hours of an average month (8760 / 12) of the estimate."""
AGENTS_MAX = 10_000
"""The most agents an estimate takes (an integer bound of the calculator)."""


def _usd(value: Decimal) -> float:
    return float(round(value, 6))


def _number(text: str | None, name: str, low: int, high: int) -> int | None:
    """A query parameter of the estimate: a decimal integer in `[low, high]`, None when absent."""
    if text is None:
        return None
    if not text.isascii() or not text.isdigit() or len(text) > 6 or not low <= int(text) <= high:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return int(text)


def estimate(agent_memory_gib: int, agents: int) -> dict[str, Any]:
    """The cost of `agents` agents of `agent_memory_gib` GiB each, every one in a VM of its own (module docstring)."""
    per_gib = vm_size.CLASSES[vm_size.SOLD].memory_mib_per_core // 1024
    per_agent = max(vm_size.MIN_CPUS, math.ceil(agent_memory_gib / per_gib))
    packages = per_agent * agents
    hourly = packages * PER_PACKAGE_HOUR
    return {
        "agent_memory_gib": agent_memory_gib,
        "agents": agents,
        "cpus_per_agent": per_agent,
        "packages": packages,
        "usd_per_hour": _usd(hourly),
        "usd_per_month": _usd(hourly * HOURS_PER_MONTH),
        "hours_per_month": HOURS_PER_MONTH,
    }


def offers(active: bool, memory: int | None, agents: int | None) -> dict[str, Any]:
    """The body of the route (module docstring); `active`: a price list is in force now."""
    answer: dict[str, Any] = {
        "vm_class": vm_size.SOLD,
        "currency": "USD",
        "per_package_hour": _usd(PER_PACKAGE_HOUR),
        "billed_per": "millisecond",
        "billing_active": active,
        "offers": [
            {"cpus": cpus, "memory_mib": memory_mib, "disk_gib": disk, "usd_per_hour": _usd(cpus * PER_PACKAGE_HOUR)}
            for cpus, memory_mib, disk in vm_size.catalogue(vm_size.SOLD)
        ],
        "mac": {"packages": MAC_PACKAGES, "usd_per_hour": _usd(MAC_PACKAGES * PER_PACKAGE_HOUR)},
    }
    if (memory is None) != (agents is None):
        missing = "agents" if agents is None else "agent_memory_gib"
        raise HubError("request_invalid", detail={"pointers": [f"/{missing}"]})
    if memory is not None and agents is not None:
        answer["estimate"] = estimate(memory, agents)
    return answer


def _answer(context: HubContext, memory: int | None, agents: int | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return offers(credit.active(connection, context.clock()), memory, agents)


@router.get("/v1/public/vm-offers", auth="anon", right="anon")
async def get_vm_offers(
    context: Context, agent_memory_gib: str | None = None, agents: str | None = None
) -> dict[str, Any]:
    max_memory = vm_size.memory_mib(vm_size.MAX_CPUS) // 1024
    memory = _number(agent_memory_gib, "agent_memory_gib", 1, max_memory)
    count = _number(agents, "agents", 1, AGENTS_MAX)
    return await asyncio.to_thread(_answer, context, memory, count)
