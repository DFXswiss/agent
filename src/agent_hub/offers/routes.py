"""The public VM offers: `GET /v1/public/vm-offers` (anon; rule E-84 point 8, ADR-1085 D14; 03-api.md section 4.1).

Without sign-in the route answers what the public page shows; the hub computes every figure and the page computes
none (rule E-58):

- `offers`: the offered sizes of the class sold, M6 (`agent_hub.vm_size.catalogue`: 1, 2, 4, 8 and 12 cores, the
  size table of M6 in `contracts/vm/packages.json`), each with its cores, RAM, disk and
  price per hour - its packages times the package price; class M5, the operator's own workspace devices, is never
  offered (owner decision of 2026-12-14). Every size states 2 GiB RAM per core (`ADVERTISED_MIB_PER_CPU`), also 12
  cores: 24 GiB, what the runner gives it today. The owner's rule "wer 12 Kerne kauft bekommt allen RAM" needs an
  admission of its own on the device that is not built (ADR-1085 "What stays open"), so the route does not advertise
  the device's whole VM memory before a VM gets it; that comes with the follow-up. Its price stays 12 packages and its
  disk 180 GiB;
- the package price, the hour of a dedicated Mac (`mac_packages` packages, derived), its minimum hours and the
  minimum charge (derived), and `mac_booking`: whether the hub switch `mac_booking` is on (`agent_hub.features`,
  rule E-86, ADR-1106) - only then a Mac is booked by the workgroup; while it is off a Mac is held by a task or session
  (ADR-325). The minimum hours are those the hub charges: while the switch is on, those of one booking, charged once
  when it starts - the list's, never fewer than the 24 hours of the macOS licence, also while the list names none
  (`agent_hub.billing.mac.minimum_hours`); while it is off, the list's `mac_minimum_hours` (0 when it names none),
  charged once per assignment (`agent_hub.billing.outbox.mac_minimum`). The page shows the minimum whenever they are
  above 0;
- `charged`: whether a price list that names `per_package_hour` is in force now, with its `valid_from`; while none is
  (billing is off) the figures are those of the price list `docs/platform/billing/price-list-2026-12-14.json`
  (ADR-1085 D11), kept here as `PER_PACKAGE_HOUR`, `MAC_PACKAGES` and `MAC_MINIMUM_HOURS` (the docs directory is not
  installed with the package; a test compares them);
- `vm_billing_granularity`: a VM is charged by its held milliseconds (`agent_hub.billing.prices.runtime_charge`);
- `estimate`, only with both query parameters `agent_ram_gib` (the RAM one agent needs, 1 to 24) and `agents` (1 to
  `AGENTS_MAX`): each agent in a VM of its own of the smallest offered size whose RAM holds it (`requested_packages`
  the packages its RAM needs, `rounded_up` when the offered size is larger), that VM, the packages of all
  and their cost per hour, day (24 h) and month (`HOURS_PER_MONTH` h) - a calculator, not a request; one parameter
  without the other, or a value outside its range, is `400 request_invalid` with the pointer of the parameter.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from agent_hub import vm_size
from agent_hub.billing import mac as booked_mac
from agent_hub.billing import prices
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.features import MAC_BOOKING
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter

router = HubRouter()
PER_PACKAGE_HOUR = Decimal("0.072")
"""USD per package of class M6 and hour of the price list of 2026-12-14."""
MAC_PACKAGES = 12
"""The packages one hour of a dedicated Mac costs in that list."""
MAC_MINIMUM_HOURS = 24
"""The hours a dedicated Mac costs at least in that list."""
HOURS_PER_DAY = 24
HOURS_PER_MONTH = 730
"""The hours of an average month (8760 / 12) of the estimate."""
AGENTS_MAX = 1000
"""The most agents an estimate takes (an integer bound of the calculator)."""
GRANULARITY = "millisecond"
"""The unit a VM is charged in: `runtime_ms` x hourly price / 3.6 micro-USD per item (`prices.runtime_charge`)."""
ADVERTISED_MIB_PER_CPU = vm_size.MIB_PER_CPU
"""The RAM per core every offer states, 12 cores included (module docstring): what a VM of the class sold gets today."""


@dataclass(frozen=True)
class Terms:
    """The package price, the Mac's packages and minimum hours, and since when they are charged (None: not charged)."""

    per_package_hour: Decimal
    mac_packages: int
    mac_minimum_hours: int
    valid_from: datetime | None


ADVERTISED = Terms(PER_PACKAGE_HOUR, MAC_PACKAGES, MAC_MINIMUM_HOURS, None)


def _usd(value: Decimal) -> float:
    return float(round(value, 6))


