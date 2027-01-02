"""Pages of the platform overview (`GET /v1/platform/fleet`, contracts/changes/LISTS-ADMIN.md).

The stored answer (`agent_hub.platform.fleet_store`) holds every device and VM. A request with `limit` or `part` gets a
part of it:

- `limit`: the first `limit` devices with `devices_total`, of each at most `limit` VMs, and `vms_total`; every figure of
  the whole answer stays (`summary`, `hardware_total`, `work_state`, ...). Each device names the number of its VMs.
- `part=devices`: one page of the devices and the organizations they name, by `presence`, `kind`, `attention`, `q` or
  the one `device`, in the order of `sort` and `dir`.
- `part=vms`: one page of the VMs, by `device`, `group`, `state` and `q`, in the order of `sort` and `dir`, with the
  reader's `ci_pulls` of them.
- `part=summary`: the figures alone, with the numbers of the devices, of those low on capacity and of the VMs.
- `part=overview`: what the first page of the overview shows: the figures as with `limit`, the first `limit` devices of
  one `state` (`fleet_state.STATES`) and `kind` in the order of `sort` with their `total`, and the first `limit` devices
  that central work starts wait for, the oldest wait first (`waiting`, `waiting_total`). It names no VM.
- `part=device`: what the page of one `device` shows: the figures as with `limit`, the device, and the first `limit` VMs
  of each of its groups in one `state`; `groups` names of each group the `total` in that state and whether one of its
  VMs needs `attention`, whatever its state.
- `part=orgs`: one page of the organizations of one `device`, by ID, with `sort` the `newest` or the `oldest` first (a
  UUIDv7 begins with its time, so the order by ID is `oldest`; `orgs_page`). The stored answer names the first
  `fleet.ORG_IDS_MAX` of a device and their number (`orgs_total`), so the page itself comes from the memberships.
- `part=queue`: one page of the starts that wait on `device` for a VM. The stored answer holds only their numbers, so
  this part reads the device's newest report itself, with the right in one statement (`queue`).

`images` names the images of the listed VMs only, and a VM's `assignment.image` its place in that list.

What an operator changed since the build (`fleet.Marks`) the hub stores with the change (`moved`), and a request lays it
over the rows, the orders, the filters and the figures (`View`), also for the whole answer (`View.whole`).

**Order.** Devices by ID descending (a UUIDv7 begins with its time, so the newest comes first), or by `sort`, where
devices of the same value come the newest first in both directions. VMs by kind, then ID (`sort=kind`), or with
`sort=memory` by the share of their memory in use (`memory_share`), those of one share by kind and ID and those without
the figure last, in both directions. The labels of the devices are sealed: `sort=name` and `q` know only the names the
hub itself has, the host name and the hardware name. A cursor names the place of the last row and stays valid in the
next stored answer; a device or VM whose figure changed may move.

**Numbers.** The build also counts what the pages say of their lists and stores it (KONZEPT E-101): `devices_total`,
`vms_total`, `low_total`, `waiting_total`, the `total` of `part=devices` and `part=overview` for every choice of their
filters, also of the one `device`, that of `part=vms` for every group and state, also of one device, and the `vms_total`
and the `groups` of each device. An operator's change counts them again and stores them with itself (`moved`). A request
reads them and counts itself only what a search `q` finds, for no build knows its text, and the starts a device named in
its report (`part=queue`, at most 100).

**Cost.** The build prepares what a page needs beside its rows and stores it with the answer (`prepared`): where each
row begins, its rank in every order, and what the filters compare. A request reads of it only the sections its page
uses (`Index`), and of the answer only the rows it lists: an answer of 10,000 devices and 10,000 VMs (32 MB) cut into
its rows by the first request after each build took up to 181 ms.
"""

from __future__ import annotations

import json
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cached_property
from hashlib import sha256
from itertools import accumulate, chain
from typing import Any
from uuid import UUID

from agent_hub import collector
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import ordered, paging, views
from agent_hub.events.routes import parse_uuid
from agent_hub.monitoring.read import is_stale, share, stale_at
from agent_hub.platform import fleet, fleet_state

DEVICES, VMS, QUEUE, SUMMARY, OVERVIEW, DEVICE, ORGS = PARTS = (
    "devices",
    "vms",
    "queue",
    "summary",
    "overview",
    "device",
    "orgs",
)
_PARAMETERS = {
    None: (),
    DEVICES: ("device", "presence", "kind", "attention", "sort", "dir", "q"),
    VMS: ("device", "group", "state", "sort", "dir", "q"),
    QUEUE: ("device", "kind"),
    SUMMARY: (),
    OVERVIEW: ("state", "kind", "sort", "dir"),
    DEVICE: ("device", "state"),
    ORGS: ("device", "sort"),
}
"""The parameters each part takes beside `limit` and `before`."""
PRESENCES = ("online", "paused", "offline")
"""`paused` are the devices closed for new sessions, online or not."""
DEVICE_KINDS = ("platform", "org")
DIRECTIONS = ("asc", "desc")
SEARCH_MAX = 100
"""The longest `q`: a host name and a hardware name have at most so many characters."""
ORGS_SHOWN = 10
"""The organizations a device of a part names, the preview of a list (06-web.md section 12.3c); `part=orgs` has all."""
_NAME_BYTES = 100
"""How much of a name a cursor holds, as it writes it."""
_CHARACTER_BYTES = 12
"""The most a cursor writes for one character."""
_STATE = re.compile(r"[a-z_]{1,32}")
_NUMBER = re.compile(r"\d+")

VM_PLACE = (int, str, str, str)
_IMAGE = re.compile(rb'"image":(\d+)')
"""The image in the text of a VM: a text inside the row escapes its quotes, so it holds none."""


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


