"""U-HUB-scheduler (statements of the session placement, rule E-87, ADR-1191, V7 of the hub call inventory): a session
placement (`agent_hub.scheduler.load.decide`) reads the workgroup's candidates with their VMs in one statement
(`load.candidates_sql` with `load.VMS`) and, after the placement lock, the candidates' work units and disk reservations
in one statement (`load.UNITS_RESERVED_SQL`), where it made two statements each before - with the same decision.

The decision is compared with the code of before (`_former_candidates`, `_former_refreshed`: the reads of before, kept
here verbatim) on many states of a workgroup of several devices: random capacities, loads, free figures and disk
figures, the workgroup's VMs in every state with occupying sessions, pending sessions and sessions of other states, with
the switch `placement_free_figure` off and on and in several rounds of the turn among equal devices.
"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.billing import credit
from agent_hub.scheduler import diskroom, health, load, occupancy
from agent_hub.scheduler.core import Candidate, Decision, Placement, Vm
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, _PRESENCE, V7, _copied
from tests.platform.hub.tasks.support import Desk

ONLINE = 30
"""The online window of the decisions here, in seconds."""
DEVICES = 6
"""Devices added to the scene's two, all assigned to its workgroup."""
STATES = 40
"""Random states of the workgroup compared."""
TURNS = (0, 1, 5)
"""Rounds of the turn among equal devices (`occupancy.next_turn`) each state is decided in."""
VM_STATES = ("pool", "assigning", "running", "stopping", "stopped", "deleted")
SESSION_STATES = (*occupancy.OCCUPYING, "stopped", "suspended", "failed")
STATEMENTS = {False: 12, True: 12}
"""The statements of one decision of `test_a_placement_reads_candidates_and_counts_in_one_statement_each`, by the switch
`placement_free_figure`: two fewer than before (14 each: `_vms`, and the units and reservations read apart)."""
POOL_RESET = "RESET ALL;"
"""The pool's reset of a connection it hands out (`agent_hub.db.pool`), which a decision makes only when it borrows a
connection the pool has to reset: not one of the decision's statements, so not counted."""
_FORMER_VMS = (
    "SELECT v.device_id, v.id, v.state, (SELECT count(*) FROM hub.session s WHERE s.vm_id = v.id"
    " AND s.state = ANY(%s)), coalesce(v.disk_gib, 0) FROM hub.vm v WHERE v.wg_id = %s AND v.state <> 'deleted'"
    " ORDER BY v.id"
)
"""The workgroup's VMs as the placement read them in a statement of their own before."""
_SESSION = """
INSERT INTO hub.session (<columns>)
SELECT <values> FROM hub.session x WHERE x.id = %(session)s
"""
_SESSION_VALUES = {
    "id": V7,
    "device_id": "%(device)s::uuid",
    "vm_id": "%(vm)s",
    "state": "%(state)s::text",
    "state_reason": "NULL",
    "ended_at": "NULL",
}


def _former_sql(*, by_free: bool, run: bool) -> str:
    """The candidates' statement of before: without the column of the VMs (`load.VMS`) and its join."""
    found = load.candidates_sql(by_free=by_free, run=run)
    former = found.replace(f", {load.VMS}", "", 1).replace(load.VMS_JOIN, "", 1)
    assert load.VMS not in former
    assert "hub.vm" not in former
    return former


def _former_vms(connection: Any, wg_id: Any) -> dict[str, list[Vm]]:
    """`load._vms` of before: the live VMs of the workgroup per device with their occupying sessions."""
    found: dict[str, list[Vm]] = {}
    for device, vm_id, state, sessions, disk_gib in connection.execute(_FORMER_VMS, (list(load.OCCUPYING), wg_id)):
        found.setdefault(str(device), []).append(
            Vm(str(vm_id), load._state(str(state)), int(sessions), int(disk_gib) * 1024)
        )
    return found


