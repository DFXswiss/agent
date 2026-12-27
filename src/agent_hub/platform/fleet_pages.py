"""Pages of the platform overview (`GET /v1/platform/fleet`, contracts/changes/LISTS-ADMIN.md).

The stored answer (`agent_hub.platform.fleet_store`) holds every device and VM. A request with `limit`, `part` or
`device` gets a part of it:

- `limit`: the first `limit` devices with `devices_total`, of each at most `limit` VMs, and `vms_total`; every figure of
  the whole answer stays (`summary`, `hardware_total`, `work_state`, ...).
- `part=devices`: one page of the devices with their first VMs, as above, without the figures.
- `part=vms`: one page of the VMs, those of the device `device` when named.

Every listed device names the number of its VMs (`vms_total`), so a reader knows what the page left out. `orgs`
and `ci_pulls` hold only the entries of the listed rows; `images` stays whole, since a VM names its image by the
place in it.

**Order.** Devices by ID descending (a UUIDv7 begins with its time, so the newest comes first), VMs by ID and
session: the names a reader sorts by are sealed. A cursor names the last row and stays valid in the next stored answer.

**Cost.** The answer is read from its JSON once per stored answer and process (`Index`, kept by
`fleet_store.Copies`), so a page costs its own rows.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.events.routes import parse_uuid

DEVICES, VMS = PARTS = ("devices", "vms")
_LISTS = (*PARTS, "orgs")
DEVICE_PLACE = (int,)
VM_PLACE = (str, str, str)


def device_place(device: dict[str, Any]) -> tuple[int]:
    return (-int(device["device_id"].replace("-", ""), 16),)


def vm_place(vm: dict[str, Any]) -> tuple[str, str, str]:
    return vm["vm_id"], vm.get("session_id") or "", vm.get("device_id") or ""


class Index:
    """One stored answer read from its JSON, its devices and their VMs in the order of the pages."""

    def __init__(self, answer: bytes) -> None:
        self.answer = answer
        body = json.loads(answer)
        self.devices: list[dict[str, Any]] = sorted(body["devices"], key=device_place)
        self.vms: list[dict[str, Any]] = sorted(body["vms"], key=vm_place)
        self.orgs: dict[str, dict[str, Any]] = {org["org_id"]: org for org in body["orgs"]}
        self.rest = {key: value for key, value in body.items() if key not in _LISTS}
        self.of_device: dict[str, list[dict[str, Any]]] = {}
        for vm in self.vms:
            self.of_device.setdefault(vm.get("device_id") or "", []).append(vm)


def asked(
    *, part: str | None, before: str | None, limit: str | None, device: str | None
) -> tuple[ordered.Wanted, str | None] | None:
    """The request of the parameters and the device whose VMs it asks for; None without a parameter."""
    wanted = ordered.asked(PARTS, part=part, before=before, limit=limit)
    if device is None:
        return None if wanted is None else (wanted, None)
    if wanted is None or wanted.part != VMS:
        raise HubError("request_invalid", detail={"pointers": ["/device"]})
    try:
        return wanted, str(parse_uuid(device))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/device"]}) from None


def cut(index: Index, wanted: ordered.Wanted, device: str | None) -> dict[str, Any]:
    """The part of the answer the request asks for (module docstring), without `ci_pulls`."""
    if wanted.part == VMS:
        rows = index.vms if device is None else index.of_device.get(device, [])
        page = ordered.page(rows, vm_place, VM_PLACE, before=wanted.before, limit=wanted.limit)
        return {"part": VMS, VMS: page.rows, **_named(index, page.rows), **page.extra()}
    found = ordered.page(index.devices, device_place, DEVICE_PLACE, before=wanted.before, limit=wanted.limit)
    held = {item["device_id"]: index.of_device.get(item["device_id"], []) for item in found.rows}
    devices = [{**item, "vms_total": len(held[item["device_id"]])} for item in found.rows]
    vms = [vm for rows in held.values() for vm in rows[: wanted.limit]]
    lists = {DEVICES: devices, VMS: vms}
    if wanted.part == DEVICES:
        return {"part": DEVICES, **lists, **_named(index, [*devices, *vms]), **found.extra()}
    totals = {"devices_total": found.total, "vms_total": len(index.vms)}
    return {**index.rest, **lists, **totals, **_named(index, [*devices, *vms])}


def _named(index: Index, rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """The organizations the rows name, by ID, and the images."""
    names: set[str] = set()
    for row in rows:
        names.update(org for org in (row.get("owner_org"), row.get("org_id"), *row.get("org_ids", ())) if org)
    found: dict[str, Any] = {"orgs": [index.orgs[name] for name in sorted(names) if name in index.orgs]}
    if "images" in index.rest:
        found["images"] = index.rest["images"]
    return found


def pulls(whole: bytes, vms: Iterable[dict[str, Any]]) -> bytes:
    """The entries of the reader's own `ci_pulls` (JSON) that belong to the listed VMs."""
    listed = {(vm["vm_id"], vm.get("session_id")) for vm in vms}
    kept = [item for item in json.loads(whole) if (item["vm_id"], item["session_id"]) in listed]
    return json.dumps(kept, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