ONLINE, PAUSED, PLATFORM, ACTIVE, TROUBLE, LOW = (1 << place for place in range(6))
"""The marks of a device in the section `flags`: what the filters, the orders `state` and `status` and `low_total`
compare. `TROUBLE`: it needs attention whatever its `state` (`_trouble`). Above them stands the place of its one state
(`status`) in `fleet_state.STATES` (`_status_rank`)."""
_STATUS = 1 << 6
_FLAGS = range(_STATUS * len(fleet_state.STATES))
_NEWEST = "newest"
WAITING = "waiting"
_VM_MEMORY = "vm_memory"
_VM_KIND = "kind"
VM_SORTS = (_VM_KIND, "memory")
"""The orders of the VMs: their own one by name, which has no direction, and the one beside it."""
_SEPARATOR = "\0"
"""Between the texts of a row that `q` compares; no text of the database holds it and `asked` refuses it."""


def _vm_place(vm: dict[str, Any]) -> tuple[int, str, str, str]:
    """The place of a VM: its kind, its ID, and the device and the session, which tell two reports of one ID apart."""
    return fleet.KIND_ORDER[vm["kind"]], vm["vm_id"], vm["device_id"], vm.get("session_id") or ""


def prepared(body: dict[str, Any], places: dict[str, list[int]], pulls: Sequence[dict[str, Any]]) -> bytes:
    """The index of the answer `body` that `fleet.written` wrote with its rows at `places`, and of the orgs' own parts
    `pulls` of its CI checks (`fleet.CI_PULLS`): one line of JSON per section, the first the names of the others. A row
    is named by its number in its list.

    - `rest`: the answer's members beside its lists; `devices`, `vms`, `orgs`: where the rows begin;
    - per device `flags`, the `names` that `q` compares and its rank in each of `SORTS` (`by_...`) but `state` and
      `status`, which follow from the flags; `newest`: the devices, the newest first; `waiting`: those that central work
      starts wait for, the oldest wait first;
    - `vm_order`: the VMs in the order of the pages; `vm_owned`: those of one device after the other, those of device
      `n` from `vm_from[n]`;
    - per VM `vm_groups`, `vm_states`, the `vm_names` that `q` compares, its `vm_images`, its organization (`vm_orgs`, a
      number as well) and its rank by the share of its memory in use (`vm_memory`);
    - `totals`: the numbers of the devices, of those low on capacity, of those starts wait for and of the VMs,
      `devices_by` the number of the devices each choice of the filters keeps (`_KEPT`), `alone` per flags of a device
      the same numbers of the list of this one device (none for a choice that leaves it out) and `vms_by` the number of
      the VMs per group and state (`_vm_keys`);
    - `vm_counts`: every different count of the VMs of one device, `totals` as `vms_by` and `attention` the groups with
      a VM that needs attention; `vm_counted`: per device the place of its count in it;
    - per CI check the JSON of its entry in `ci_pulls` (`pulls`), its organization's ID (`pull_orgs`) and its VM
      (`pull_vms`)."""
    devices, vms = body[DEVICES], body[VMS]
    newest = sorted(range(len(devices)), key=lambda number: devices[number]["device_id"], reverse=True)
    sections: dict[str, Any] = {
        "rest": {key: value for key, value in body.items() if key not in fleet.LISTS},
        **places,
        "flags": [_flags(device) for device in devices],
        "names": [_joined(device.get("host_name"), device.get("name_hint"), device["device_id"]) for device in devices],
        _NEWEST: newest,
        WAITING: sorted(
            (number for number in newest if devices[number].get("work_starts")),
            key=lambda number: devices[number]["work_starts"]["oldest_since"],
        ),
    }
    for sort, (value, _) in SORTS.items():
        if sort not in _BY_FLAGS:
            sections[f"by_{sort}"] = _ranks([value(device) for device in devices])
    order = sorted(range(len(vms)), key=lambda number: _vm_place(vms[number]))
    owned: dict[str, list[int]] = {device["device_id"]: [] for device in devices}
    for number in order:
        owned.setdefault(vms[number]["device_id"], []).append(number)
    sections["vm_order"] = order
    sections["vm_owned"] = list(chain.from_iterable(owned.values()))
    sections["vm_from"] = list(accumulate(map(len, owned.values()), initial=0))
    sections["vm_groups"] = [vm["group"] for vm in vms]
    sections["vm_states"] = [vm["state"] for vm in vms]
    sections["vm_names"] = [_joined(vm["vm_id"], vm.get("session_id"), vm.get("task_id")) for vm in vms]
    sections["vm_images"] = [(vm.get("assignment") or {}).get("image") for vm in vms]
    sections[_VM_MEMORY] = _vm_ranks(vms)
    vms_by, sections["vm_counts"], sections["vm_counted"] = _vm_counts(devices, vms)
    sections["totals"] = _totals(sections["flags"], len(sections[WAITING]), len(vms), vms_by)
    org_numbers = {org["org_id"]: number for number, org in enumerate(body["orgs"])}
    sections["vm_orgs"] = [org_numbers.get(vm["org_id"]) for vm in vms]
    reports = {(vm["vm_id"], vm.get("session_id")): number for number, vm in enumerate(vms)}
    sections["pull_vms"] = [reports.get((pull["vm_id"], pull["session_id"])) for pull in pulls]
    parts = fleet.ci_pull_parts(pulls)
    sections["pull_orgs"] = [org for org, _ in parts]
    sections["pulls"] = [part.decode() for _, part in parts]
    return b"\n".join((_json(list(sections)), *(_json(section) for section in sections.values())))


def _ranks(values: list[Any]) -> list[int]:
    """The rank of each value among the different ones, ascending."""
    ranks = {found: rank for rank, found in enumerate(sorted(set(values)))}
    return [ranks[found] for found in values]


def _vm_ranks(vms: Iterable[dict[str, Any]]) -> list[int]:
    """The rank of each VM by the share of its memory in use, as its row names it (`memory_share`), ascending; -1 for
    one without the figure, which comes last in both directions."""
    shares = [vm.get("memory_share") for vm in vms]
    ranks = {found: rank for rank, found in enumerate(sorted({found for found in shares if found is not None}))}
    return [ranks.get(found, -1) for found in shares]


def _joined(*names: str | None) -> str:
    return _SEPARATOR.join((name or "").casefold() for name in names)