def _former_candidates(
    connection: Any,
    wg_id: Any,
    now: datetime,
    online_seconds: int,
    *,
    run: bool = False,
    reserved_now: bool = True,
    reads: diskroom.Reads | None = None,
) -> list[Candidate]:
    """`load.candidates` of before, verbatim but for the names of its helpers."""
    free = load.free_placement()
    by_free = free and not run
    vms = _former_vms(connection, wg_id)
    found = connection.execute(
        _former_sql(by_free=by_free, run=run),
        {"after": load.online_after(now, online_seconds), "secs": online_seconds, "wg": wg_id},
    ).fetchall()
    unpaid = bool(found) and credit.exhausted(connection, found[0][9], now)
    failed = health.failures(connection, now, [str(row[0]) for row in found])
    reserved = (
        load._reservations(connection, [str(row[0]) for row in found], now, sessions=free, reads=reads)
        if reserved_now
        else {}
    )
    placed = [
        Candidate(
            device_id=str(row[0]),
            online=bool(row[2]),
            capacity=load._capacity(row[1], stale=bool(row[3])),
            vms=tuple(vms.get(str(row[0]), ())),
            pending=int(row[5]),
            refused=bool(row[4]),
            keys=not row[6] or bool(row[7]),
            org_only=bool(row[6]),
            unpaid=unpaid and row[8] == "platform",
            load=load.stored_load(row[10], row[11]),
            start_failures=failed.get(str(row[0]), 0),
            below_minimum=not row[12],
            cores=occupancy.cores(row[1]),
            session_cpus=int(row[13] or 0),
            session_disk_mib=load._session_disk_mib(row[13], row[14]),
            reserved=load._reserved(reserved.get(str(row[0]), diskroom.NONE), wg_id, run=run),
            wg_id=str(wg_id),
            read_at=now,
        )
        for row in found
    ]
    if not by_free:
        return placed
    return [load._with_free(item, row[15], row[14], on=True) for item, row in zip(placed, found, strict=True)]


def _former_refreshed(
    connection: Any,
    found: list[Candidate],
    *,
    locked: bool = True,
    run: bool = False,
    reads: diskroom.Reads | None = None,
) -> list[Candidate]:
    """`load.refreshed` of before, verbatim but for the names of its helpers."""
    if not found:
        return found
    units = occupancy.counts(connection, [item.device_id for item in found], locked=locked)
    round_ = occupancy.next_turn(connection) if locked else -1
    at = found[0].read_at
    reserved = (
        {}
        if at is None
        else load._reservations(
            connection, [item.device_id for item in found], at, sessions=load.free_placement(), reads=reads
        )
    )
    return [
        replace(
            item,
            occupancy=units.get(item.device_id, 0),
            turn=round_,
            reserved=item.reserved
            if item.read_at is None
            else load._reserved(reserved.get(item.device_id, diskroom.NONE), item.wg_id, run=run),
        )
        for item in found
    ]


def _decided(desk: Desk, monkeypatch: pytest.MonkeyPatch, *, before: bool, turn: int) -> Decision:
    """The decision for a new session of the writer in the scene's workgroup at round `turn`, with the reads of before
    or of now, in a transaction rolled back afterwards."""
    with desk.hub.pool.connection() as connection, monkeypatch.context() as patch:
        patch.setattr(occupancy, "next_turn", lambda _connection: turn)
        if before:
            patch.setattr(load, "candidates", _former_candidates)
            patch.setattr(load, "refreshed", _former_refreshed)
        try:
            return load.decide(connection, desk.wg, desk.hub.clock(), ONLINE, owner=UUID(desk.scene.writer.id))
        finally:
            connection.rollback()


def _devices(desk: Desk, owner: psycopg.Connection[Any]) -> list[str]:
    """`DEVICES` more devices of the scene's organization, assigned to its workgroup, and every device online; the IDs
    of all devices of the workgroup."""
    values = {"device": desk.scene.device.id, "now": desk.hub.clock(), "count": DEVICES}
    with owner.transaction():
        owner.execute(_DEVICES, values)
        owner.execute(_PRESENCE, values)
    return [str(row[0]) for row in desk.rows("SELECT device_id FROM hub.wg_device WHERE wg_id = %s", desk.wg)]