def _number(text: str | None, name: str, low: int, high: int) -> int | None:
    """A query parameter of the estimate: a decimal integer in `[low, high]`, None when absent."""
    if text is None:
        return None
    if not text.isascii() or not text.isdigit() or len(text) > 6 or not low <= int(text) <= high:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return int(text)


def terms(version: prices.Version | None) -> Terms:
    """The terms of the list in force when it names the package price, else those the page advertises."""
    if version is None:
        return ADVERTISED
    price, mac = version.prices.per_package_hour, version.prices.mac_packages
    if price is None or mac is None:
        return ADVERTISED
    return Terms(price, mac, version.prices.mac_minimum_hours, version.valid_from)


def memory_gib(cpus: int) -> int:
    """The RAM in whole GiB an offer of `cpus` cores states: 2 GiB per core (module docstring)."""
    return ADVERTISED_MIB_PER_CPU * cpus // 1024


def estimate(terms_: Terms, agent_ram_gib: int, agents: int) -> dict[str, Any]:
    """The cost of `agents` agents of `agent_ram_gib` GiB each, every one in a VM of its own (module docstring)."""
    per_gib = vm_size.MIB_PER_CPU // 1024
    requested = max(1, math.ceil(agent_ram_gib / per_gib))
    # rounded up to the next offered size (`vm_size.SIZES`); the largest size holds every RAM the query admits
    per_agent = vm_size.next_size(requested) or vm_size.MAX_CPUS
    total = per_agent * agents
    hourly = total * terms_.per_package_hour
    return {
        "requested_packages": requested,
        "rounded_up": per_agent != requested,
        "packages_per_agent": per_agent,
        "cores": per_agent,
        "memory_gib": memory_gib(per_agent),
        "disk_gib": vm_size.disk_gib(per_agent),
        "packages_total": total,
        "cost_per_hour_usd": _usd(hourly),
        "cost_per_day_usd": _usd(hourly * HOURS_PER_DAY),
        "cost_per_month_usd": _usd(hourly * HOURS_PER_MONTH),
        "hours_per_month": HOURS_PER_MONTH,
    }


def offers(terms_: Terms, memory: int | None, agents: int | None, *, mac_booking: bool = False) -> dict[str, Any]:
    """The body of the route (module docstring); `mac_booking` is whether the hub switch `mac_booking` is on."""
    if (memory is None) != (agents is None):
        missing = "agents" if agents is None else "agent_ram_gib"
        raise HubError("request_invalid", detail={"pointers": [f"/{missing}"]})
    price = terms_.per_package_hour
    mac = terms_.mac_packages * price
    # the minimum the hub charges (module docstring): of a booking while the switch is on, of an assignment while off
    minimum = booked_mac.minimum_hours(terms_) if mac_booking else terms_.mac_minimum_hours
    answer: dict[str, Any] = {
        "vm_class": vm_size.SOLD,
        "currency": prices.CURRENCY,
        "per_package_hour_usd": _usd(price),
        "vm_billing_granularity": GRANULARITY,
        "charged": terms_.valid_from is not None,
        "price_list_valid_from": None if terms_.valid_from is None else format_time(terms_.valid_from),
        "mac_per_hour_usd": _usd(mac),
        "mac_minimum_hours": minimum,
        "mac_minimum_charge_usd": _usd(minimum * mac),
        "mac_booking": mac_booking,
        "offers": [
            {
                "cores": cpus,
                "memory_gib": memory_gib(cpus),
                "disk_gib": disk,
                "price_per_hour_usd": _usd(vm_size.packages(cpus, 0) * price),
            }
            for cpus, _memory, disk in vm_size.catalogue(vm_size.SOLD)
        ],
    }
    if memory is not None and agents is not None:
        answer["estimate"] = estimate(terms_, memory, agents)
    return answer


def _answer(context: HubContext, memory: int | None, agents: int | None) -> dict[str, Any]:
    booking = context.config.features.enabled(MAC_BOOKING)
    with context.pool.connection() as connection:
        return offers(terms(prices.in_force(connection, context.clock())), memory, agents, mac_booking=booking)


@router.get("/v1/public/vm-offers", auth="anon", right="anon")
async def get_vm_offers(
    context: Context, agent_ram_gib: str | None = None, agents: str | None = None
) -> dict[str, Any]:
    max_memory = memory_gib(vm_size.MAX_CPUS)  # the RAM the largest offer states (24 GiB)
    memory = _number(agent_ram_gib, "agent_ram_gib", 1, max_memory)
    count = _number(agents, "agents", 1, AGENTS_MAX)
    return await asyncio.to_thread(_answer, context, memory, count)
