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

One `runtime` item per session and interval (at most `MAX_ITEM_MS`; a longer gap is sent in pieces) and the new
`measured_through` are written in one transaction: a crash measures nothing twice and loses nothing. A VM seen for
the first time starts at now (a release never charges the past); a VM that is not running any more loses its row, so
the gap of a stopped VM or of a daemon that was down while the VM was stopped is free (its end is unknown). The
attribution is exact to the tick: a session that starts or stops between two ticks is counted from or until the
tick (at most `TICK_S`). While the hub does not bill, the meter rows are dropped (billing switched on again starts
then, never earlier); a clock that goes back never moves `measured_through` back (no interval twice).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection

from agent_runner import registry, vm_size
from agent_runner.billing import state
from agent_runner.credentials import acting
from agent_runner.model.gateways import running_service
from agent_runner.prompts import hub_queue
from agent_runner.sessions.records import time_text
from agent_runner.vm.capacity import LEGACY_VM_DISK_GIB

TICK_S = 5.0
MAX_ITEM_MS = 3_600_000
HOLDING = frozenset({"agent_starting", "prompt_delivering", "working", "idle", "resuming", "stopping"})
SESSION_KIND = "session"
"""The `vm_kind` of a workgroup VM; its items name no size (the sizes in cores, `agent_runner.vm_size`)."""
SESSION_BEARER = "session"
WORKGROUP_BEARER = "workgroup"
DEVICE_BEARER = "device"
MAC_BEARER = "mac"
NO_CLASS_KINDS = frozenset({"mac"})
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
        if fields.bookings and vm.vm_kind == "mac":
            item["names_booking"] = True  # metered towards `billing.api >= 4`: the hub matches it by the name alone
            if vm.booking_id is not None:
                item["booking_id"] = vm.booking_id
        found.append(item)
    return found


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
) -> int:
    """One pass in the caller's transaction (module docstring); the number of `runtime` items written (with
    `triggered_by` when `triggered`, with the VM's capacity when `capacity`, with the bearer and the device's class
    `vm_class` - and for a VM no session bears, the device `device_id` bearing those no workgroup holds - when it is
    given, and with the booking of a booked Mac when `bookings`)."""
    fields = _Fields(triggered, capacity, vm_class, device_id, bookings)
    vms: list[MeteredVm] = []
    for source in sources():
        vms.extend(await source(context, conn))
    cursor = await conn.execute("SELECT vm_id, measured_through FROM runner.billing_meter FOR UPDATE")
    through = {str(vm): moment for vm, moment in await cursor.fetchall()}
    running = {vm.vm_id for vm in vms}
    gone = sorted(set(through) - running)
    if gone:
        await conn.execute("DELETE FROM runner.billing_meter WHERE vm_id = ANY(%s)", (gone,))
    written = 0
    for vm in vms:
        start = through.get(vm.vm_id)
        await conn.execute(
            "INSERT INTO runner.billing_meter (vm_id, measured_through) VALUES (%s, %s)"
            " ON CONFLICT (vm_id) DO UPDATE SET measured_through ="
            " GREATEST(runner.billing_meter.measured_through, EXCLUDED.measured_through)",
            (vm.vm_id, now),
        )
        if start is None or start >= now:
            continue
        for begin, end in pieces(start, now):
            for item in _items(vm, begin, end, fields):
                await outbox.enqueue(conn, "runtime", item)
                written += 1
    return written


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
        return 0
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