def _key(*choices: str | None) -> str:
    """The name of a number the build stores for one choice of some filters (None: not chosen)."""
    return "|".join(choice or "" for choice in choices)


def _totals(flags: Iterable[int], waiting: int, vms: int, vms_by: Mapping[str, int]) -> dict[str, Any]:
    """The section `totals` (`prepared`) of devices with these `flags`, `waiting` of them with starts that wait."""
    marked = Counter(flags)
    return {
        "devices_total": marked.total(),
        "low_total": sum(number for held, number in marked.items() if held & LOW),
        "waiting_total": waiting,
        "vms_total": vms,
        "devices_by": {
            key: sum(number for held, number in marked.items() if held in kept) for key, kept in _KEPT.items()
        },
        "alone": {str(held): {key: 1 for key, kept in _KEPT.items() if held in kept} for held in sorted(marked)},
        "vms_by": dict(vms_by),
    }


def _vm_keys(group: str, state: str) -> tuple[str, ...]:
    """The choices of `group` and `state` that keep a VM of this group in this state."""
    return _key(group, state), _key(group, None), _key(None, state), _key(None, None)


def _vm_counts(
    devices: Sequence[dict[str, Any]], vms: Sequence[dict[str, Any]]
) -> tuple[dict[str, int], list[dict[str, Any]], list[int]]:
    """`vms_by` of `totals`, `vm_counts` and `vm_counted` (`prepared`)."""
    every = Counter[str]()
    of_device: dict[str, Counter[str]] = {}
    for (device, group, state), number in Counter((vm["device_id"], vm["group"], vm["state"]) for vm in vms).items():
        own = of_device.setdefault(device, Counter())
        for key in _vm_keys(group, state):
            every[key] += number
            own[key] += number
    attention: dict[str, set[str]] = {}
    for vm in filter(_alarmed, vms):
        attention.setdefault(vm["device_id"], set()).add(vm["group"])
    places: dict[tuple[Any, ...], int] = {}
    counted = []
    for device in devices:
        totals = of_device.get(device["device_id"], Counter())
        found = tuple(sorted(totals.items())), tuple(sorted(attention.get(device["device_id"], ())))
        counted.append(places.setdefault(found, len(places)))
    counts = [{"totals": dict(totals), "attention": list(groups)} for totals, groups in places]
    return dict(every), counts, counted


class Index:
    """One stored answer with its index (`prepared`), each section read when a page first needs it."""

    def __init__(self, answer: bytes, stored: bytes) -> None:
        self.answer = answer
        head, *self._texts = stored.split(b"\n")
        self._place = {name: place for place, name in enumerate(json.loads(head))}
        self._read: dict[str, Any] = {}

    @classmethod
    def made(cls, answer: bytes, pulls: Sequence[dict[str, Any]]) -> Index:
        """The index of an answer a hub of a release before it stored, until the next build of this release."""
        body = json.loads(answer)
        answer, places = fleet.encoded(body)
        return cls(answer, prepared(body, places, pulls))

    def __getitem__(self, section: str) -> Any:
        found = self._read.get(section)
        if found is None:
            found = self._read[section] = json.loads(self._texts[self._place[section]])
        return found

    def text(self, kind: str, number: int) -> bytes:
        """The JSON of row `number` of the list `kind`."""
        places = self[kind]
        return self.answer[places[number] : places[number + 1] - 1]

    def rows(self, kind: str, left: Set[int], instead: Mapping[int, bytes]) -> bytes:
        """The rows of the list `kind`, joined, without those `left` out and with other texts `instead` of some."""
        places = self[kind]
        pieces = []
        start = 0
        for number in (*sorted(left | instead.keys()), len(places) - 1):
            if start < number:
                pieces.append(self.answer[places[start] : places[number] - 1])
            if number in instead and number not in left:
                pieces.append(instead[number])
            start = number + 1
        return b",".join(pieces)

    @cached_property
    def vm_memory(self) -> list[int]:
        """The section `vm_memory`. The index a hub of a release before it stored has none: it is made of the rows once
        then, until the next build of this release."""
        if _VM_MEMORY in self._place:
            stored: list[int] = self[_VM_MEMORY]
            return stored
        return _vm_ranks(json.loads(self.text(VMS, number)) for number in range(len(self[VMS]) - 1))

    @cached_property
    def orgs(self) -> dict[str, int]:
        """The number of each organization by its ID."""
        start = len('{"org_id":"')
        end = start + 36
        return {self.answer[at + start : at + end].decode(): number for number, at in enumerate(self["orgs"][:-1])}

    @cached_property
    def numbers(self) -> dict[str, int]:
        """The number of each device by its ID."""
        return {names.rsplit(_SEPARATOR, 1)[1]: number for number, names in enumerate(self["names"])}

    def pulls(self, orgs: Set[str], vms: Set[int] | None = None) -> bytes:
        """`ci_pulls` of the reader of `orgs` as JSON, with `vms` only the entries of those VMs."""
        found = [number for number, org in enumerate(self["pull_orgs"]) if org in orgs] if orgs else []
        if vms is not None:
            of = self["pull_vms"]
            found = [number for number in found if of[number] in vms]
        texts = self["pulls"] if found else ()
        return _list(texts[number].encode() for number in found)

    def owned(self, device: int) -> list[int]:
        """The VMs of a device in the order of the pages."""
        first = self["vm_from"]
        found: list[int] = self["vm_owned"][first[device] : first[device + 1]]
        return found

    def vms_of(self, device: int, group: str | None = None, state: str | None = None) -> int:
        """The number of the VMs of a device in the group and the state, as the build counted them."""
        return int(self["vm_counts"][self["vm_counted"][device]]["totals"].get(_key(group, state), 0))

    def attention(self, device: int) -> list[str]:
        """The groups of a device with a VM that needs attention."""
        found: list[str] = self["vm_counts"][self["vm_counted"][device]]["attention"]
        return found


