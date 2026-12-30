"""Whether the hub's CI controller leads (`hub.ci_controller`, migration `20261230133000_hub_ci_controller`).

A device's CI controller asks the hub for its starts every few seconds (`GET /v1/device/ci-starts`). While one does, it
writes the statuses of the heads and the hub stays silent, so the two never run a check twice or write against each
other. `SILENT` after the last question the hub leads, by itself: also when the device died. A controller that comes back
silences the hub again."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from agent_hub.db.pool import transaction

SILENT = timedelta(minutes=5)
"""How long no device's controller has asked before the hub leads."""
NOTED_EVERY = timedelta(seconds=60)
"""The row is written at most this often."""
HEARD = "UPDATE hub.ci_controller SET heard_at = %s WHERE id = 1 AND heard_at <= %s"


def heard(pool: Any, now: datetime) -> None:
    """A device's CI controller asked for its starts."""
    with transaction(pool) as connection:
        connection.execute(HEARD, (now, now - NOTED_EVERY))


def leads(connection: Any, now: datetime) -> bool:
    row = connection.execute("SELECT heard_at FROM hub.ci_controller WHERE id = 1").fetchone()
    return row is not None and row[0] <= now - SILENT
