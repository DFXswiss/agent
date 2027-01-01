"""VM runtime to the second (KOR-31, ADR-062 section 3, 12-billing.md section 4; concept idea 46).

Daemon task `billing_meter` (`billing/tasks.py`): every `TICK_S` (5 s) on a **platform device** while the hub bills
(`billing.api` and a price list in force) - and, towards a hub that records the reserved capacity for the USD
equivalent (`billing.api >= 2`, ADR-477 section 7), on **every device** at all times (the hub charges only a platform
device's items under a price list) - each running VM is measured from `runner.billing_meter.measured_through` to now
and the interval is attributed:

- the **session VM** of a workgroup (`runner.vm`, state `running`) is shared by the sessions that hold it: the
  interval is split evenly, with the largest remainder, between the sessions on it in a holding state (`HOLDING`:
  from `agent_starting` through `idle`, `resuming`, `stopping`; never `suspended`) - so the shares add up to the
  interval and a shared VM is never charged twice. A VM no session holds (idle before the idle stop) is borne by its
  workgroup, a VM of the warm pool (`runner.vm` state `pool`, running, held by no workgroup) by the device - towards a
  hub of `state.bearers`, else neither is recorded.
- other VMs come from the extension point `<area>/billing_vms.py:VMS`, a callable `VMS(context, conn)` returning
  `MeteredVm`s (the temporary work VMs of KOR-29: `vm_kind` `work`, their size and the requesting session, which
  bears the whole interval, with the person whose turn requested it, `workvm.triggered_by`).

Towards a hub of `billing.api >= 2` every item of a VM with a known capacity carries it (`cpus`, `memory_mib`,
`disk_gib`; `MeteredVm.capacity`): the workgroup VM's row (its cores, and the RAM and disk of those cores on the
device's class, ADR-1085 D3; a row from before the packages with its former 20 GiB disk), a work VM's row; a Mac has
none.
A VM sized in cores (`agent_runner.vm_size`: every workgroup VM and every new work VM) names no size in its items and
always carries its capacity, whose `cpus` are its packages; only a Mac (`mac`) and a work VM of a stored former size
name (`standard`, `large`, `xlarge`) name a `size`.

Towards a hub whose device state has the section `prompt_queue` (ADR-083 section 2) every item carries
`triggered_by`: the person whose instruction the runtime follows from - for a session VM the session's acting user at
the tick (`credentials.acting.stamp`: the turn's acting user of a main session, the acting user of the
`subagent.request` of a child), for another VM the person its source names (`MeteredVm.triggered_by`); null when
unknown.

Towards a hub that takes items of every bearer (`state.bearers`, `billing.api >= 3`, `contracts/outbox/objects.json`
`body_runtime`; owner rule of 2026-12-14: whenever capacity is consumed it is recorded with its USD equivalent, on
every device and for every class, also an own device never charged) every item names its bearer and exactly that
bearer's ID (`bearer_kind`): `session` (`session_id`, with `triggered_by`), `workgroup` (`wg_id`: a workgroup VM no
session holds, idle before its idle stop), `device` (`device_id`, this device: a VM no workgroup holds - the warm pools,
a login VM) or `mac` (`mac_id`, its `vm_id`: a dedicated Mac no session holds); and the device's class (`vm_class`,
`vm.device_class`; not for a Mac, whose box is no VM of the device). The hub prices by its own record of the class.

Towards a hub that takes the booking of a Mac (`state.bookings`, `billing.api >= 4`, ADR-1106) every item of a Mac says
so (`names_booking`) and, for a Mac held for a workgroup's booking, names it (`booking_id`, `MeteredVm.booking_id`), so
the hub starts and covers only that booking with it; an item of another Mac names none. The mark is written when the
item is metered, so an item metered before the runner read `billing.api` 4 carries neither and keeps the hub's match by
workgroup and device, also when it is pushed later.

Measured every `TICK_S`, written much less often: an item per holder and tick was 81 % of what the devices sent on
2026-12-31, and as the outbox is one queue in strict order, every other report of the device waited behind it. The
intervals of a tick are therefore kept in `runner.billing_item` and combined (`_combine`):

- An interval joins the item before it when it begins where that one ends and everything but the interval is the same:
  the VM, the bearer, the person, the capacity, the class, the booking and the number of sessions that share the VM
  (`runner.billing_item.sharers`). The shares are those of each tick, added up, so each session has to the millisecond
  what one item per tick gave it.
- The item keeps every tick it combines (`ticks`: its length and the share, in milliseconds; none on an item of one
  tick). The hub charges tick by tick (`agent_hub.billing.ticks`): it splits a tick, never the item, where a price
  begins or a Mac's minimum ends, and rounds each tick's amount, so an item costs exactly what an item per tick cost.
- Only a hub of `billing.api >= 5` takes `ticks` (`state.ticks`). Towards an older one nothing is combined: every tick
  is written at once as items of its own, without the limit of `MAX_ITEMS`, and what was combined before is written tick
  by tick (`_sent`). A combined item that was already in the outbox when the hub went back to an older one is never
  taken or refused there alone: that hub refuses the whole push without a receipt, and the item is divided into its
  ticks (`agent_runner.sync.push`, "needs").
- An item is written when it covers `ITEM_S`, and at the tick that does not continue it: another person, capacity,
  booking or number of sharers, a session that holds the VM no longer, a VM that stopped, metering switched off.
- An item of several ticks lies within one UTC hour. The tick that reaches the next hour is an item of its own, as
  before, so the hub's sums per hour and day (`agent_hub.costs.record.hour_parts`, `hub.charge_daily`) stay the same.
- The first interval of a dedicated Mac is written at its tick: it starts a member's booking
  (`agent_hub.macbooking.outbox`), which a member can cancel until then. For a Mac metered before
  `runner.billing_meter.began` existed, that is the first interval measured since.
- One tick writes at most `MAX_ITEMS`, the oldest first, so the items of many sessions that are due together never stand
  in front of another report as one block. What waits keeps growing, or keeps its end when nothing continues it. The
  first intervals of Macs count but never wait: a device has few Macs, and a booking starts with them.

The order of the outbox is untouched: an item gets its number when it is written, like every other one, and nothing
that has a number is moved, combined or passed. The hub may hold an item it has not acknowledged yet, and another body
under its number is an `origin_seq_conflict`, which ends the push. Only a combined item that an older hub says it
does not have is divided: its first tick keeps the number, the others follow once the hub acknowledged it. A `runtime`
item may arrive after later reports of its session: the hub asks only that the session exists, and takes the time of
the runtime from the item.

The rows of `runner.billing_item`, the items written and the new `measured_through` are one transaction: a crash
measures nothing twice and loses nothing. A gap longer than `MAX_ITEM_MS` is measured in pieces. A VM seen for
the first time starts at now (a release never charges the past); a VM that is not running any more loses its row, so
the gap of a stopped VM or of a daemon that was down while the VM was stopped is free (its end is unknown). The
attribution is exact to the tick: a session that starts or stops between two ticks is counted from or until the
tick (at most `TICK_S`). While the hub does not bill, the meter rows are dropped (billing switched on again starts
then, never earlier) and what was measured before is still written; a clock that goes back never moves
`measured_through` back (no interval twice).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner import registry, vm_size
from agent_runner.billing import state
from agent_runner.credentials import acting
from agent_runner.model.gateways import running_service
from agent_runner.prompts import hub_queue
from agent_runner.sessions.records import time_text
from agent_runner.sync import resync
from agent_runner.vm.capacity import LEGACY_VM_DISK_GIB

TICK_S = 5.0
MILLISECOND = timedelta(milliseconds=1)
MAX_ITEM_MS = 3_600_000
ITEM_S = 120.0
"""The time one item covers while nothing changes: 24 ticks. With 60 s the items at the ends of short sessions and at
every full hour would leave less than the tenfold reduction. The hub learns of the runtime this much later, so a
session of an organization whose credit is used up may run this much longer: 0.03 USD for the largest VM at the 0.072
USD per package and hour of the price list of 2026-12-22."""
MAX_ITEMS = 10
"""The most items one tick writes, but for the first intervals of Macs (module docstring): 240 bearers per `ITEM_S`;
with more, the items grow longer."""
MAX_TICKS = 1000
"""The most ticks of one item (`contracts/outbox/objects.json` `body_runtime`); an hour has 720."""
SPAN = frozenset({"from", "to", "runtime_ms", "ticks"})
"""The fields of an item that say how much it measured; all others say of what (`_bearing`)."""
HOLDING = frozenset({"agent_starting", "prompt_delivering", "working", "idle", "resuming", "stopping"})
SESSION_KIND = "session"
"""The `vm_kind` of a workgroup VM; its items name no size (the sizes in cores, `agent_runner.vm_size`)."""
SESSION_BEARER = "session"
WORKGROUP_BEARER = "workgroup"
DEVICE_BEARER = "device"
MAC_BEARER = "mac"
MAC_KIND = "mac"
"""The `vm_kind` of a dedicated Mac."""
NO_CLASS_KINDS = frozenset({MAC_KIND})
"""Kinds that are no Lima VM of the device: their items name no device class."""


@dataclass(frozen=True)
class MeteredVm:
    """A running VM and who bears its runtime; `triggered_by` names, per session of `sessions`, the person whose
    instruction it follows from (empty: unknown for all)."""

    vm_id: str
    vm_kind: str
    size: str | None
    """A price-list name of the VM's size that is no number of cores (`mac`) or a stored former size name of a work VM
    (`standard`, `large`, `xlarge`); None for every VM sized in cores (`agent_runner.vm_size`): its item names no size
    and always carries its capacity, whose `cpus` are its packages."""
    sessions: tuple[str, ...]
    triggered_by: tuple[str | None, ...] = ()
    capacity: tuple[int, int, int | None] | None = None
    """The VM's cpus, memory in MiB and disk in GiB (a Mac: the hardware of its box; None: unknown; the disk alone may
    be unknown)."""
    bearer_kind: str = SESSION_BEARER
    """Who bears the runtime when no session does (`sessions` empty, only towards a hub of `state.bearers`):
    `workgroup` - a workgroup VM no session holds (`wg_id`), `device` - a VM no workgroup holds (a warm pool VM, a
    login VM), `mac` - a dedicated Mac no session holds."""
    wg_id: str | None = None
    booking_id: str | None = None
    """The workgroup's booking a dedicated Mac is held for (ADR-1106, `runner.mac.booking_id`); its items name it
    towards a hub of `state.bookings` (`billing.api >= 4`), None for every other VM."""


@dataclass(frozen=True)
class _Holder:
    id: str
    depth: int


VmSource = Callable[[Any, AsyncConnection[Any]], Awaitable[Sequence[MeteredVm]]]


def split(total_ms: int, parts: int) -> list[int]:
    """`total_ms` in `parts` shares that add up to it (largest remainder: the first shares get one more)."""
    base, rest = divmod(total_ms, parts)
    return [base + (1 if index < rest else 0) for index in range(parts)]


def pieces(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """`[start, end]` in intervals of at most `MAX_ITEM_MS`."""
    found: list[tuple[datetime, datetime]] = []
    step = timedelta(milliseconds=MAX_ITEM_MS)
    current = start
    while current < end:
        upto = min(current + step, end)
        found.append((current, upto))
        current = upto
    return found


async def session_vms(context: Any, conn: AsyncConnection[Any]) -> list[MeteredVm]:
    """The running workgroup VMs with the sessions that hold them, their acting users at this moment and the VM's
    capacity, and the running VMs of the warm pool (held by no workgroup: the device bears them)."""
    cursor = await conn.execute(
        "SELECT v.id, s.id::text, s.depth, v.cpus, v.memory_mib, coalesce(v.disk_gib, %s), v.wg_id::text, v.state"
        " FROM runner.vm v"
        " LEFT JOIN runner.session s ON s.vm_id = v.id AND s.state = ANY(%s)"
        " WHERE v.state IN ('running', 'pool') ORDER BY v.id, s.id",
        (LEGACY_VM_DISK_GIB, sorted(HOLDING)),
    )
    held: dict[str, list[_Holder]] = {}
    sizes: dict[str, tuple[int, int, int | None]] = {}
    owners: dict[str, str | None] = {}
    pooled: set[str] = set()
    for vm, session_id, depth, cpus, memory, disk, wg_id, vm_state in await cursor.fetchall():
        holders = held.setdefault(str(vm), [])
        # the VM's own RAM and disk (its cores on the device's class, ADR-1085 D3; a row from before: 20 GiB)
        sizes[str(vm)] = (int(cpus), int(memory), int(disk))
        owners[str(vm)] = wg_id
        if vm_state == "pool":
            pooled.add(str(vm))
        elif session_id is not None:
            holders.append(_Holder(str(session_id), int(depth)))
    found = []
    for vm, holders in held.items():
        if vm in pooled:  # a warm VM no workgroup holds: the device bears it
            found.append(MeteredVm(vm, SESSION_KIND, None, (), capacity=sizes[vm], bearer_kind=DEVICE_BEARER))
            continue
        stamps = tuple([await acting.stamp(conn, holder) for holder in holders])
        sessions = tuple(holder.id for holder in holders)
        # a VM no session holds is borne by its workgroup (towards a hub of `state.bearers`)
        found.append(MeteredVm(vm, SESSION_KIND, None, sessions, stamps, sizes[vm], WORKGROUP_BEARER, owners[vm]))
    return found


def sources() -> list[VmSource]:
    found: list[VmSource] = [session_vms]
    found.extend(value for _area, value in registry.discover("billing_vms", "VMS") if callable(value))
    return found


def _capacity(vm: MeteredVm) -> dict[str, int]:
    if vm.capacity is None:
        return {}
    cpus, memory, disk = vm.capacity
    return {"cpus": cpus, "memory_mib": memory} | ({} if disk is None else {"disk_gib": disk})


@dataclass(frozen=True)
class _Fields:
    """What the items of one pass carry beyond the interval (`measure`)."""

    triggered: bool
    capacity: bool
    vm_class: str | None
    """The device's class, towards a hub of `state.bearers` (None: no bearer fields and no item without a session)."""
    device_id: str | None = None
    """This device, the ID of the bearer `device`."""
    bookings: bool = False
    """The hub takes `booking_id` on a Mac's item (`state.bookings`)."""


