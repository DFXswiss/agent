"""Who is asked for a page of a CI log, and what an answer must look like (package docstring).

- `page`: the page's state for a reader whose right the route checked, from memory; the first request of a page reads
  the active devices of the workgroup in one indexed statement (`wg_device`) and asks those that are online (a heartbeat
  within `online_seconds`, `hub.device_presence`). The hub does not know which device ran a check: a check may run on
  another device than its controller's (ML-20), and no table names it, so every device is asked and all but one answer
  at once that they keep no such log.
- `answer`: a device's answer to a read it was asked for, `404 not_found` otherwise. The hub checks the envelope's form
  and header only (`_fits`); the reader verifies the signature and opens it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto import event
from agent_hub.crypto.encoding import b64u_decode, require_keys
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError

from .relay import RELAY, Key, Read

Connection = psycopg.Connection[Any]
KIND = "ci.log"
ENVELOPE_KEYS = frozenset({"header", "ct", "sig"})
AEAD_TAG = 16
OFFSET_MAX = 2**40
DEVICES = (
    "SELECT a.device_id, COALESCE(p.disconnected_at IS NULL AND p.last_heartbeat_at > %s, false)"
    " FROM hub.wg_device a JOIN hub.device d ON d.id = a.device_id LEFT JOIN hub.device_presence p"
    " ON p.device_id = a.device_id WHERE a.wg_id = %s AND a.unassigned_seq IS NULL AND d.state = 'active'"
)
"""The active devices of a workgroup, each with whether it is online (`agent_hub.stream.presence`)."""


def shown(read: Read, now: datetime) -> dict[str, Any]:
    """The reader's answer (`contracts/api/workgroup-ci-log.response.json`)."""
    return {"id": str(read.id), "state": read.state(now), "org_id": str(read.org_id), "sealed": read.sealed}


def page(
    connection: Connection, org_id: UUID, key: Key, *, now: datetime, online_seconds: int
) -> tuple[dict[str, Any], list[UUID]]:
    """The page's state and the devices to tell (module docstring)."""
    found = RELAY.find(key, now)
    if found is not None:
        return shown(found, now), []
    cut = now - timedelta(seconds=online_seconds)
    devices = [(UUID(str(row[0])), bool(row[1])) for row in connection.execute(DEVICES, (cut, key[0])).fetchall()]
    online = [device for device, there in devices if there]
    read, new = RELAY.open(org_id, key, online, absent=len(online) < len(devices), now=now)
    return shown(read, now), online if new else []


def _fits(read: Read, device: UUID, sealed: Mapping[str, Any]) -> bool:
    """`sealed` is an envelope of the kind `KIND` for this read by this device, in the event format of 04-crypto.md
    section 4.3."""
    try:
        envelope = require_keys(dict(sealed), ENVELOPE_KEYS)
        header = event.check_header(envelope["header"])
        ct = b64u_decode(envelope["ct"])
        b64u_decode(envelope["sig"], 64)
    except CryptoError:
        return False
    expected = {
        "kind": KIND,
        "scope": "wg",
        "scope_id": str(read.key[0]),
        "org": str(read.org_id),
        "session": "",
        "ref": str(read.id),
        "author": str(device),
    }
    return AEAD_TAG <= len(ct) <= event.MAX_CT_BYTES and all(
        header.get(name) == value for name, value in expected.items()
    )


def answer(
    view: DeviceView, device: UUID, read_id: UUID, sealed: Mapping[str, Any] | None, now: datetime
) -> dict[str, Any]:
    """Take a device's answer (module docstring)."""
    read = RELAY.by_id(read_id, device)
    if read is None or not view.reads_wg(read.key[0]):
        raise HubError("not_found")
    if sealed is not None and not _fits(read, device, sealed):
        raise HubError("request_invalid", detail={"pointers": ["/sealed"]})
    RELAY.answer(read, device, sealed, now)
    return {"state": read.state(now)}
