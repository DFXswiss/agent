"""Whether the hub's CI controller leads (`hub.ci_controller`, migration `20261230133000_hub_ci_controller`).

A device's CI controller asks the hub for its starts every few seconds (`GET /v1/device/ci-starts`). While one does, it
reports the checks of the heads and the hub takes none. `SILENT` after the last question the hub leads, by itself, also
when the device died. Only time in which a question could reach the hub counts: a hub that did not look for `AWAY` was
down itself and waits from the start (`look`). Once it leads it goes on leading, also after a restart, until a device's
controller asks again. Then it takes no further head and brings those it took to their end (`jobs`), so no check run
stays unfinished; those the device left it ends once it leads (`checkruns.close`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from agent_hub.db.pool import transaction

SILENT = timedelta(minutes=5)
"""How long no device's controller has asked before the hub leads."""
AWAY = timedelta(seconds=60)
"""A hub that did not look for this long was down, and the silence it did not hear counts for nothing."""
NOTED_EVERY = timedelta(seconds=60)
"""The time of a question is written at most this often."""
LOOKED_EVERY = timedelta(seconds=15)
"""The time of a look is written at most this often."""
HEARD = "UPDATE hub.ci_controller SET heard_at = %s, leads = false WHERE id = 1 AND heard_at <= %s"
AGAIN = "UPDATE hub.ci_controller SET heard_at = %s, seen_at = %s WHERE id = 1 AND NOT leads AND seen_at <= %s"
LEAD = "UPDATE hub.ci_controller SET leads = true WHERE id = 1 AND NOT leads AND heard_at <= %s"
LOOKED = "UPDATE hub.ci_controller SET seen_at = %s WHERE id = 1 AND NOT leads AND seen_at <= %s"


def heard(pool: Any, now: datetime) -> None:
    """A device's CI controller asked for its starts."""
    with transaction(pool) as connection:
        connection.execute(HEARD, (now, now - NOTED_EVERY))


def leads(connection: Any) -> bool:
    row = connection.execute("SELECT leads FROM hub.ci_controller WHERE id = 1").fetchone()
    return row is not None and bool(row[0])


def look(connection: Any, now: datetime) -> bool:
    """The hub looks whether it leads now, and takes the lead after the silence (module docstring)."""
    if leads(connection):
        return True
    if connection.execute(AGAIN, (now, now, now - AWAY)).rowcount:
        return False
    if connection.execute(LEAD, (now - SILENT,)).rowcount:
        return True
    connection.execute(LOOKED, (now, now - LOOKED_EVERY))
    return False