def moved(index: Index, marks: fleet.Marks, held: Mapping[str, Any] | None = None) -> str | None:
    """What an operator changed since the build of the answer (`fleet.Marks` of the changed devices) as JSON, None when
    it changes nothing: the hub stores it beside the answer when the change is made (`fleet_store.lay`), and a request
    lays it over the answer without counting (`View`, KONZEPT E-101).

    - `gone`: the devices that left the answer with their VMs (retired: `removed`, or no row any more);
    - `rows`: per changed device its `state`, `pause` and `vm_class` now, with the one state (`status`) that follows
      from them; `flags`: per changed device its flags now;
    - `figures`: the figures of the answer as they stand now (`fleet.figures_after`);
    - `totals`: the numbers of the lists now, as the section `totals` (`prepared`);
    - `marks`: `held`, what each changed device holds now as the database writes it (`fleet.MARK_SQL`, null without a
      row): a read compares the devices with it (`fleet_store.READ_SQL`) and serves nothing that misses a change."""
    gone: list[int] = []
    rows: dict[int, dict[str, Any]] = {}
    before: list[dict[str, Any]] = []
    now: list[dict[str, Any]] = []
    flags = list(index["flags"])
    for device in sorted(marks):
        number = index.numbers.get(device)
        if number is None:
            continue
        state, pause, vm_class = marks[device]
        if state in (None, "removed"):
            gone.append(number)
            continue
        row = json.loads(index.text(DEVICES, number))
        change: dict[str, Any] = {"state": state, "pause": pause, "vm_class": vm_class}
        change["status"] = fleet_state.status_of({**row, **change})  # follows the changed pause and device state
        before.append(row)
        now.append({**row, **change})
        rows[number] = change
        flags[number] = _flags(now[-1])
    if not gone and not rows:
        return None
    left = set(gone)
    dropped = [vm for number in gone for vm in index.owned(number)]
    totals = index["totals"]
    vms_by = Counter[str](totals["vms_by"])
    for number in gone:
        vms_by.subtract(index["vm_counts"][index["vm_counted"][number]]["totals"])
    figures = fleet.figures_after(
        index["rest"],
        [json.loads(index.text(DEVICES, number)) for number in gone],
        [json.loads(index.text(VMS, number)) for number in dropped],
        list(zip(before, now, strict=True)),
    )
    value = {
        "gone": gone,
        "rows": rows,
        "flags": {number: flags[number] for number in rows},
        "figures": figures,
        "totals": _totals(
            (held for number, held in enumerate(flags) if number not in left),
            totals["waiting_total"] - len(left.intersection(index[WAITING])),
            totals["vms_total"] - len(dropped),
            vms_by,
        ),
        "marks": held or {},
    }
    return _json(value).decode()


class View:
    """An answer with what an operator changed since its build, as the hub stored it with the change (`moved`): a
    retired device leaves it with its VMs, and a changed `state`, `pause`, `vm_class` and `status` take the device's
    place. Every number is one the hub stored, of the build or of the change; none is counted here."""

    def __init__(self, index: Index, changes: str | None) -> None:
        self.index = index
        self._moved: dict[str, Any] = {} if changes is None else json.loads(changes)
        self._rows: dict[int, dict[str, Any]] = {int(key): row for key, row in self._moved.get("rows", {}).items()}
        self.dropped: set[int] = set(self._moved.get("gone", ()))
        self.dropped_vms = {vm for number in self.dropped for vm in index.owned(number)}

    @cached_property
    def flags(self) -> list[int]:
        """The section `flags` as the devices stand now."""
        flags: list[int] = self.index["flags"]
        if self._rows:
            flags = list(flags)
            for number, now in self._moved["flags"].items():
                flags[int(number)] = now
        return flags

    @cached_property
    def rest(self) -> dict[str, Any]:
        """The members of the answer beside its lists, the figures as they stand now."""
        return {**self.index["rest"], **self._moved.get("figures", {})}

    @property
    def totals(self) -> dict[str, Any]:
        """The section `totals` as the devices stand now."""
        found: dict[str, Any] = self._moved["totals"] if self._moved else self.index["totals"]
        return found

    def devices_by(self, wanted: Asked) -> int:
        """The number of the devices the filters of the request keep, also of its one device, without its search."""
        if wanted.device is None:
            return int(self.totals["devices_by"][_filters(wanted)])
        number = self.index.numbers.get(wanted.device)
        if number is None or number in self.dropped:
            return 0
        return int(self.totals["alone"][str(self.flags[number])].get(_filters(wanted), 0))

    def vms_by(self, wanted: Asked) -> int:
        """The number of the VMs of the request's group and state, also of its one device, without its search."""
        if wanted.device is None:
            return int(self.totals["vms_by"].get(_key(wanted.group, wanted.state), 0))
        number = self.index.numbers.get(wanted.device)
        return 0 if number is None or number in self.dropped else self.index.vms_of(number, wanted.group, wanted.state)

    def device(self, number: int) -> dict[str, Any]:
        return {**json.loads(self.index.text(DEVICES, number)), **self._rows.get(number, {})}

    def whole(self) -> bytes:
        """The whole answer; only the changed rows and the figures are written again."""
        if not self._moved:
            return self.index.answer
        changed = {number: _json(self.device(number)) for number in self._rows}
        lists = {
            DEVICES: self.index.rows(DEVICES, self.dropped, changed),
            VMS: self.index.rows(VMS, self.dropped_vms, {}),
            "orgs": self.index.rows("orgs", set(), {}),
        }
        return _object({name: _list([text]) for name, text in lists.items()}, self.rest)


def _object(lists: Mapping[str, bytes], members: Mapping[str, Any]) -> bytes:
    """A JSON object of `lists`, whose values are JSON, and then `members`."""
    texts = [_json(name) + b":" + text for name, text in lists.items()]
    if members:
        texts.append(_json(members)[1:-1])
    return b"{" + b",".join(texts) + b"}"