def _bearer(vm: MeteredVm, fields: _Fields) -> dict[str, Any] | None:
    """The bearer of a VM no session holds and exactly its ID (`body_runtime`), None when it has none here."""
    if vm.bearer_kind == WORKGROUP_BEARER and vm.wg_id:
        return {"bearer_kind": WORKGROUP_BEARER, "wg_id": vm.wg_id}
    if vm.bearer_kind == DEVICE_BEARER and fields.device_id:
        return {"bearer_kind": DEVICE_BEARER, "device_id": fields.device_id}
    if vm.bearer_kind == MAC_BEARER:
        return {"bearer_kind": MAC_BEARER, "mac_id": vm.vm_id}
    return None


def _items(vm: MeteredVm, begin: datetime, end: datetime, fields: _Fields) -> list[dict[str, Any]]:
    """The `runtime` items of `vm` for `[begin, end]`: one per session that holds it (split evenly), or - towards a hub
    of `state.bearers` - one of its bearer when no session does (a workgroup VM no session holds, a warm pool VM, a
    login VM)."""
    total = int((end - begin) / timedelta(milliseconds=1))
    bearers: list[tuple[dict[str, Any], int]] = []
    if vm.sessions:
        stamps = vm.triggered_by or (None,) * len(vm.sessions)
        for session_id, share, stamp in zip(vm.sessions, split(total, len(vm.sessions)), stamps, strict=True):
            bearer: dict[str, Any] = {"session_id": session_id}
            if fields.vm_class is not None:
                bearer["bearer_kind"] = SESSION_BEARER
            if fields.triggered:
                bearer["triggered_by"] = stamp  # only a session names the person it follows from
            bearers.append((bearer, share))
    elif fields.vm_class is not None and (other := _bearer(vm, fields)) is not None:
        bearers.append((other, total))
    found = []
    for bearer, share in bearers:
        if share <= 0:
            continue
        item: dict[str, Any] = bearer | {
            "vm_id": vm.vm_id,
            "vm_kind": vm.vm_kind,
            "from": time_text(begin.timestamp()),
            "to": time_text(end.timestamp()),
            "runtime_ms": share,
        }
        if vm.size is not None:
            item["size"] = vm.size
        if fields.capacity or vm.size is None:  # a VM sized in cores is known by its capacity alone
            item |= _capacity(vm)
        if fields.vm_class is not None and vm.vm_kind not in NO_CLASS_KINDS:
            item["vm_class"] = fields.vm_class
        if fields.bookings and vm.vm_kind == MAC_KIND:
            item["names_booking"] = True  # metered towards `billing.api >= 4`: the hub matches it by the name alone
            if vm.booking_id is not None:
                item["booking_id"] = vm.booking_id
        found.append(item)
    return found


