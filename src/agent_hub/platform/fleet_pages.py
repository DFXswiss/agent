"""Pages of the platform overview (`GET /v1/platform/fleet`, contracts/changes/LISTS-ADMIN.md).

The stored answer (`agent_hub.platform.fleet_store`) holds every device and VM. A request with `limit` or `part` gets a
part of it:

- `limit`: the first `limit` devices with `devices_total`, of each at most `limit` VMs, and `vms_total`; every figure of
  the whole answer stays (`summary`, `hardware_total`, `work_state`, ...). Each device names the number of its VMs.
- `part=devices`: one page of the devices and the organizations they name, by `presence`, `kind`, `attention`, `q` or
  the one `device`, in the order of `sort` and `dir`.
- `part=vms`: one page of the VMs, by `device`, `group`, `state` and `q`, with the reader's `ci_pulls` of them.
- `part=summary`: the figures alone, with the numbers of the devices, of those low on capacity and of the VMs.
- `part=queue`: one page of the starts that wait on `device` for a VM. The stored answer holds only their numbers, so
  this part reads the device's newest report itself, with the right in one statement (`queue`).

`images` names the images of the listed VMs only, and a VM's `assignment.image` its place in that list.

**Order.** Devices by ID descending (a UUIDv7 begins with its time, so the newest comes first), or by `sort`, where
devices of the same value come the newest first in both directions. VMs by kind, then ID. The labels of the devices are
sealed: `sort=name` and `q` know only the names the hub itself has, the host name and the hardware name. A cursor names
the place of the last row and stays valid in the next stored answer; a device whose figure changed may move.

**Cost.** The answer is cut into the texts of its rows once per stored answer and process (`Index`, kept by
`fleet_store.Copies`), without reading them; a row is read from its JSON when a page or a filter first needs it. Read
whole, an answer of 10,000 devices and 10,000 VMs took up to 245 ms in the first request after each build.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import Any
from uuid import UUID

from agent_hub import collector
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.events.routes import parse_uuid
from agent_hub.monitoring.read import is_stale, stale_at
from agent_hub.platform import fleet

DEVICES, VMS, QUEUE, SUMMARY = PARTS = ("devices", "vms", "queue", "summary")
_PARAMETERS = {
    None: (),
    DEVICES: ("device", "presence", "kind", "attention", "sort", "dir", "q"),
    VMS: ("device", "group", "state", "q"),
    QUEUE: ("device", "kind"),
    SUMMARY: (),
}
"""The parameters each part takes beside `limit` and `before`."""
PRESENCES = ("online", "paused", "offline")
"""`paused` are the devices closed for new sessions, online or not."""
DEVICE_KINDS = ("platform", "org")
DIRECTIONS = ("asc", "desc")
SEARCH_MAX = 100
"""The longest `q`: a host name and a hardware name have at most so many characters."""
_NAME_BYTES = 100
"""How much of a name its place holds, as the cursor writes it."""
_STATE = re.compile(r"[a-z_]{1,32}")
_NUMBER = re.compile(r"\d+")

_DEVICE_HEAD, _VM_HEAD, _ORG_HEAD = b'{"device_id":"', b'{"vm_id":"', b'{"org_id":"'
_VM_PLACE = re.compile(rb'\{"vm_id":"([^"]*)","device_id":"([^"]*)","kind":"([^"]*)"')
_VM_SESSION = re.compile(rb'"session_id":"([^"]*)"')
_ID = 36
VM_PLACE = (int, str, str, str)


@dataclass(frozen=True)
class Asked:
    """A request: the page (`page.part` None for `limit` alone) and the parameters of its part, checked."""

    page: ordered.Wanted
    device: str | None = None
    presence: str | None = None
    kind: str | None = None
    attention: bool = False
    sort: str | None = None
    descending: bool = False
    search: str | None = None
    group: str | None = None
    state: str | None = None


class Rows:
    """The rows of one list by their number in it: their JSON texts, each read once when it is first needed."""

    def __init__(self, texts: list[bytes]) -> None:
        self.texts = texts
        self._read: list[dict[str, Any] | None] = [None] * len(texts)

    def __len__(self) -> int:
        return len(self.texts)

    def __getitem__(self, number: int) -> dict[str, Any]:
        row = self._read[number]
        if row is None:
            row = self._read[number] = json.loads(self.texts[number])
        return row


class Index:
    """One stored answer cut into its rows. What only some pages need - the places of the VMs, the values of a sort - is
    worked out when the first of them asks; two requests that ask at once work out the same."""

    def __init__(self, answer: bytes) -> None:
        self.answer = answer
        devices, vms, orgs, self.rest = _pieces(answer)
        self.devices, self.vms = Rows(devices), Rows(vms)
        self._orgs = orgs
        self._values: dict[str, list[ordered.Key]] = {}
        start = len(_DEVICE_HEAD)
        self.device_ids = [text[start : start + _ID].decode() for text in devices]

    @cached_property
    def number_of(self) -> dict[str, int]:
        """The number of each device by its ID."""
        return {device: number for number, device in enumerate(self.device_ids)}

    @cached_property
    def orgs(self) -> dict[str, bytes]:
        """The text of each organization by its ID."""
        start = len(_ORG_HEAD)
        return {text[start : start + _ID].decode(): text for text in self._orgs}

    @cached_property
    def vm_places(self) -> list[tuple[int, str, str, str]]:
        """The place of each VM (`_vm_place`)."""
        return [_vm_place(text) for text in self.vms.texts]

    @cached_property
    def of_device(self) -> dict[str, list[int]]:
        """The numbers of the VMs of each device, in the order of the pages."""
        places = self.vm_places
        found: dict[str, list[int]] = {}
        for number in sorted(range(len(places)), key=places.__getitem__):
            found.setdefault(places[number][2], []).append(number)
        return found

    def values(self, sort: str) -> list[ordered.Key]:
        """The values of every device in the order `sort`."""
        found = self._values.get(sort)
        if found is None:
            value = SORTS[sort][0]
            found = self._values[sort] = [value(self.devices[number]) for number in range(len(self.devices))]
        return found


def _vm_place(text: bytes) -> tuple[int, str, str, str]:
    """The place of a VM: its kind, its ID, and the device and the session, which tell two reports of one ID apart."""
    found = _VM_PLACE.match(text)
    session = _VM_SESSION.search(text)
    if found is None:
        raise RuntimeError("fleet: a VM of the stored answer does not begin with its ID, device and kind")
    vm, device, kind = (part.decode() for part in found.groups())
    return fleet.KIND_ORDER[kind], vm, device, "" if session is None else session[1].decode()


def _pieces(answer: bytes) -> tuple[list[bytes], list[bytes], list[bytes], dict[str, Any]]:
    """The texts of the devices, VMs and organizations of the answer as `fleet.encode` writes it, and its other members.
    The marks between the lists and rows hold quotes that JSON escapes inside a text, so no text can hold one. An
    answer of another form is read whole and written again."""
    marks = (b'{"devices":[', b'],"vms":[', b'],"orgs":[', b'],"summary":')
    ends = []
    at = 0
    for mark in marks:
        at = answer.find(mark, at)
        if at < 0:
            return _whole(answer)
        ends.append((at, at + len(mark)))
        at += len(mark)
    parts = [answer[ends[place][1] : ends[place + 1][0]] for place in range(3)]
    devices, vms, orgs = (_rows(part, head) for part, head in zip(parts, _HEADS, strict=True))
    rest = json.loads(b"{" + answer[ends[3][0] + 2 :])
    if ends[0][0] != 0 or rest["hardware_total"]["devices"] != len(devices):
        return _whole(answer)
    return devices, vms, orgs, rest


_HEADS = (_DEVICE_HEAD, _VM_HEAD, _ORG_HEAD)


def _rows(text: bytes, head: bytes) -> list[bytes]:
    """The objects of the list `text`, each of which begins with `head`."""
    if not text:
        return []
    first, *others = text.split(b"," + head)
    return [first, *(head + other for other in others)]


def _whole(answer: bytes) -> tuple[list[bytes], list[bytes], list[bytes], dict[str, Any]]:
    body = json.loads(answer)
    devices, vms, orgs = ([_json(row) for row in body.pop(name)] for name in (DEVICES, VMS, "orgs"))
    return devices, vms, orgs, body


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def asked(*, part: str | None, before: str | None, limit: str | None, **given: str | None) -> Asked | None:
    """The request of the query parameters, None without one. `400 request_invalid` at the first parameter its part does
    not take (`_PARAMETERS`) or whose value is none of its own."""
    page = ordered.asked(PARTS, part=part, before=before, limit=limit)
    named = {name: value for name, value in given.items() if value is not None}
    if page is None:
        if named:
            raise _invalid(next(iter(named)))
        return None
    for name in named:
        if name not in _PARAMETERS[page.part]:
            raise _invalid(name)
    if page.part == SUMMARY and (before is not None or limit is not None):
        raise _invalid("limit" if before is None else "before")
    known = {
        "presence": PRESENCES,
        "kind": fleet.QUEUE_KINDS if page.part == QUEUE else DEVICE_KINDS,
        "attention": ("1",),
        "sort": tuple(SORTS),
        "dir": DIRECTIONS,
        "group": fleet.GROUPS,
    }
    for name, values in known.items():
        if name in named and named[name] not in values:
            raise _invalid(name)
    if "dir" in named and "sort" not in named:
        raise _invalid("dir")
    if "state" in named and _STATE.fullmatch(named["state"]) is None:
        raise _invalid("state")
    search = named.get("q")
    if search is not None and (len(search) > SEARCH_MAX or not search.strip()):
        raise _invalid("q")
    try:
        device = parse_uuid(named.get("device"))
    except ValueError:
        raise _invalid("device") from None
    if page.part == QUEUE and device is None:
        raise _invalid("device")
    return Asked(
        page,
        device=None if device is None else str(device),
        presence=named.get("presence"),
        kind=named.get("kind"),
        attention="attention" in named,
        sort=named.get("sort"),
        descending=named.get("dir") == "desc",
        search=None if search is None else search.strip().casefold(),
        group=named.get("group"),
        state=named.get("state"),
    )


def needs_attention(device: dict[str, Any]) -> bool:
    """The device needs attention for its host (08-monitoring.md section 1.2, the rule of the web's
    `deviceNeedsAttention`): offline, not certified, not reachable, low on capacity or with an outdated runner. A VM
    set aside or short of memory is an event of that VM and does not count."""
    latest = device["latest"]
    runner = device.get("runner_version")
    return bool(
        not device["online"]
        or device["state"] != "active"
        or (latest is not None and latest.get("reachable") is False)
        or device["capacity_low"]
        or (runner is not None and runner["state"] == "below_minimum_version")
    )


def _name(device: dict[str, Any]) -> tuple[str]:
    """The name the hub knows, without regard to case and with its numbers in their order ("dfx2" before "dfx10"), cut
    to what a cursor holds."""
    text = str(device.get("host_name") or device.get("name_hint") or "").casefold()
    text = _NUMBER.sub(lambda found: found[0].zfill(6), text)
    text = text[:_NAME_BYTES]
    while not (text.isascii() and text.isprintable() and len(text) < _NAME_BYTES // 2) and (
        len(json.dumps(text)) > _NAME_BYTES
    ):
        text = text[:-1]
    return (text,)


def _state(device: dict[str, Any]) -> tuple[int]:
    """What needs attention first, then online before offline, then open before paused."""
    return (4 * (not needs_attention(device)) + 2 * (not device["online"]) + (device["pause"] is not None),)


def _share(value: float | None) -> tuple[float]:
    """A share; a device without one comes before every other."""
    return (-1.0 if value is None else float(value),)


def _vms_of(device: dict[str, Any]) -> int:
    """The listed VMs of the device."""
    return sum(device["group_counts"].values())


SORTS: dict[str, tuple[Callable[[dict[str, Any]], ordered.Key], tuple[type[ordered.Scalar], ...]]] = {
    "name": (_name, (str,)),
    "state": (_state, (int,)),
    "memory": (lambda device: _share((device["latest"] or {}).get("mem_share")), (float,)),
    "cpu": (lambda device: _share(device["cpu_share"]), (float,)),
    "disk_use": (lambda device: _share((device["latest"] or {}).get("disk_share")), (float,)),
    "active": (lambda device: (int(device["active"]["sessions"]), int(device["active"]["vms"])), (int, int)),
    "vms": (lambda device: (_vms_of(device),), (int,)),
}
"""The orders of the devices, ascending as the web's `deviceOrder`: the values of a device and their types."""