def _list(rows: Iterable[bytes]) -> bytes:
    return b"[" + b",".join(rows) + b"]"


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _search(text: str | None) -> str | None:
    """The text of `q` as the names are compared, None without one (`400 request_invalid` for one out of its form)."""
    if text is None:
        return None
    if len(text) > SEARCH_MAX or not text.strip() or _SEPARATOR in text:
        raise _invalid("q")
    return text.strip().casefold()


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
    if page.part in (OVERVIEW, DEVICE) and before is not None:
        raise _invalid("before")
    known = {
        "presence": PRESENCES,
        "kind": fleet.QUEUE_KINDS if page.part == QUEUE else DEVICE_KINDS,
        **({"state": fleet_state.STATES} if page.part == OVERVIEW else {}),
        "attention": ("1",),
        "sort": {VMS: VM_SORTS, ORGS: views.SORTS}.get(page.part or "", tuple(SORTS)),
        "dir": DIRECTIONS,
        "group": fleet.GROUPS,
    }
    for name, values in known.items():
        if name in named and named[name] not in values:
            raise _invalid(name)
    own_order = page.part == VMS and named.get("sort") == _VM_KIND
    if "dir" in named and ("sort" not in named or own_order):
        raise _invalid("dir")
    if "state" in named and _STATE.fullmatch(named["state"]) is None:
        raise _invalid("state")
    search = _search(named.get("q"))
    try:
        device = parse_uuid(named.get("device"))
    except ValueError:
        raise _invalid("device") from None
    if page.part in (QUEUE, DEVICE, ORGS) and device is None:
        raise _invalid("device")
    return Asked(
        page,
        device=None if device is None else str(device),
        presence=named.get("presence"),
        kind=named.get("kind"),
        attention="attention" in named,
        sort=None if own_order else named.get("sort"),
        descending=named.get("dir") == "desc",
        search=search,
        group=named.get("group"),
        state=named.get("state"),
    )


def misses(wanted: Asked | None, changed: Mapping[str, str]) -> bool:
    """Whether what a request asks for (None: the whole answer) shows one of the `changed` devices (its ID and its state
    now), which changed since the build without the change laid over the answer (`fleet_store.read`), or a number it
    moves:

    - `part=orgs` and `part=vms` show nothing of a device's `fleet.Marks` but whether it is listed: only a removed
      device counts;
    - these two and `part=devices` of one `device`: that device alone;
    - every other part: its rows, its order or the figures of the platform hold each device."""
    if wanted is None:
        return bool(changed)
    part = wanted.page.part
    if part in (ORGS, VMS):
        changed = {device: state for device, state in changed.items() if state == "removed"}
    if part in (ORGS, VMS, DEVICES) and wanted.device is not None:
        return wanted.device in changed
    return bool(changed)


def needs_attention(device: dict[str, Any]) -> bool:
    """The device needs attention for its host (08-monitoring.md section 1.2, the rule of the web's
    `deviceNeedsAttention`): offline, not certified, not reachable, low on capacity or with an outdated runner. A VM
    set aside or short of memory is an event of that VM and does not count."""
    return device["state"] != "active" or _trouble(device)


def _trouble(device: dict[str, Any]) -> bool:
    """`needs_attention` for another reason than the device's `state`."""
    latest = fleet.view(device["latest"])
    runner = device.get("runner_version")
    return bool(
        not device["online"]
        or (latest is not None and latest.get("reachable") is False)
        or device["capacity_low"]
        or (runner is not None and runner["state"] == "below_minimum_version")
    )


def _flags(device: dict[str, Any]) -> int:
    marks = {
        ONLINE: device["online"],
        PAUSED: device["pause"] is not None,
        PLATFORM: device["kind"] == "platform",
        ACTIVE: device["state"] == "active",
        TROUBLE: _trouble(device),
        LOW: device["capacity_low"],
    }
    return sum(mark for mark, held in marks.items() if held) + _STATUS * _status(device)[0]


def _attention(flags: int) -> bool:
    """`needs_attention` of the device with these flags."""
    return bool(flags & TROUBLE or not flags & ACTIVE)


def _name(device: dict[str, Any]) -> tuple[str]:
    """The name the hub knows, without regard to case and with its numbers in their order ("dfx2" before "dfx10")."""
    text = str(device.get("host_name") or device.get("name_hint") or "").casefold()
    return (_NUMBER.sub(lambda found: found[0].zfill(6), text),)


def _name_place(name: str) -> tuple[str, int]:
    """The place of a name as a cursor holds it: its beginning and whether that is the whole name (0) or not (1).
    Whether the beginning goes on after a character depends on the characters before it alone, so the beginnings have
    the order of the names, and a whole name comes before the longer ones that begin with it."""
    held = 2
    for end, character in enumerate(name):
        if held > _NAME_BYTES - _CHARACTER_BYTES:
            return name[:end], 1
        held += len(json.dumps(character)) - 2
    return name, 0


def _name_mark(name: str) -> int:
    """What a cursor holds beside the beginning of a long name (`_name_place`): a fingerprint of the whole name, so a
    device whose name changed behind the beginning is told from one that kept it. Always above 1, what a cursor named in
    this place before it held a fingerprint."""
    return 2 + int.from_bytes(sha256(name.encode()).digest()[:8])


def _by_name(view: View, numbers: list[int], page: ordered.Wanted, *, descending: bool) -> ordered.Page[int]:
    """The page of `numbers`, which stand in the order of their names, the newest of one name first. Its cursor names
    the last row by its name (`_name_place`) and its ID, never by a place among the names, which every build counts
    anew. A cursor holds a long name in part only, with a fingerprint of the whole (`_name_mark`): the page goes on
    behind the device of that ID while it still has this name. One that left or has another name, also one with the
    same beginning, gives the place in front of the long names of that beginning: their devices may come a second time,
    none is left out."""
    index, sign = view.index, 1 if descending else -1

    def newest(number: int) -> int:
        return sign * int(view.device(number)["device_id"].replace("-", ""), 16)

    def place(number: int) -> tuple[str, int, int]:
        return (*_name_place(_name(view.device(number))[0]), newest(number))

    def named_by(number: int) -> str:
        name = _name(view.device(number))[0]
        beginning, long = _name_place(name)
        return ordered.cursor((beginning, _name_mark(name) if long else 0, newest(number)))

    start = 0
    if page.before is not None:
        beginning, mark, named = ordered.parsed(page.before, (str, int, int))
        last = int(named)
        key: Callable[[int], ordered.Key] = place
        after: ordered.Key = (beginning, 0, last)
        if mark:
            ranks = index["by_name"]
            row = index.numbers.get(str(UUID(int=sign * last))) if 0 <= sign * last < 1 << 128 else None
            name = "" if row is None else _name(view.device(row))[0]
            if row is not None and _name_mark(name) == mark and _name_place(name) == (beginning, 1):
                key, after = (lambda number: (ranks[number], newest(number))), (ranks[row], last)
            else:
                after = (beginning, 1, sign << 128)
        start = bisect_left(numbers, True, key=lambda n: key(n) < after if descending else key(n) > after)
    kept, more = paging.cut(numbers[start : start + page.limit + 1], page.limit)
    return ordered.Page(kept, named_by(kept[-1]) if more else None, len(numbers))


