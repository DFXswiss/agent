"""The route of the platform's alert rules (03-api.md section 4.17, ADR-4754).

| Route | Right |
|---|---|
| `GET /v1/platform/alerts` | `platform:admin`: every rule, with the series that are not in order first |

The answer is the rows the job `alerts.evaluate` stored (`hub.alert_state`), in their stored order; nothing is evaluated
here. A row carries its identifiers of devices as labels, and `device_name` the name of the device `device` for display.
A reader shows a row as unknown from `stale_at` on.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.alerts import rules
from agent_hub.alerts.evaluate import SERIES_MAX
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.platform.fleet import require_admin

router = HubRouter()
ALERTS_MAX = len(rules.RULES) * (SERIES_MAX + 1)
"""More rows are never listed (`agent_hub.alerts.evaluate`)."""
LIST = (
    "SELECT a.rule, a.labels, a.state, a.since, a.value, a.reason, a.evaluated_at, a.stale_at,"
    " coalesce(d.host_name, d.name_hint)"
    " FROM (SELECT * FROM hub.alert_state WHERE listed ORDER BY rank, rule, labels LIMIT %s) a"
    " LEFT JOIN hub.device d ON d.id = CASE WHEN a.labels ->> 'device'"
    " ~ '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' THEN (a.labels ->> 'device')::uuid END"
    " ORDER BY a.rank, a.rule, a.labels"
)
"""The listed rows in their stored order. A label `device` that is no UUID names no device and has no name; the list is
answered all the same."""
_BY_ID = {rule.id: rule for rule in rules.RULES}


def shown(row: tuple[Any, ...]) -> dict[str, Any]:
    """One row of the answer (`contracts/api/platform-alerts.response.json`)."""
    name, labels, state, since, value, reason, evaluated_at, stale_at, device_name = row
    rule = _BY_ID[name]
    return {
        "rule": name,
        "title": rule.title,
        "severity": rule.severity,
        "component": rule.component,
        "operator": rule.operator,
        "threshold": rule.threshold,
        "for_seconds": rule.for_seconds,
        "labels": labels,
        "device_name": device_name,
        "state": state,
        "since": format_time(since),
        "value": value,
        "reason": reason,
        "evaluated_at": format_time(evaluated_at),
        "stale_at": format_time(stale_at),
    }


@router.get("/v1/platform/alerts", auth="browser", right="platform:admin", read_resource="platform.alerts")
async def get_alerts(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    """Every alert rule of the platform with its stored state (module docstring)."""
    user = cast(UUID, principal.principal_id)

    def work() -> dict[str, Any]:
        with transaction(context.pool) as connection:
            require_admin(connection, user)
            rows = connection.execute(LIST, (ALERTS_MAX,)).fetchall()
        return {"alerts": [shown(row) for row in rows if row[0] in _BY_ID]}

    return await asyncio.to_thread(work)