def _device_kept(device: dict[str, Any], wanted: Asked) -> bool:
    presence = wanted.presence
    if presence is not None:
        held = device["pause"] is not None if presence == "paused" else device["online"] is (presence == "online")
        if not held:
            return False
    if wanted.kind is not None and device["kind"] != wanted.kind:
        return False
    if wanted.attention and not needs_attention(device):
        return False
    names = (device.get("host_name"), device.get("name_hint"), device["device_id"])
    return wanted.search is None or _holds(names, wanted.search)


def _vm_kept(vm: dict[str, Any], wanted: Asked) -> bool:
    if wanted.group is not None and vm["group"] != wanted.group:
        return False
    if wanted.state is not None and vm["state"] != wanted.state:
        return False
    return wanted.search is None or _holds((vm["vm_id"], vm.get("session_id"), vm.get("task_id")), wanted.search)


def _holds(names: Iterable[str | None], search: str) -> bool:
    return any(search in name.casefold() for name in names if name is not None)


def _devices(index: Index, wanted: Asked) -> ordered.Page[int]:
    """The numbers of the devices of the page."""
    numbers: Iterable[int] = range(len(index.devices))
    if wanted.device is not None:
        numbers = [index.number_of[wanted.device]] if wanted.device in index.number_of else []
    if wanted.presence or wanted.kind or wanted.attention or wanted.search is not None:
        numbers = [number for number in numbers if _device_kept(index.devices[number], wanted)]
    values = None if wanted.sort is None else index.values(wanted.sort)
    forms = () if wanted.sort is None else SORTS[wanted.sort][1]
    sign = 1 if wanted.descending else -1  # devices of one value: the newest first in both directions

    def place(number: int) -> ordered.Key:
        newest = sign * int(index.device_ids[number].replace("-", ""), 16)
        return (newest,) if values is None else (*values[number], newest)

    page = wanted.page
    return ordered.page(
        list(numbers), place, (*forms, int), before=page.before, limit=page.limit, descending=wanted.descending
    )