@dataclass(frozen=True)
class _Measured:
    """An item of one tick."""

    body: dict[str, Any]
    sharers: int
    """The sessions its VM's time was split between (0: none held it)."""
    at_once: bool


@dataclass
class _Row:
    """An item not written yet: a row of `runner.billing_item`, or a new one (`id` None)."""

    id: int | None
    body: dict[str, Any]
    sharers: int
    at_once: bool = False
    changed: bool = False
    written: bool = False


def _bearing(item: Mapping[str, Any], sharers: int) -> tuple[int, str]:
    """What an item measures, without how much: intervals combine only within one."""
    return sharers, json.dumps({name: value for name, value in item.items() if name not in SPAN}, sort_keys=True)


def _continues(item: Mapping[str, Any], later: Mapping[str, Any]) -> bool:
    """`later` begins where `item` ends, and both together lie within one UTC hour (`YYYY-MM-DDTHH`; an interval that
    ends on the hour already counts to the next one, as the hub books a charge by its end). An item kept since before
    `ticks` is continued by none: what it measured is no longer known tick by tick."""
    whole = "ticks" in item and len(item["ticks"]) < MAX_TICKS
    return bool(whole and item["to"] == later["from"] and item["from"][:13] == later["to"][:13])


def _length_ms(item: Mapping[str, Any]) -> int:
    """The milliseconds between the item's `from` and `to`, as the hub reads them."""
    return (datetime.fromisoformat(item["to"]) - datetime.fromisoformat(item["from"])) // MILLISECOND


