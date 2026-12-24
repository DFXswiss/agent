"""The newest report of the minimal VM launcher of each device (ADR-2020 section 3 point 4, ML-03).

`POST /v1/device/launcher/report` stores the report the launcher sends every 15 seconds (E-71) and after every order in
`hub.launcher_report`, one row per device replaced by the next (one upsert, migration
`20261222201830_launcher_orders`); the trigger `launcher_report_history` keeps what a report replaces where it changes
the device's state (version, instances, images, evidence snapshot). An evidence snapshot (D-2020-17) stays in the row
until the next one replaces it: a report without one leaves it, so the newest snapshot of a stall is never lost to the
regular reports after it. The device's report is claimed first with a transaction-scoped advisory lock of the device
that is never waited for (as `agent_hub.launcher.orders.enqueue` claims a device's queue), so the upsert never waits
for another report of the device in flight (ADR-1191): while one is stored, the request stores nothing and answers
`503 unavailable` with `Retry-After: 1` (`agent_hub.errors.busy`), and the launcher keeps its evidence snapshot pending
and reports again after the pause. The device row is claimed next with `FOR KEY SHARE NOWAIT`, the lock the foreign key
check of a first insert takes: while a writer of the device holds it `FOR UPDATE` (its class or its retirement) the
request answers `busy` the same way. Both claims are tries that never wait, so their order decides no wait; the report's
own claim comes first, so a second report of the device is refused before it touches the device row. The answer names
the device's open orders, so the launcher fetches them at once instead of waiting for its next round (no hint channel
is needed). The route is generic in the audit
(`agent_hub.audit.generic_routes`): the row is its own record, and an audit row every 15 seconds per device would only
repeat it.

The hub measures nothing here and decides nothing yet (E-76): which figure the placement reads and how a report and the
runner's heartbeat are compared is the work of ML-08 and ML-21.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError, busy

from .models import ReportRequest
from .orders import QUEUE_MAX

Connection = psycopg.Connection[Any]

_CLAIM = "SELECT pg_try_advisory_xact_lock(hashtextextended('launcher_report:' || %s::text, 0))"
"""The claim of a device's report before its upsert (module docstring): false while another report of the device is
stored; the form of `agent_hub.launcher.orders._LOCK`, in a key space of its own."""
_DEVICE = "SELECT 1 FROM hub.device WHERE id = %s FOR KEY SHARE NOWAIT"
"""The claim of the device row after `_CLAIM` and before the upsert (module docstring): the lock the foreign key check
of a first insert takes, here without waiting, so `LockNotAvailable` while a writer holds the row `FOR UPDATE`. The
route answers `403 forbidden` before (`routes._work`, a device that is no platform device), so no row is only the
defensive case of a call without that check: `store` refuses it `forbidden`, never with a foreign key error."""
_UPSERT = (
    "INSERT INTO hub.launcher_report AS r (device_id, received_at, measured_at, version, uptime_s, instances, images,"
    " capacity, health, running, evidence, evidence_at) VALUES (%(device)s, %(now)s, %(measured)s, %(version)s,"
    " %(uptime)s, %(instances)s, %(images)s, %(capacity)s, %(health)s, %(running)s, %(evidence)s, %(evidence_at)s)"
    " ON CONFLICT (device_id) DO UPDATE SET received_at = EXCLUDED.received_at, measured_at = EXCLUDED.measured_at,"
    " version = EXCLUDED.version, uptime_s = EXCLUDED.uptime_s, instances = EXCLUDED.instances,"
    " images = EXCLUDED.images, capacity = EXCLUDED.capacity, health = EXCLUDED.health, running = EXCLUDED.running,"
    " evidence = COALESCE(EXCLUDED.evidence, r.evidence), evidence_at = COALESCE(EXCLUDED.evidence_at, r.evidence_at)"
)
_OPEN_COUNT = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.launcher_order WHERE device_id = %s AND state = 'queued'"
    " AND expires_at > %s LIMIT %s) q"
)


def store(connection: Connection, device: UUID, body: ReportRequest, *, now: datetime) -> dict[str, Any]:
    """Store the report of `device` and answer `{open_orders}` (module docstring), or `agent_hub.errors.busy` while
    another report of the device is stored (`_CLAIM`)."""
    (claimed,) = cast(tuple[bool], connection.execute(_CLAIM, (device,)).fetchone())
    if not claimed:
        raise busy()
    try:
        held = connection.execute(_DEVICE, (device,)).fetchone()
    except psycopg.errors.LockNotAvailable:
        # a writer holds the device row `FOR UPDATE` (`agent_hub.platform.vm_class`, `agent_hub.platform.retire`),
        # which the foreign key check of a first insert would wait for: nothing is stored, the launcher reports again
        raise busy() from None
    if held is None:
        raise HubError("forbidden")  # no device row: defensive, the route refused such a device before (`_DEVICE`)
    dumped = body.model_dump(mode="json")
    evidence = dumped["evidence"]
    connection.execute(
        _UPSERT,
        {
            "device": device,
            "now": now,
            "measured": parse_time(body.measured_at),
            "version": body.version,
            "uptime": body.uptime_s,
            "instances": Jsonb(dumped["instances"]),
            "images": Jsonb(dumped["images"]),
            "capacity": Jsonb(dumped["capacity"]),
            "health": Jsonb(dumped["health"]),
            "running": Jsonb(dumped["running"]),
            "evidence": None if evidence is None else Jsonb(evidence),
            "evidence_at": None if body.evidence is None else parse_time(body.evidence.taken_at),
        },
    )
    (count,) = cast(tuple[int], connection.execute(_OPEN_COUNT, (device, now, QUEUE_MAX)).fetchone())
    return {"open_orders": count}
