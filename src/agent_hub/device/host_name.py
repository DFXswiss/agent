"""The device's own name, the first label of its host name (`device.host_name`; ADR-3033, 04-crypto.md section 7).

The runner sends the header `Agent-Host-Name: <percent-encoded UTF-8>` with the signed upgrade request of
`GET /v1/device/ws`, beside `Agent-Device-Name` (`agent_hub.device.name_hint`) and on every connection: a header an
older hub ignores; not signed, a device that lies about it only names itself. The hub keeps the newest well-formed
value of a platform device only: a platform device's host name is operational metadata like its hardware name, while
the host name of an organization's own device (a private computer) may hold a person's name, so it is dropped and never
stored. A missing or malformed header keeps the stored value.

The device lists return it as `host_name`: the web shows it as the device's name while its label is missing or
nothing but its hardware, and an admin's client writes it into the label (`device.profile`, sealed and signed by the
admin - never by the hub). It is a display name only: nothing places, chooses or decides by it (E-76, E-78), and
`name_hint` keeps its meaning (the class of a device is derived from it, ADR-1085 D15).
"""

from __future__ import annotations

from typing import Any

import psycopg

from agent_hub.device.name_hint import parse_name

Connection = psycopg.Connection[Any]
HEADER = "agent-host-name"
LOCAL = "localhost"


def parse_host(value: str | None) -> str | None:
    """The host name label of the header value: a well-formed name (`parse_name`: ASCII, percent-decoded strict UTF-8,
    one trimmed line of 1-100 code points without control or format characters) that is one label - no white space, no
    dot - and not `localhost`; None for anything else."""
    name = parse_name(value)
    if name is None or "." in name or any(char.isspace() for char in name) or name.lower() == LOCAL:
        return None
    return name


def record_host(connection: Connection, device_id: object, host: str | None) -> None:
    """Keep the newest host name of a platform device (module docstring): one statement that changes nothing without a
    host name, for an organization's own device or while the stored value is the same."""
    if host is not None:
        connection.execute(
            "UPDATE hub.device SET host_name = %s WHERE id = %s AND kind = 'platform'"
            " AND host_name IS DISTINCT FROM %s",
            (host, device_id, host),
        )
