"""What the hub itself knows for the operations page (08-monitoring.md section 8, ADR-4753): the items of the job
`ops.collect` and the one of `ops.log_access`. Every rule here is one that exists already; this module only gives its
result a colour.

| Kind | State from | green | yellow | red | grey |
|---|---|---|---|---|---|
| `device` | `agent_hub.platform.fleet_state.status_of` | `online` | `paused`, `restricted` | `offline` | - |
| `hub` | the pass itself: the hub runs it | `ok` | - | - | - |
| `database` | the pass itself: the database answered it | `ok` | - | - | - |
| `volume` | `agent_hub.storage.textfile.volume` | `ok` | `warning` | `critical` | `unknown`, `not_measured` |
| `backup` | `agent_hub.health.backup.STATES` | `ok` | `degraded` | `stale`, `failed` | `unknown`, `not_measured` |
| `subscriptions` | `agent_hub.health.subscriptions.STATES` | `ok` | `waiting` | - | `unknown`, `not_measured` |
| `log_access` | one query at the log store (`log_access`) | `ok` | - | `failed` | `not_measured` |

The backup and the subscriptions come from the memory of the process that runs the pass, and the log access from a query
before its turn: each is marked (`Item.outside`), so a process that read earlier than another one, or not at all yet,
never replaces the newer state. `not_measured` is a source the hub is not configured for. A database that does not
answer stores nothing: the rows of the last pass then expire and are grey. The devices are those of the platform
overview (`agent_hub.platform.fleet`), with its state of a device, so a guest or a VM never changes a device's state or
colour (08-monitoring.md section 1.2).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg

from agent_hub import __version__
from agent_hub.config import HubConfig, LokiLogin
from agent_hub.crypto.encoding import format_time
from agent_hub.health import backup, subscriptions
from agent_hub.loki import client
from agent_hub.ops.store import FRESH_SECONDS, GREEN, GREY, RED, YELLOW, Item
from agent_hub.platform import fleet, fleet_state
from agent_hub.storage import textfile

Connection = psycopg.Connection[Any]

LOG_ACCESS_SECONDS = 300.0
"""The interval of the query at the log store."""
LOG_ACCESS_FRESH_SECONDS = 660
"""How long its result holds: two intervals and the longest query twice."""
VOLUME_WARNING, VOLUME_CRITICAL = 0.8, 0.9
"""The used shares above which the alert rules of the data volume warn (`agent-hub-data-volume-warning`,
`agent-hub-data-volume-critical`)."""
NAME_MAX = 200
KINDS = frozenset({"device", "hub", "database", "volume", "backup", "subscriptions"})
"""The kinds the job `ops.collect` owns."""
LOG_ACCESS = "log_access"
OK, FAILED, UNKNOWN, NOT_MEASURED = "ok", "failed", "unknown", "not_measured"

DEVICE_COLOURS = {
    fleet_state.ONLINE: GREEN,
    fleet_state.PAUSED: YELLOW,
    fleet_state.RESTRICTED: YELLOW,
    fleet_state.OFFLINE: RED,
}
BACKUP_COLOURS = {backup.OK: GREEN, backup.DEGRADED: YELLOW, backup.STALE: RED, backup.FAILED: RED}
SUBSCRIPTION_COLOURS = {subscriptions.OK: GREEN, subscriptions.WAITING: YELLOW}


CONNECTED_SQL = (
    "SELECT device_id::text, connected_at FROM hub.device_presence"
    " WHERE device_id = ANY(%s::uuid[]) AND disconnected_at IS NULL"
)
"""Since when each of these devices has a connection that has not ended (`Item.connected_at`)."""


def not_measured(kind: str) -> Item:
    """The item of a source the hub is not configured for."""
    return Item(kind, kind, NOT_MEASURED, GREY)


def _measured(
    kind: str,
    state: str,
    colour: str,
    now: datetime,
    value: dict[str, Any] | None = None,
    *,
    fresh: int = FRESH_SECONDS,
    outside: bool = False,
) -> Item:
    """The one item of `kind`, measured at `now` and valid for `fresh` seconds."""
    end = now + timedelta(seconds=fresh)
    return Item(kind, kind, state, colour, value=value or {}, measured_at=now, stale_at=end, outside=outside)


def device_items(connection: Connection, now: datetime, online_seconds: int) -> list[Item]:
    """One item per listed runner device (`fleet.device_rows`), with its one state (module docstring)."""
    hidden = fleet.central_hosts(connection)
    keys = [row[0] for row in connection.execute(fleet.DEVICE_KEYS_SQL, (hidden, fleet.DEVICES_MAX)).fetchall()]
    rows = fleet.device_rows(connection, now, online_seconds, keys)
    connected = dict(connection.execute(CONNECTED_SQL, (keys,)).fetchall())
    items = []
    for row, number in zip(rows, fleet.name_numbers(rows), strict=True):
        state = row["status"]["state"]
        value: dict[str, Any] = {"reasons": [item["code"] for item in row["status"]["reasons"]]}
        if number is not None:
            value["number"] = number
        if state == fleet_state.OFFLINE and row["last_seen_at"] is not None:
            value["last_seen_at"] = row["last_seen_at"]
        name = str(row.get("host_name") or row.get("name_hint") or "").strip()[:NAME_MAX]
        items.append(
            Item(
                key=f"device:{row['device_id']}",
                kind="device",
                ref=row["device_id"],
                name=name or None,
                state=state,
                colour=DEVICE_COLOURS[state],
                value=value,
                measured_at=now,
                stale_at=now + timedelta(seconds=FRESH_SECONDS),
                connected_at=connected.get(row["device_id"]),
            )
        )
    return items


def volume_item(directory: Path | None, now: datetime) -> Item:
    """The data volume: its used share in whole percent, by the thresholds of its alert rules."""
    if directory is None:
        return not_measured("volume")
    found = textfile.volume(directory)
    if found is None:
        return Item("volume", "volume", UNKNOWN, GREY)
    ratio = found.used_ratio
    state, colour = OK, GREEN
    if ratio > VOLUME_CRITICAL:
        state, colour = "critical", RED
    elif ratio > VOLUME_WARNING:
        state, colour = "warning", YELLOW
    return _measured("volume", state, colour, now, {"used_percent": round(ratio * 100)})


def backup_item(directory: Path | None, now: datetime) -> Item:
    """The daily backup as `GET /v1/health/backup` judges it, with the time of the last good one. It is measured when
    the read of its status file began, so of two reads the later begun one counts, however long the other took; it
    holds as long as that route serves it, which counts from the end of the read."""
    if directory is None:
        return not_measured("backup")
    served = backup.STATES.served(directory, now)
    if served.read_at is None or served.until is None:
        return Item("backup", "backup", UNKNOWN, GREY, outside=True)
    state, last = served.state.status, served.state.last_success_at
    value = {} if last is None else {"last_success_at": format_time(last)}
    colour = BACKUP_COLOURS.get(state, GREY)
    return Item(
        "backup",
        "backup",
        state,
        colour,
        value=value,
        measured_at=served.read_at,
        stale_at=served.until,
        outside=True,
    )


def subscriptions_item(org: str | None, now: datetime) -> Item:
    """How many subscriptions wait for a login or a check, as `GET /v1/health/subscriptions` counts them: the number
    alone, never which one."""
    if org is None:
        return not_measured("subscriptions")
    state = subscriptions.STATES.served(org, now).state
    if state.checked_at is None:
        return Item("subscriptions", "subscriptions", UNKNOWN, GREY, outside=True)
    return Item(
        "subscriptions",
        "subscriptions",
        state.status,
        SUBSCRIPTION_COLOURS[state.status],
        value={"waiting": len(state.waiting)},
        measured_at=state.checked_at,
        stale_at=state.checked_at + timedelta(seconds=subscriptions.CACHE_SECONDS),
        outside=True,
    )


def items(connection: Connection, config: HubConfig, now: datetime) -> list[Item]:
    """Every item of the kinds `KINDS`."""
    return [
        _measured("hub", OK, GREEN, now, {"version": __version__, "commit": config.commit}),
        _measured("database", OK, GREEN, now),
        volume_item(config.data_volume_dir, now),
        backup_item(config.backup_status_dir, now),
        subscriptions_item(config.health_subscription_org, now),
        *device_items(connection, now, config.device_online_seconds),
    ]


PROBE_QUERY = "vector(1)"
"""A query that reads no log line: the log store answers it only to a login it accepts."""


def log_access_item(login: LokiLogin | None, now: datetime) -> Item:
    """Whether the log store answers the hub's login: one query of one point (`client.fetch`, bounded in time and
    size). Its reason stays out of the item: an answer of the store is no figure of the page."""
    if login is None:
        return not_measured(LOG_ACCESS)
    at = str(int(now.timestamp()) * 1_000_000_000)
    params = {"query": PROBE_QUERY, "start": at, "end": at, "limit": "1", "step": "1"}
    try:
        client.read(*asyncio.run(client.fetch(login, params)))
    except (client.Refused, client.TooLarge, httpx.HTTPError, TimeoutError):
        return _measured(LOG_ACCESS, FAILED, RED, now, fresh=LOG_ACCESS_FRESH_SECONDS, outside=True)
    return _measured(LOG_ACCESS, OK, GREEN, now, fresh=LOG_ACCESS_FRESH_SECONDS, outside=True)