def _sent(body: Mapping[str, Any], combined: bool) -> list[dict[str, Any]]:
    """The items a kept one is written as: itself, without `ticks` when it has only one or none, or, towards a hub that
    does not take them (not `combined`), one per tick."""
    ticks = body.get("ticks", ())
    if combined and len(ticks) > 1:
        return [dict(body)]
    return resync.per_tick(body)


async def _combine(
    conn: AsyncConnection[Any],
    outbox: Any,
    measured: Sequence[_Measured],
    reached: Mapping[str, str],
    *,
    combined: bool = True,
) -> int:
    """Add the intervals of this tick to the items not written yet, and write the due ones (module docstring); the
    number of items written. `reached` is the time through which each running VM is measured: an item that ends before
    it is continued no more. Not `combined`: the hub takes no combined item, so everything is written."""
    cursor = await conn.execute("SELECT id, body, sharers FROM runner.billing_item ORDER BY id")
    rows = [_Row(int(number), dict(body), int(sharers)) for number, body, sharers in await cursor.fetchall()]
    # an item kept since before `sharers` (-1) has the bearing of no interval: it is written as it is, continued by none
    newest = {_bearing(row.body, row.sharers): row for row in rows}
    for one in measured:
        bearing, tick = _bearing(one.body, one.sharers), [_length_ms(one.body), one.body["runtime_ms"]]
        row = newest.get(bearing)
        if row is not None and _continues(row.body, one.body):
            row.body["to"] = one.body["to"]
            row.body["runtime_ms"] += one.body["runtime_ms"]
            row.body["ticks"].append(tick)
            row.changed = True
        else:
            row = newest[bearing] = _Row(None, one.body | {"ticks": [tick]}, one.sharers, one.at_once)
            rows.append(row)
    now_due = [row for row in rows if row.at_once or not combined]
    others = [
        row
        for row in rows
        if not row.at_once
        and (row.body["to"] != reached.get(row.body["vm_id"]) or _length_ms(row.body) >= ITEM_S * 1000)
    ]
    due = [*now_due, *others[: max(MAX_ITEMS - len(now_due), 0)]] if combined else now_due
    written = 0
    for row in due:
        for body in _sent(row.body, combined):
            await outbox.enqueue(conn, "runtime", body)
            written += 1
        row.written = True
    gone = [row.id for row in due if row.id is not None]
    if gone:
        await conn.execute("DELETE FROM runner.billing_item WHERE id = ANY(%s)", (gone,))
    grown = [row for row in rows if row.id is not None and row.changed and not row.written]
    if grown:
        await conn.execute(
            "UPDATE runner.billing_item i SET body = r.body FROM unnest(%s::bigint[], %s::jsonb[]) AS r (id, body)"
            " WHERE i.id = r.id",
            ([row.id for row in grown], [Jsonb(row.body) for row in grown]),
        )
    new = [row for row in rows if row.id is None and not row.written]
    if new:
        await conn.execute(
            "INSERT INTO runner.billing_item (body, sharers) SELECT r.body, r.sharers"
            " FROM unnest(%s::jsonb[], %s::integer[]) WITH ORDINALITY AS r (body, sharers, n) ORDER BY r.n",
            ([Jsonb(row.body) for row in new], [row.sharers for row in new]),
        )
    return written


