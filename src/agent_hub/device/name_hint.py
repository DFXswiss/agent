"""The hardware name a runner proposes for its device (`device.name_hint`; 04-crypto.md section 7).

The runner sends the header `Agent-Device-Name: <percent-encoded UTF-8>` with the signed upgrade request of
`GET /v1/device/ws` (like `Agent-Features`, `agent_hub.device.features`: a header an older hub ignores; not signed, a
device that lies about it only names itself). It is the model of the computer (a Mac: model and chip, for example
"Mac Studio M5 Ultra"; Linux: maker and model) or, when nothing else is known, its host name
(`agent_runner.hardware`). The hub keeps the newest well-formed value; a missing or malformed header keeps the stored
one. The device lists return it as `name_hint`: the web shows it while a device has no label, and an admin's client
writes it once as the device's label (`device.profile`, sealed and signed by the admin - never by the hub).
"""

from __future__ import annotations

import unicodedata
from typing import Any
from urllib.parse import unquote

import psycopg

from agent_hub import vm_size

Connection = psycopg.Connection[Any]
HEADER = "agent-device-name"
NAME_MAX = 100
"""The label limit of `body_device_profile` in code points."""
ENCODED_MAX = NAME_MAX * 4 * 3
"""Percent-encoded UTF-8: at most four bytes per code point, three characters per byte."""


def parse_name(value: str | None) -> str | None:
    """The proposal of the header value: ASCII, percent-decoded strict UTF-8, one trimmed line of 1-`NAME_MAX` code
    points without control or format characters; None for anything else."""
    if value is None or len(value) > ENCODED_MAX or not value.isascii():
        return None
    try:
        name = unquote(value, errors="strict").strip()
    except UnicodeDecodeError:
        return None
    if not 1 <= len(name) <= NAME_MAX or any(unicodedata.category(char).startswith("C") for char in name):
        return None
    return name


def record_name(connection: Connection, device_id: object, name: str | None) -> None:
    """Keep the newest proposal of a device (nothing changes without one). The first name a device ever reports also
    decides its class once, when it has none yet (ADR-1085 D15, `agent_hub.vm_size.class_of_name`: the class of the
    chip the name names, NULL for none): enrolment carries no hardware name, so this is the class of a new device. A
    later name never changes the class; the operator sets another one (`agent_hub.platform.vm_class`)."""
    if name is not None:
        connection.execute(
            "UPDATE hub.device SET vm_class = CASE WHEN name_hint IS NULL AND vm_class IS NULL THEN %s ELSE vm_class"
            " END, name_hint = %s WHERE id = %s AND name_hint IS DISTINCT FROM %s",
            (vm_size.class_of_name(name), name, device_id, name),
        )