def _state(desk: Desk, owner: psycopg.Connection[Any], devices: list[str], template: str, rng: random.Random) -> None:
    """A random state of the workgroup's devices, VMs and sessions (module docstring); the sessions copied from
    `template`, the earlier state's VMs and copies removed first."""
    now = desk.hub.clock()
    full = rng.random() < 0.2  # no device with room: the decision places nothing
    with owner.transaction():
        owner.execute("DELETE FROM hub.session WHERE id <> %s", (template,))
        owner.execute("DELETE FROM hub.vm")
        for device in devices:
            capacity = {
                "vm_memory_budget_mib": rng.choice((16384, 28672, 65536)),
                "vm_memory_used_mib": rng.choice((0, 8192, 16384)),
                "vm_slots_total": 3,
                "vm_slots_free": 0 if full else rng.randint(0, 3),
                "pool_ready": 0 if full else rng.randint(0, 1),
                "memory_free_mib": rng.choice((4096, 65536, 204800)),
                "sessions_per_vm": rng.choice((0, 1, 2)),
                diskroom.CONTAINER_FREE: (1 if full else rng.randint(20, 400)) * 1024,
                diskroom.CONTAINER_GROWTH: (0 if full else rng.randint(0, 60)) * 1024,
                **({"cpus": rng.choice((8, 16))} if rng.random() < 0.7 else {}),
            }
            free = rng.choice((None, rng.randint(0, 1000), rng.randint(0, 1000)))
            owner.execute(
                "UPDATE hub.device SET vm_class = 'M6', capacity = %s, load_score = %s, load_measured_at = %s,"
                " free_milli = %s, free_binding = %s WHERE id = %s",
                (Jsonb(capacity), rng.randint(0, 100), now, free, None if free is None else "disk", device),
            )
        vms: dict[str, list[str]] = {device: [] for device in devices}
        for device in rng.sample(devices, rng.randint(0, len(devices))):
            for _ in range(rng.randint(1, 3)):
                vm_id = f"vm-{rng.getrandbits(32):08x}"
                owner.execute(
                    "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib,"
                    " created_at, state_at) VALUES (%s, %s, %s, %s, 'golden-1', 4, 8192, %s, %s, %s)"
                    " ON CONFLICT DO NOTHING",
                    (vm_id, device, desk.wg, rng.choice(VM_STATES), rng.choice((15, 20, 40)), now, now),
                )
                vms[device].append(vm_id)
        copy = _copied(owner, _SESSION, "session", _SESSION_VALUES)
        for _ in range(rng.randint(0, 3 * len(devices))):
            device = rng.choice(devices)
            vm = rng.choice([None, *vms[device]])
            owner.execute(copy, {"session": template, "device": device, "vm": vm, "state": rng.choice(SESSION_STATES)})


def test_the_placement_decides_as_before_on_many_states(
    desk: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candidates, their units and reservations and the decision are those of the reads of before, in every state,
    switch state and round (module docstring); the states reach placements on several devices and no placement."""
    _task, template = desk.started()
    devices = _devices(desk, owner)
    assert len(devices) == DEVICES + 2
    rng = random.Random(2304)
    chosen: set[str] = set()
    unplaced = 0
    seen = {"vms": 0, "units": 0, "reserved": 0}
    for _ in range(STATES):
        _state(desk, owner, devices, template, rng)
        for on in (False, True):
            monkeypatch.setitem(load._bound, "placement_free_figure", on)
            with desk.hub.pool.connection() as connection:
                now = desk.hub.clock()
                found = load.candidates(connection, desk.wg, now, ONLINE)
                assert found == _former_candidates(connection, desk.wg, now, ONLINE)
                units, reserved = load.units_reserved(connection, devices, now, sessions=on)
                assert units == occupancy.counts(connection, devices, locked=False)
                assert reserved == diskroom.reservations(connection, devices, now, sessions=on)
                connection.rollback()
            seen["vms"] += sum(bool(item.vms) for item in found)
            seen["units"] += sum(bool(value) for value in units.values())
            seen["reserved"] += sum(value.container_mib > 0 for value in reserved.values())
            for turn in TURNS:
                decision = _decided(desk, monkeypatch, before=False, turn=turn)
                assert decision == _decided(desk, monkeypatch, before=True, turn=turn), (on, turn)
                if isinstance(decision, Placement):
                    chosen.add(decision.device_id)
                else:
                    unplaced += 1
    assert len(chosen) >= 3, chosen
    assert unplaced > 0
    assert all(count > 0 for count in seen.values()), seen


def test_a_placement_reads_candidates_and_counts_in_one_statement_each(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One decision makes the candidates' statement with their VMs once, the statement of the units and reservations
    once, neither of the four statements of before, and `STATEMENTS` statements in all (two fewer than before)."""
    desk.vm(desk.scene.device, "running")
    executed: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        if not str(query).startswith(POOL_RESET):
            executed.append(str(query))
        return execute(self, query, *args, **kwargs)

    for on in (False, True):
        monkeypatch.setitem(load._bound, "placement_free_figure", on)
        executed.clear()
        with desk.hub.pool.connection() as connection:
            monkeypatch.setattr(psycopg.Connection, "execute", counted)
            try:
                decision = load.decide(connection, desk.wg, desk.hub.clock(), ONLINE, owner=UUID(desk.scene.writer.id))
            finally:
                monkeypatch.setattr(psycopg.Connection, "execute", execute)
                connection.rollback()
        assert isinstance(decision, Placement), decision
        assert len(executed) == STATEMENTS[on], (on, len(executed), [text[:80] for text in executed])
        assert not set(executed) & {_FORMER_VMS, occupancy.COUNTS, diskroom.RESERVED_SQL}
        assert executed.count(load.candidates_sql(by_free=on)) == 1
        assert executed.count(load.UNITS_RESERVED_SQL) == 1
