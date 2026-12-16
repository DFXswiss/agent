"""The addresses of the central executors' archive channels (rule E-62, ADR-538 section 4b point 3, step P4; 03-api.md
sections 4.16a and 6.1).

A central executor reports the URL of its archive channel - its setting `ARCHIVE_URL` - in the outbox item
`central_channel {url, at}` (`agent_hub.models.outbox.central_channel`, `record`). The hub takes it only from a valid
central executor (`agent_hub.central.store.is_executor`; any other device `403 forbidden`) and keeps it as routing
metadata: every report is a new row of `hub.central_channel`, never changed or deleted (E-66), and the newest row of an
executor (its highest ID: one device's items arrive in the order it wrote them) counts (`newest`, `NEWEST`).

The hub names that URL as `channel` in the answer of `POST /v1/device/central-checks/route`
(`agent_hub.central.transfers.route`) and in the entries of `central.transfers` (`agent_hub.central.device_state`). It
never opens the channel and never checks it: the session's runner takes only answers the named executor signed
(`archive-channel`, 04-crypto.md section 4.15f), so a wrong address gains nothing. The channel itself is not built yet.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
NEWEST = "SELECT url FROM hub.central_channel WHERE executor_id = %s ORDER BY id DESC LIMIT 1"
"""The newest address an executor reported (index `central_channel_executor`)."""
INSERT = "INSERT INTO hub.central_channel (executor_id, url, reported_at) VALUES (%s, %s, %s)"


def record(connection: Connection, executor: UUID, url: str, at: datetime) -> None:
    """Append the address a valid central executor reported (module docstring); the caller checked the role."""
    connection.execute(INSERT, (executor, url, at))


def newest(connection: Connection, executor: UUID) -> str | None:
    """The URL of the executor's archive channel as it reported it last; None while it reported none."""
    row = connection.execute(NEWEST, (executor,)).fetchone()
    return None if row is None else str(row[0])