def _state(device: dict[str, Any]) -> tuple[int]:
    """What needs attention first, then online before offline, then open before paused."""
    return (_state_rank(_flags(device)),)


def _state_rank(flags: int) -> int:
    return 4 * (not _attention(flags)) + 2 * (not flags & ONLINE) + bool(flags & PAUSED)


def _status(device: dict[str, Any]) -> tuple[int]:
    """The one state of the device in its precedence: offline, paused, restricted, online."""
    return (fleet_state.STATES.index((device.get("status") or fleet_state.status_of(device))["state"]),)


def _status_rank(flags: int) -> int:
    return flags // _STATUS


_BY_FLAGS = {
    "state": [_state_rank(flags) for flags in _FLAGS],
    "status": [_status_rank(flags) for flags in _FLAGS],
}
"""The orders whose value follows from the flags, so also from what an operator changed since the build: the rank of
each value of the flags."""


def _load(device: dict[str, Any]) -> tuple[int]:
    """The one load figure in percent; a device without one comes before every other."""
    used = device.get("load_use")
    return (-1 if used is None else int(used["pct"]),)


def _alarmed(vm: dict[str, Any]) -> bool:
    """The VM needs attention (the rule of the web's `vmNeedsAttention`): it was set aside after a failed restart, or
    its newest memory sample raised an alarm (08-monitoring.md section 1.1)."""
    latest = fleet.view(vm["latest"])
    return bool(vm["broken"] or (latest is not None and latest.get("mem_alarms")))


def _share(value: float | None) -> tuple[float]:
    """A share; a device without one comes before every other."""
    return (-1.0 if value is None else float(value),)


def _used(device: dict[str, Any], what: str) -> tuple[float]:
    """The share of its memory (`mem`) or disk in use, as the device's newest sample names it (`mem_share`), worked out
    from its values: the sample the build holds names no share (`fleet.Latest`). A stale sample gives none, as its
    `cpu_share` is null (contracts/changes/HOST-CPU-SPLIT.md)."""
    latest = None if device["stale"] else fleet.view(device["latest"])
    return _share(None if latest is None else share(latest[f"{what}_used_bytes"], latest[f"{what}_limit_bytes"]))


def _vms_of(device: dict[str, Any]) -> int:
    """The listed VMs of the device."""
    return sum(device["group_counts"].values())


SORTS: dict[str, tuple[Callable[[dict[str, Any]], ordered.Key], tuple[type[ordered.Scalar], ...]]] = {
    "name": (_name, (str,)),
    "state": (_state, (int,)),
    "status": (_status, (int,)),
    "load": (_load, (int,)),
    "memory": (lambda device: _used(device, "mem"), (float,)),
    "cpu": (lambda device: _share(device["cpu_share"]), (float,)),
    "disk_use": (lambda device: _used(device, "disk"), (float,)),
    "active": (lambda device: (int(device["active"]["sessions"]), int(device["active"]["vms"])), (int, int)),
    "vms": (lambda device: (_vms_of(device),), (int,)),
}
"""The orders of the devices, ascending: the values of a device and their types. `cpu`, `memory` and `disk_use` compare
what is in use; the web orders the whole answer itself, by what is free (`deviceOrder`)."""


def _flags_kept(flags: int, wanted: Asked) -> bool:
    presence = wanted.presence
    if presence is not None:
        held = flags & PAUSED if presence == "paused" else bool(flags & ONLINE) is (presence == "online")
        if not held:
            return False
    if wanted.kind is not None and bool(flags & PLATFORM) is not (wanted.kind == "platform"):
        return False
    if wanted.state is not None and fleet_state.STATES[_status_rank(flags)] != wanted.state:
        return False
    return not wanted.attention or _attention(flags)


def _filters(wanted: Asked) -> str:
    """The name of the request's choice of the filters of the devices."""
    return _key(wanted.presence, wanted.kind, "1" if wanted.attention else None, wanted.state)


def _kept_flags() -> dict[str, frozenset[int]]:
    """The flags each choice of the filters of the devices keeps, by its name (`_filters`)."""
    page = ordered.Wanted(DEVICES, 1)
    choices = (
        Asked(page, presence=presence, kind=kind, attention=attention, state=state)
        for presence in (None, *PRESENCES)
        for kind in (None, *DEVICE_KINDS)
        for attention in (False, True)
        for state in (None, *fleet_state.STATES)
    )
    return {_filters(wanted): frozenset(flags for flags in _FLAGS if _flags_kept(flags, wanted)) for wanted in choices}


_KEPT = _kept_flags()