async def measure(
    context: Any,
    conn: AsyncConnection[Any],
    outbox: Any,
    now: datetime,
    *,
    triggered: bool = False,
    capacity: bool = False,
    vm_class: str | None = None,
    device_id: str | None = None,
    bookings: bool = False,
    combined: bool = True,
) -> int:
    """One pass in the caller's transaction (module docstring); the number of `runtime` items written (with
    `triggered_by` when `triggered`, with the VM's capacity when `capacity`, with the bearer and the device's class
    `vm_class` - and for a VM no session bears, the device `device_id` bearing those no workgroup holds - when it is
    given, and with the booking of a booked Mac when `bookings`), combined over the ticks when `combined`."""
    fields = _Fields(triggered, capacity, vm_class, device_id, bookings)
    vms: list[MeteredVm] = []
    for source in sources():
        vms.extend(await source(context, conn))
    cursor = await conn.execute("SELECT vm_id, measured_through, began FROM runner.billing_meter FOR UPDATE")
    known = await cursor.fetchall()
    through = {str(vm): moment for vm, moment, _began in known}
    began = {str(vm): moment for vm, _through, moment in known}
    running = {vm.vm_id for vm in vms}
    gone = sorted(set(through) - running)
    if gone:
        await conn.execute("DELETE FROM runner.billing_meter WHERE vm_id = ANY(%s)", (gone,))
    measured: list[_Measured] = []
    reached: dict[str, str] = {}
    for vm in vms:
        start = through.get(vm.vm_id)
        # a VM metered before the column `began` counts from here on (module docstring)
        origin = began.get(vm.vm_id) or start or now
        await conn.execute(
            "INSERT INTO runner.billing_meter AS m (vm_id, measured_through, began) VALUES (%s, %s, %s)"
            " ON CONFLICT (vm_id) DO UPDATE SET measured_through = GREATEST(m.measured_through,"
            " EXCLUDED.measured_through), began = COALESCE(m.began, EXCLUDED.began)",
            (vm.vm_id, now, origin),
        )
        reached[vm.vm_id] = time_text((now if start is None else max(start, now)).timestamp())
        if start is None or start >= now:
            continue
        for begin, end in pieces(start, now):
            first = vm.vm_kind == MAC_KIND and begin == origin
            measured.extend(_Measured(body, len(vm.sessions), first) for body in _items(vm, begin, end, fields))
    return await _combine(conn, outbox, measured, reached, combined=combined)