def _vms(index: Index, wanted: Asked) -> ordered.Page[int]:
    """The numbers of the VMs of the page."""
    numbers: Iterable[int] = range(len(index.vms)) if wanted.device is None else index.of_device.get(wanted.device, [])
    if wanted.group is not None or wanted.state is not None or wanted.search is not None:
        numbers = [number for number in numbers if _vm_kept(index.vms[number], wanted)]
    page = wanted.page
    return ordered.page(list(numbers), index.vm_places.__getitem__, VM_PLACE, before=page.before, limit=page.limit)


def cut(index: Index, wanted: Asked) -> dict[str, Any]:
    """The part of the answer the request asks for (module docstring), without `ci_pulls`. The rows it reads form no
    cycle, so the search for cycles pauses meanwhile (`agent_hub.collector`)."""
    with collector.PAUSE:
        return _cut(index, wanted)


def _cut(index: Index, wanted: Asked) -> dict[str, Any]:
    part = wanted.page.part
    if part == SUMMARY:
        low = sum(text.count(b'"capacity_low":true') for text in index.devices.texts)
        totals = {"devices_total": len(index.devices), "low_total": low, "vms_total": len(index.vms)}
        return {"part": SUMMARY, **{key: value for key, value in index.rest.items() if key != "images"}, **totals}
    if part == VMS:
        page = _vms(index, wanted)
        vms, images = _with_images(index, page.rows)
        return {"part": VMS, VMS: vms, "orgs": _orgs(index, vms), "images": images, **page.extra()}
    found = _devices(index, wanted)
    listed = [index.devices[number] for number in found.rows]
    devices = [{**device, "vms_total": _vms_of(device)} for device in listed]
    if part == DEVICES:
        return {"part": DEVICES, DEVICES: devices, "orgs": _orgs(index, devices), **found.extra()}
    first = [vm for device in devices for vm in index.of_device.get(device["device_id"], [])[: wanted.page.limit]]
    vms, images = _with_images(index, first)
    lists = {DEVICES: devices, VMS: vms, "orgs": _orgs(index, [*devices, *vms]), "images": images}
    return {**index.rest, **lists, "devices_total": found.total, "vms_total": len(index.vms)}