def _devices(view: View, wanted: Asked) -> ordered.Page[int]:
    """The numbers of the devices of the page."""
    index, sort, descending = view.index, wanted.sort, wanted.descending
    numbers = index[_NEWEST]
    if sort is not None:  # devices of one value stay the newest first in both directions
        by_flags = _BY_FLAGS.get(sort)
        ranks = index[f"by_{sort}"] if by_flags is None else list(map(by_flags.__getitem__, view.flags))
        numbers = sorted(numbers, key=ranks.__getitem__, reverse=descending)
    if wanted.device is not None:
        numbers = [index.numbers[wanted.device]] if wanted.device in index.numbers else []
    if view.dropped:
        numbers = [number for number in numbers if number not in view.dropped]
    if wanted.presence or wanted.kind or wanted.attention or wanted.state:
        kept = _KEPT[_filters(wanted)]
        numbers = [number for number in numbers if view.flags[number] in kept]
    if wanted.search is not None:
        numbers = [number for number in numbers if wanted.search in index["names"][number]]
    found = _page_of_devices(view, wanted, numbers)
    return found if wanted.search is not None else replace(found, total=view.devices_by(wanted))


def _page_of_devices(view: View, wanted: Asked, numbers: list[int]) -> ordered.Page[int]:
    """The page of `numbers`, the devices the request keeps in their order; its total is their number."""
    sort, descending = wanted.sort, wanted.descending
    if sort == "name":
        return _by_name(view, numbers, wanted.page, descending=descending)
    value, forms = (None, ()) if sort is None else SORTS[sort]
    sign = 1 if descending else -1  # devices of one value: the newest first in both directions

    def place(number: int) -> ordered.Key:
        device = view.device(number)
        newest = sign * int(device["device_id"].replace("-", ""), 16)
        return (newest,) if value is None else (*value(device), newest)

    page = wanted.page
    return ordered.page_of_sorted(
        numbers, place, (*forms, int), before=page.before, limit=page.limit, descending=descending
    )


def _vms(view: View, wanted: Asked) -> ordered.Page[int]:
    """The numbers of the VMs of the page."""
    index = view.index
    if wanted.device is None:
        numbers = index["vm_order"]
    else:
        numbers = index.owned(index.numbers[wanted.device]) if wanted.device in index.numbers else []
    if view.dropped_vms:
        numbers = [number for number in numbers if number not in view.dropped_vms]
    for section, value in (("vm_groups", wanted.group), ("vm_states", wanted.state)):
        if value is not None:
            held = index[section]
            numbers = [number for number in numbers if held[number] == value]
    if wanted.search is not None:
        names = index["vm_names"]
        numbers = [number for number in numbers if wanted.search in names[number]]
    page = wanted.page
    forms: tuple[type[ordered.Scalar], ...] = VM_PLACE
    sign, mark = -1 if wanted.descending else 1, _vm_mark(wanted)
    if wanted.sort is not None:  # in both directions VMs of one share stay in their own order, those without one last
        ranks = index.vm_memory
        numbers = sorted(numbers, key=lambda number: (ranks[number] < 0, sign * ranks[number]))
        forms = (str, int, float, *VM_PLACE)
        if page.before is not None and ordered.parsed(page.before, forms)[0] != mark:
            raise _invalid("before")

    def place(number: int) -> ordered.Key:
        vm = json.loads(index.text(VMS, number))
        if wanted.sort is None:
            return _vm_place(vm)
        used = vm.get("memory_share")
        return (mark, int(used is None), 0.0 if used is None else sign * float(used), *_vm_place(vm))

    found = ordered.page_of_sorted(numbers, place, forms, before=page.before, limit=page.limit)
    return found if wanted.search is not None else replace(found, total=view.vms_by(wanted))


def _vm_mark(wanted: Asked) -> str:
    """What a cursor of an ordered page of the VMs begins with: a digest of its order, its filters and its search, for
    it belongs to them all (`agent_hub.events.views`). A cursor of the VMs' own order names none of them, as before."""
    named = {"device": wanted.device, "group": wanted.group, "state": wanted.state}
    filters = tuple((name, value) for name, value in named.items() if value is not None)
    direction = DIRECTIONS[wanted.descending]
    return views.View(sort=f"{wanted.sort} {direction}", text=wanted.search or "", filters=filters).mark


def cut(view: View, wanted: Asked, orgs: Set[str], own: Mapping[str, Any]) -> bytes:
    """The part of the answer the request asks for (module docstring), as JSON: with `ci_pulls` beside VMs, the listed
    ones' entries for the reader of `orgs` (`Index.pulls`), and the members `own` of the process. The rows it reads
    form no cycle, so the search for cycles pauses meanwhile (`agent_hub.collector`)."""
    with collector.PAUSE:
        return _cut(view, wanted, orgs, own)


def _cut(view: View, wanted: Asked, orgs: Set[str], own: Mapping[str, Any]) -> bytes:
    part, limit = wanted.page.part, wanted.page.limit
    stored = view.totals
    totals = {name: stored[name] for name in ("devices_total", "vms_total")}
    if part == SUMMARY:
        rest = {key: value for key, value in view.rest.items() if key != "images"}
        return _json({"part": SUMMARY, **rest, **totals, "low_total": stored["low_total"], **own})
    if part == VMS:
        page = _vms(view, wanted)
        lists, named = _vm_lists(view, page.rows, orgs)
        cap = {key: view.rest[key] for key in ("assignment_cap",) if key in view.rest}
        return _object({**lists, "orgs": _orgs(view, named)}, {"part": VMS, **cap, **page.extra(), **own})
    rest = {key: value for key, value in view.rest.items() if key != "images"}
    if part == DEVICE:
        return _one(view, wanted, orgs, {"part": DEVICE, **rest, **totals, **own})
    found = _devices(view, wanted)
    devices, named = _device_list(view, found.rows)
    if part == DEVICES:
        lists = {DEVICES: devices, "orgs": _orgs(view, named)}
        return _object(lists, {"part": DEVICES, **found.extra(), **own})
    if part == OVERVIEW:
        waiting = [number for number in view.index[WAITING] if number not in view.dropped]
        first, more = _device_list(view, waiting[:limit])
        lists = {DEVICES: devices, WAITING: first, VMS: b"[]", "orgs": _orgs(view, named | more)}
        counted = {"total": found.total, "waiting_total": stored["waiting_total"]}
        return _object(lists, {"part": OVERVIEW, **rest, **totals, **counted, **own})
    lists, more = _vm_lists(view, [vm for number in found.rows for vm in view.index.owned(number)[:limit]], orgs)
    return _object({DEVICES: devices, **lists, "orgs": _orgs(view, named | more)}, {**rest, **totals, **own})