def whole_ms(wall: float) -> datetime:
    """The wall time in whole milliseconds (the precision of the contracts' times)."""
    ms = int(wall * 1000)
    return datetime.fromtimestamp(ms // 1000, UTC) + timedelta(milliseconds=ms % 1000)


def metering(env: Any) -> bool:
    """This device meters now: a platform device and a hub that bills, or any device towards a hub that records the
    reserved capacity (module docstring)."""
    return bool((env.device_kind == "platform" and state.active(env.desired)) or state.reservations(env.desired))


async def tick(context: Any, service: Any) -> int:
    env = service.env
    if not metering(env):
        # nothing is measured while the hub neither bills nor records: forget where measuring stood, so that metering
        # switched on (again) starts at that moment and never counts the time in between
        async with env.transaction() as conn:
            await conn.execute("DELETE FROM runner.billing_meter")
            # what was measured before is still written
            return await _combine(conn, env.outbox, [], {}, combined=state.ticks(env.desired))
    now = whole_ms(env.wall())
    async with env.transaction() as conn:
        return await measure(
            context,
            conn,
            env.outbox,
            now,
            triggered=hub_queue.api(env.desired),
            capacity=state.reservations(env.desired),
            vm_class=_device_class(context) if state.bearers(env.desired) else None,
            device_id=getattr(env, "device_id", None),
            bookings=state.bookings(env.desired),
            combined=state.ticks(env.desired),
        )


def _device_class(context: Any) -> str:
    """The class of the device (`Config.vm_class`, `vm.device_class`); `M6` for a context without a config."""
    return str(getattr(getattr(context, "config", None), "vm_class", vm_size.DEFAULT_CLASS))


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.billing {text}\n")
    context.log.flush()


async def run(context: Any, service_of: Callable[[Any], Any] | None = None) -> None:
    find = service_of or running_service
    while not context.stopping.is_set():
        service = find(context)
        if service is not None:
            try:
                await tick(context, service)
            except Exception as exc:
                _line(context, f"meter_failed error={type(exc).__name__}")
        await context.host.sleep(TICK_S)
