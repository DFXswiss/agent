"""The consumption route of the hub fake as the hub runs it (`agent_hub.consumption.routes`, ADR-477):
`GET /v1/tasks/{task}/consumption` (`task:read` on the task's workgroup, unknown or unreadable `404`) answers the
stored answer of the task (`Consumption.answers`), else that of a task without any consumption (with the hub's
`sizes`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from agent_hub.consumption.read import SIZES
from agent_runner.crypto.log.state import WG

from ..hubfake import HubFake, Json, Request, now_ms_text

AI = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")


@dataclass
class Consumption:
    answers: dict[str, Json] = field(default_factory=dict)


def consumption(hub: HubFake) -> Consumption:
    found = getattr(hub, "adr477_consumption", None)
    if found is None:
        found = Consumption()
        setattr(hub, "adr477_consumption", found)  # noqa: B010
    return cast(Consumption, found)


def empty(task: str) -> Json:
    """The answer for a task without any consumption."""
    return {
        "task_id": task,
        "at": now_ms_text(),
        "measured_at": None,
        "sample_seconds": 15,
        "total": {
            "sessions": 0,
            "workvms": 0,
            **dict.fromkeys(AI, 0),
            "tokens": 0,
            "cache_tokens": 0,
            "context_share": None,
            "value_micro_usd": 0,
            "value_bases": [],
            "charged_micro_usd": 0,
            "runtime_ms": 0,
            "workvm_measured_ms": 0,
            "cpu": None,
            "memory": None,
            "equivalent": {
                "total_micro_usd": 0,
                "tokens_micro_usd": 0,
                "resources": [],
                "held_ms": 0,
                "unpriced": [],
            },
        },
        "models": [],
        "sessions": [],
        "workvms": [],
        "sizes": SIZES,
    }


PRICES: Json = {
    "currency": "USD",
    "prices": [
        {
            "price_id": 1,
            "resource": "vcpu",
            "unit": "vcpu_hour",
            "price_usd": "0.02290217",
            "source": {
                "provider": "Google Cloud",
                "product": "Compute Engine E2 custom machine type, on-demand",
                "region": "Iowa (us-central1)",
                "url": "https://cloud.google.com/compute/vm-instance-pricing",
            },
            "read_on": "2026-12-02",
            "valid_from": "2026-12-02T00:00:00.000Z",
            "created_at": "2026-12-02T00:00:00.000Z",
        }
    ],
    "in_force": {"vcpu": 1, "memory": None, "disk": None, "egress": None, "mac": None},
}
"""The market price list the fake answers to an admin (`GET /v1/orgs/{org}/market-prices`)."""


def install(hub: HubFake) -> None:
    found = consumption(hub)

    def market_prices(request: Request, body: Any, org: str) -> tuple[int, Any]:
        stored = hub.orgs.get(org)
        if stored is None or not stored.log.state.is_admin(cast(str, request.user)):
            return 404, {"error": "not_found"}
        return 200, PRICES

    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/market-prices", market_prices)

    def task_consumption(request: Request, body: Any, task: str) -> tuple[int, Any]:
        stored = hub.tasks.get(task)
        wg = None if stored is None else stored["task"]["wg_id"]
        org = None if wg is None else hub.org_of_wg(wg)
        state = None if org is None else hub.orgs[org].log.state
        if state is None or not state.can_read(cast(str, request.user), WG, cast(str, wg)):
            return 404, {"error": "not_found"}
        return 200, found.answers.get(task, empty(task))

    hub.add_route("GET", r"/v1/tasks/(?P<task>[0-9a-f-]+)/consumption", task_consumption)