def _device_list(view: View, rows: Iterable[int]) -> tuple[bytes, set[int]]:
    """The devices of `rows` as JSON, each with the number of its VMs, and the organizations they name."""
    texts: list[bytes] = []
    named: set[int] = set()
    numbers = view.index.orgs
    for number in rows:
        device = view.device(number)
        orgs = device["org_ids"][:ORGS_SHOWN]
        named.update(numbers[org] for org in (device["owner_org"], *orgs) if org in numbers)
        cut = {"org_ids_truncated": True} if len(orgs) < len(device["org_ids"]) else {}
        texts.append(_json({**device, "org_ids": orgs, **cut, "vms_total": view.index.vms_of(number)}))
    return _list(texts), named


def _one(view: View, wanted: Asked, orgs: Set[str], members: dict[str, Any]) -> bytes:
    """`part=device`: the device (none when the answer does not list it), the first VMs of each of its groups and what
    `groups` says of all of them (module docstring)."""
    index = view.index
    number = index.numbers.get(wanted.device or "")
    rows: list[int] = [] if number is None or number in view.dropped else [number]
    devices, named = _device_list(view, rows)
    group_of, state_of = index["vm_groups"], index["vm_states"]
    held: dict[str, list[int]] = {group: [] for group in fleet.GROUPS}
    for vm in chain.from_iterable(index.owned(row) for row in rows):
        if wanted.state is None or state_of[vm] == wanted.state:
            held[group_of[vm]].append(vm)
    first = [vm for found in held.values() for vm in found[: wanted.page.limit]]
    lists, more = _vm_lists(view, first, orgs)
    alarmed = {group for row in rows for group in index.attention(row)}
    groups = {
        group: {
            "total": index.vms_of(rows[0], group, wanted.state) if rows else 0,
            "attention": group in alarmed,
        }
        for group in fleet.GROUPS
    }
    return _object({DEVICES: devices, **lists, "orgs": _orgs(view, named | more)}, {**members, "groups": groups})


def _vm_lists(view: View, numbers: list[int], orgs: Set[str]) -> tuple[dict[str, bytes], set[int]]:
    """The VMs of `numbers` with the images they name, ascending, each named by its place in them, and with their
    entries of `ci_pulls` for the reader of `orgs`; and the organizations they name. Up to 10,000 VMs (the first
    `limit` of `limit` devices): their texts are passed on without being read."""
    index = view.index
    vms = _list([index.text(VMS, number) for number in numbers])
    image_of, org_of = index["vm_images"], index["vm_orgs"]
    used = sorted({image_of[number] for number in numbers} - {None})
    if used != list(range(len(used))):
        place = {b"%d" % image: b'"image":%d' % number for number, image in enumerate(used)}
        vms = _IMAGE.sub(lambda found: place[found[1]], vms)
    images = view.rest.get("images", [])
    lists = {
        VMS: vms,
        "images": _json([images[image] for image in used]),
        fleet.CI_PULLS: index.pulls(orgs, set(numbers)),
    }
    return lists, {org_of[number] for number in numbers} - {None}


def _orgs(view: View, numbers: set[int]) -> bytes:
    """The organizations of `numbers`, by ID (each row begins with it)."""
    return _list(sorted(view.index.text("orgs", number) for number in numbers))


ORGS_SQL, ORGS_NEWEST_SQL = (
    "SELECT g.id::text, g.private, g.created_by::text FROM hub.org_member o JOIN hub.org g ON g.id = o.org_id"
    " WHERE o.principal_id = %(device)s AND o.kind = 'device' AND o.removed_seq IS NULL"
    f" AND (%(after)s::uuid IS NULL OR o.org_id {further} %(after)s) ORDER BY o.org_id{way} LIMIT %(limit)s"
    for further, way in ((">", ""), ("<", " DESC"))
)
"""The organizations of one device by ID after a cursor, ascending and descending, by the index of its memberships
(`org_member_principal`)."""
_NEWEST_FORMS = (str, str, str)
"""A cursor of the order `newest`: its name, the device and the ID of the last row; one of the order by ID holds this ID
alone, as before."""


def orgs_page(pool: Any, view: View, wanted: Asked, own: Mapping[str, Any]) -> dict[str, Any]:
    """`part=orgs`: one page of the organizations the device is an active member of, by ID or, with `sort=newest`, the
    other way round; none for a device the answer does not list. `total` is the number the build stored with the device
    (`orgs_total`), absent while the stored answer is one of a release before it. The caller read `view`, so its right
    is checked. The cursor is checked before the device is looked up: a wrong one is refused of any device."""
    named = (views.NEWEST, str(wanted.device)) if wanted.sort == views.NEWEST else ()
    after = None
    if wanted.page.before is not None:
        *order, last = ordered.parsed(wanted.page.before, _NEWEST_FORMS if named else (str,))
        try:
            after = UUID(str(last))
        except ValueError:
            raise _invalid("before") from None
        if order != list(named):
            raise _invalid("before")
    number = view.index.numbers.get(wanted.device or "")
    if number is None or number in view.dropped:
        return {"part": ORGS, "orgs": [], "next_before": None, "total": 0, **own}
    asked = {"device": wanted.device, "after": after, "limit": wanted.page.limit + 1}
    statement = ORGS_NEWEST_SQL if named else ORGS_SQL
    with pool.connection() as connection:
        rows, more = paging.cut(connection.execute(statement, asked).fetchall(), wanted.page.limit)
    orgs = [
        {"org_id": org, "private": bool(private), "owner_id": owner if private else None}
        for org, private, owner in rows
    ]
    counted = view.device(number).get("orgs_total")
    total = {} if counted is None else {"total": counted}
    return {
        "part": ORGS,
        "orgs": orgs,
        "next_before": ordered.cursor((*named, orgs[-1]["org_id"])) if more else None,
        **total,
        **own,
    }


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