def _with_images(index: Index, numbers: Iterable[int]) -> tuple[list[dict[str, Any]], list[str]]:
    """The VMs of `numbers` and the images they name, ascending; each VM names its image by the place in them."""
    vms = [index.vms[number] for number in numbers]
    whole = index.rest.get("images", [])
    used = sorted({vm["assignment"]["image"] for vm in vms if vm.get("assignment")} - {None})
    place = {image: number for number, image in enumerate(used)}
    listed = [
        {**vm, "assignment": {**given, "image": place[given["image"]]}}
        if (given := vm.get("assignment")) and given["image"] is not None
        else vm
        for vm in vms
    ]
    return listed, [whole[image] for image in used]


def _orgs(index: Index, rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The organizations the rows name, by ID."""
    names: set[str] = set()
    for row in rows:
        names.update(org for org in (row.get("owner_org"), row.get("org_id"), *row.get("org_ids", ())) if org)
    return [json.loads(index.orgs[name]) for name in sorted(names) if name in index.orgs]


def pulls(whole: bytes, vms: Iterable[dict[str, Any]]) -> bytes:
    """The entries of the reader's own `ci_pulls` (JSON) that belong to the listed VMs."""
    listed = {(vm["vm_id"], vm.get("session_id")) for vm in vms}
    return _json([item for item in json.loads(whole) if (item["vm_id"], item["session_id"]) in listed])


QUEUE_SQL = (
    f"SELECT EXISTS (SELECT 1 FROM hub.platform_role WHERE {fleet.ADMIN_WHERE}), q.ts, q.counts, q.entries"
    " FROM (SELECT %s::uuid AS id) k LEFT JOIN hub.device d ON d.id = k.id AND d.state <> 'removed'"
    " LEFT JOIN hub.device_vm_queue q ON q.device_id = d.id"
)
"""The right of the reader (`fleet.is_admin`) and the newest VM start queue of one device that is not removed, by its
primary key."""


def queue(pool: Any, user: UUID, wanted: Asked, now: datetime) -> dict[str, Any]:
    """`part=queue` (08-monitoring.md section 4.2): the device's newest report (`queue`: its time, whether it is stale,
    the number waiting per kind; null when the device reported none, is unknown or removed) and one page of the starts
    it named, the longest waiting first. A device names at most its 100 oldest starts: `total` counts these, `counts`
    all that wait. `403 forbidden` unless the user is a platform admin."""
    with pool.connection() as connection:
        row = connection.execute(QUEUE_SQL, (user, list(fleet.ADMIN_ROLES), wanted.device)).fetchone()
    if row is None or not row[0]:
        raise HubError("forbidden")
    _, ts, counts, entries = row
    report = None
    if ts is not None:
        stamp = format_time(ts)
        report = {"ts": stamp, "stale": is_stale({"ts": stamp}, now), "stale_at": stale_at(ts), "counts": counts}
    kept = [entry for entry in entries or () if wanted.kind is None or entry["kind"] == wanted.kind]
    # an entry has no ID: starts of one moment are told apart by their number among them
    kept.sort(key=lambda entry: (entry["since"], json.dumps(entry, sort_keys=True)))
    places: list[tuple[str, int]] = []
    for entry in kept:
        same = places[-1][1] + 1 if places and places[-1][0] == entry["since"] else 0
        places.append((entry["since"], same))
    page = ordered.page(
        range(len(kept)), places.__getitem__, (str, int), before=wanted.page.before, limit=wanted.page.limit
    )
    return {"part": QUEUE, QUEUE: report, "entries": [kept[number] for number in page.rows], **page.extra()}
