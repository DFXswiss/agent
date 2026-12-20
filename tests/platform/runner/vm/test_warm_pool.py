"""ADR-1824: the warm session VM follows the hub's switch `warm_vm_pool` (the device state's `warm_pool`).

Off - and for a device state without the field, the safe default - the device clones, refills and pre-starts no warm
VM, gives back the ready one it holds, and a session's VM is cloned on demand; a VM a session took stays. On, the pool
is as before. Before the first device state (None) the pool neither fills nor drains, so a restart throws nothing away.
Lima is the fake with real guest processes (`guests.py`), the store a real PostgreSQL database.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.model import gateways
from agent_runner.vm import records, tasks
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.pool import (
    WARM_POOL_FIELD,
    WARM_POOL_KEY,
    VmEnv,
    VmSettings,
    warm_pool_fields,
    warm_pool_named,
    warm_pool_size,
    warm_pool_state,
    warm_pool_unreadable,
)
from agent_runner.vm.records import TokenStore

from .guests import GOLDEN, ORG, SETTINGS, WG_A, WG_B, Harness


def states(harness: Harness) -> dict[str, str]:
    return {row["id"]: row["state"] for row in harness.vms()}


def pool_rows(harness: Harness) -> list[dict[str, Any]]:
    return [row for row in harness.vms() if row["state"] == "pool"]


def warm_logs(harness: Harness) -> list[str]:
    return [str(fields["state"]) for name, fields in harness.logs if name == "vm.warm_pool"]


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, None),  # no device state yet: the pool is held as it is
        ({}, False),  # an older hub names no field: off, the safe default
        ({WARM_POOL_FIELD: False}, False),
        ({WARM_POOL_FIELD: True}, True),
        ({WARM_POOL_FIELD: "true"}, False),  # only the JSON value true switches it on
        ({WARM_POOL_FIELD: 1}, False),
        ({WARM_POOL_FIELD: None}, False),
    ],
)
def test_the_device_state_names_the_warm_pool(desired: dict[str, Any] | None, expected: bool | None) -> None:
    assert WARM_POOL_FIELD == "warm_pool"
    assert warm_pool_named(desired) is expected


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        (None, False),
        ({}, False),  # an older hub: off, but no unreadable value
        ({WARM_POOL_FIELD: True}, False),
        ({WARM_POOL_FIELD: False}, False),
        ({WARM_POOL_FIELD: "true"}, True),
        ({WARM_POOL_FIELD: 1}, True),
        ({WARM_POOL_FIELD: None}, True),
        ({WARM_POOL_FIELD: {"on": True}}, True),
    ],
)
def test_a_value_that_is_no_boolean_is_unreadable(desired: dict[str, Any] | None, expected: bool) -> None:
    assert warm_pool_unreadable(desired) is expected


def test_the_states_and_their_log_fields() -> None:
    assert [warm_pool_state(warm, False) for warm in (True, False, None)] == ["on", "off", "unknown"]
    assert warm_pool_state(False, True) == "unreadable"
    assert warm_pool_fields("off") == {"state": "off"}
    assert warm_pool_fields("unreadable") == {"state": "unreadable", "cause": "decision_missing"}


def test_an_unreadable_value_keeps_no_reserve_and_is_reported(harness: Harness) -> None:
    """ADR-820 §5: a `warm_pool` the runner cannot read is kept off - the ready warm VM goes, none is cloned - and is
    reported visibly as `decision_missing`, never as a silent off; recorded for the status commands as well."""
    harness.add_golden()

    async def fill(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(fill) == 1
    harness.warm, harness.unreadable = False, True
    assert harness.run(fill) == 0
    assert pool_rows(harness) == []
    assert ("vm.warm_pool", {"state": "unreadable", "cause": "decision_missing"}) in harness.logs
    with psycopg.connect(harness.dsn, autocommit=True) as conn:
        row = conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (WARM_POOL_KEY,)).fetchone()
    assert row is not None
    assert row[0] == "unreadable"


def test_the_recorded_state_gives_the_size() -> None:
    assert [warm_pool_size(1, warm) for warm in ("on", "off", "unknown", None)] == [1, 0, 0, 0]


def test_without_the_hubs_word_the_env_keeps_no_warm_vm(tmp_path: Any) -> None:
    """The default of `VmEnv.warm_pool` is off: a construction that names no switch keeps no reserve."""
    env = VmEnv(lima=None, db=None, settings=SETTINGS, tokens=TokenStore(tmp_path), physical_mib=lambda: 0)  # type: ignore[arg-type]
    assert env.warm_pool() is False
    assert env.warm_pool_unreadable() is False
    assert (env.pool_size(), env.pool_unknown()) == (0, False)
    env.warm_pool = lambda: True
    assert (env.pool_size(), env.pool_unknown()) == (SETTINGS.pool_size, False)
    env.warm_pool = lambda: None
    assert (env.pool_size(), env.pool_unknown()) == (0, True)
    # a central executor keeps none and holds nothing (ADR-538); a device without a pool size holds nothing either
    env.central = lambda: True
    assert (env.pool_size(), env.pool_unknown()) == (0, False)
    env.central = lambda: False
    env.settings = VmSettings(**{**SETTINGS.__dict__, "pool_size": 0})
    assert (env.pool_size(), env.pool_unknown()) == (0, False)
    env.warm_pool = lambda: True
    assert env.pool_size() == 0


def test_off_the_pool_stays_empty_at_rest(harness: Harness) -> None:
    """Zero reserve at rest: refill after refill clones nothing, and the golden stays for the demand."""
    harness.warm = False
    harness.add_golden()

    async def body(manager: VmManager) -> list[int]:
        return [await manager.refill() for _ in range(3)]

    assert harness.run(body) == [0, 0, 0]
    assert harness.vms() == []
    assert not [argv for argv, _ in harness.fake.calls if argv[0] in ("clone", "start")]
    assert warm_logs(harness) == ["off"]  # logged once per change, not per pass
    assert not [name for name, _ in harness.logs if name == "vm.pool_filled"]

    async def golden(manager: VmManager) -> Any:
        return await records.ready_golden(manager.env.db)

    assert harness.run(golden).version == GOLDEN


def test_on_the_pool_is_kept_as_before(harness: Harness) -> None:
    """The switch on restores the warm VM: one pool VM of the fixed `POOL_SIZE`."""
    harness.add_golden()

    async def body(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(body) == 1
    assert [row["state"] for row in harness.vms()] == ["pool"]
    assert warm_logs(harness) == ["on"]


def test_switching_off_gives_back_the_ready_vm_and_keeps_the_assigned_ones(harness: Harness) -> None:
    """Deactivation with a ready warm VM, a running workgroup VM and a warm VM a session took in the same moment
    (`assigning`): only the ready one goes, its claim never takes the one the session holds."""
    harness.add_golden()

    async def setup(manager: VmManager) -> tuple[str, str, str]:
        running = await manager.ensure_vm(ORG, WG_A)  # takes the warm VM, the refill makes the next one
        await manager.refill()
        taken = (await records.live(manager.env.db, "pool"))[0]
        await records.transition(manager.env.db, taken.id, ("pool",), state="assigning")  # a session takes it now
        await manager.refill()
        ready = (await records.live(manager.env.db, "pool"))[0]
        return running.id, taken.id, ready.id

    running, taken, ready = harness.run(setup)
    harness.warm = False

    async def off(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(off, reconcile=False) == 0
    found = states(harness)
    assert (found[running], found[taken], found[ready]) == ("running", "assigning", "deleted")
    assert pool_rows(harness) == []
    assert warm_logs(harness)[-1] == "off"


def test_off_a_session_gets_a_cold_clone_and_never_a_leftover_warm_vm(harness: Harness) -> None:
    """A warm VM left from before the switch is not handed out: the session's VM is cloned on demand, and the leftover
    goes with the next refill."""
    harness.add_golden()

    async def fill(manager: VmManager) -> str:
        await manager.refill()
        return (await records.live(manager.env.db, "pool"))[0].id

    leftover = harness.run(fill)
    harness.warm = False

    async def demand(manager: VmManager) -> tuple[str, str]:
        row = await manager.ensure_vm(ORG, WG_A)
        state = {r.id: r.state for r in await records.live(manager.env.db)}
        await manager.refill()
        return row.id, state[leftover]

    vm_id, before_refill = harness.run(demand)  # the reconciliation keeps a running warm VM
    assert vm_id != leftover
    assert before_refill == "pool"
    assert states(harness)[vm_id] == "running"
    assert states(harness)[leftover] == "deleted"


def test_off_concurrent_cold_demands_each_get_their_vm(harness: Harness) -> None:
    """Cold demand of two workgroups at once with the switch off: each gets a running VM of its own, no reserve."""
    harness.warm = False
    harness.add_golden()

    async def body(manager: VmManager) -> list[Any]:
        return list(await asyncio.gather(manager.ensure_vm(ORG, WG_A), manager.ensure_vm(ORG, WG_B)))

    first, second = harness.run(body)
    assert {first.wg_id, second.wg_id} == {WG_A, WG_B}
    assert first.id != second.id
    assert sorted(row["state"] for row in harness.vms()) == ["running", "running"]
    assert pool_rows(harness) == []


def test_before_the_first_device_state_the_pool_is_held(harness: Harness) -> None:
    """Restart: until the hub named `warm_pool` the warm VM is neither thrown away nor cloned."""
    harness.add_golden()

    async def fill(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(fill) == 1
    before = pool_rows(harness)
    harness.warm = None
    assert harness.run(fill) == 0  # after the restart's reconciliation: held
    assert pool_rows(harness) == before
    assert warm_logs(harness)[-1] == "unknown"
    assert not [argv for argv, _ in harness.fake.calls if argv[0] == "delete"]


def test_unknown_on_an_empty_pool_clones_nothing(harness: Harness) -> None:
    harness.warm = None
    harness.add_golden()

    async def body(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(body) == 0
    assert harness.vms() == []


def test_off_survives_a_restart_and_re_enabling_restores_the_pool(harness: Harness) -> None:
    """Off across a restart stays empty; switched on again, the next refill makes the warm VM as before."""
    harness.warm = False
    harness.add_golden()

    async def refill(manager: VmManager) -> int:
        return await manager.refill()

    assert harness.run(refill) == 0
    assert harness.run(refill) == 0  # a second daemon run: reconciled again, still nothing
    assert harness.vms() == []
    harness.warm = True
    assert harness.run(refill) == 1
    assert [row["state"] for row in harness.vms()] == ["pool"]
    assert warm_logs(harness)[-2:] == ["off", "on"]


def test_off_the_first_session_starts_normally(harness: Harness) -> None:
    """The first session of a workgroup succeeds on its cold VM, and a later one reuses that VM."""
    harness.warm = False
    harness.add_golden()

    async def body(manager: VmManager) -> tuple[Any, Any]:
        first = await manager.ensure_vm(ORG, WG_A)
        again = await manager.ensure_vm(ORG, WG_A)
        return first, again

    first, again = harness.run(body)
    assert first.state == "running"
    assert again.id == first.id  # reuse of the workgroup's VM is unchanged
    assert pool_rows(harness) == []


def test_the_applied_state_is_recorded_for_the_status_commands(harness: Harness) -> None:
    """`pool status` and `status` run without the device state: the refill records each change of the switch."""
    harness.add_golden()

    def recorded() -> str | None:
        with psycopg.connect(harness.dsn, autocommit=True) as conn:
            row = conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (WARM_POOL_KEY,)).fetchone()
        return None if row is None else str(row[0])

    async def refill(manager: VmManager) -> int:
        return await manager.refill()

    assert recorded() is None
    found = []
    for warm in (None, False, True):
        harness.warm = warm
        harness.run(refill)
        found.append(recorded())
    assert found == ["unknown", "off", "on"]


def test_a_failed_record_is_written_by_the_next_pass(harness: Harness) -> None:
    """A write of the applied state that fails (the store restarts) counts as no change seen: the next refill records
    it, so the status commands never keep a stale state."""
    harness.warm = False
    harness.add_golden()

    class Restarting:
        def connection(self) -> Any:
            raise psycopg.OperationalError("the store restarts")

    async def body(manager: VmManager) -> tuple[str | None, list[str]]:
        store = manager.env.db
        manager.env.db = Restarting()
        with pytest.raises(psycopg.OperationalError):
            await manager.refill()
        seen = manager.warm_seen
        manager.env.db = store
        await manager.refill()
        async with store.connection() as conn:
            cursor = await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (WARM_POOL_KEY,))
            rows = [str(row[0]) for row in await cursor.fetchall()]
        return seen, rows

    assert harness.run(body) == (None, ["off"])
    assert warm_logs(harness) == ["off"]  # logged once, when it was recorded


def test_the_daemon_reads_the_switch_from_its_device_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """`vm.tasks.warm_pool_of`: the newest device state of the session service; None before there is one."""
    found: list[Any] = [None]
    monkeypatch.setattr(gateways, "running_service", lambda _context: found[0])
    assert tasks.warm_pool_of(object()) is None
    found[0] = SimpleNamespace(env=SimpleNamespace(desired=None))
    assert tasks.warm_pool_of(object()) is None
    found[0].env.desired = {"warm_pool": True}
    assert tasks.warm_pool_of(object()) is True
    found[0].env.desired = {"warm_pool": False}
    assert tasks.warm_pool_of(object()) is False
    found[0].env.desired = {}
    assert tasks.warm_pool_of(object()) is False
    assert tasks.warm_pool_unreadable_of(object()) is False
    found[0].env.desired = {"warm_pool": "yes"}
    assert (tasks.warm_pool_of(object()), tasks.warm_pool_unreadable_of(object())) == (False, True)
    found[0] = None
    assert tasks.warm_pool_unreadable_of(object()) is False
