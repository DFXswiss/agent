"""Fixtures of the operations suites: those of the outbox suites plus the operations helper, a recorder of the
operation signals, the discovered budget check before and after every test, and the child placement over scenes
without a database (`placed`)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.capacity import room as capacity_room
from agent_hub.device.features import CAPACITY_MOVE, CHILD_PROGRAM
from agent_hub.operations import limits, placement
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Candidate
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import CHILD_NEED, Ops
from tests.platform.hub.outbox.conftest import desk, fleet, fresh_chains, fresh_state, outbox, published, world
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.scheduler.test_strain import NOW

__all__ = ["desk", "fleet", "fresh_chains", "fresh_state", "op_signals", "ops", "outbox", "published", "world"]
SIGNALS = ("operation.finished", "subagent.finished")
RUNTIME = "agent.codex-app-server"
"""The runtime feature of a second program a review subagent runs (ADR-1882), in the scenes of `placed`."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(outbox: Outbox, fleet: Fleet) -> Ops:
    return Ops(outbox, fleet)


@pytest.fixture
def op_signals() -> Iterator[list[tuple[str, dict[str, Any]]]]:
    """Every `operation.finished` and `subagent.finished` signal (the discovered subscribers stay)."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def record(name: str, ids: Mapping[str, Any]) -> None:
        seen.append((name, {key: str(value) for key, value in ids.items()}))

    found = {name: list(items) for name, items in signals.configure().items()}
    for name in SIGNALS:
        found.setdefault(name, []).append(record)
    signals.configure(found)
    yield seen
    signals.configure()


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`placement.device_for` over the given candidates without a database, with the hub switch `child_anywhere` on
    (`test_child_independent_placement.py`, rule E-92; `test_child_anywhere_switch.py` sets the switch after it): the
    real order over the scene's candidates, room is the really free RAM for a child, `outdated` names the devices whose
    runner has not announced `capacity.move`, `below` those below the minimum runner version. A module that defines
    its own `placed` (`test_child_strain.py`) overrides it."""
    monkeypatch.setitem(load._bound, "child_anywhere", True)
    found: list[Candidate] = []
    older: set[str] = set()
    old: set[str] = set()
    beside: set[str] = set()  # the devices that announced `subagent.beside` (ADR-2928)
    running: set[str] = set()  # the devices that announced the child's own program (`runtime`, ADR-1882)
    unnamed: set[str] = set()  # the devices that have not announced `child.program` (ADR-1027 section 6)

    def announced(_connection: Any, device_id: Any, feature: str) -> bool:
        if feature == RUNTIME:
            return str(device_id) in running
        if feature == "subagent.beside":
            return str(device_id) in beside
        if feature == CHILD_PROGRAM:
            return str(device_id) not in unnamed
        assert feature == CAPACITY_MOVE
        return str(device_id) not in older

    def with_runtime(_connection: Any, candidates: list[Candidate], runtime: str | None) -> list[Candidate]:
        return candidates if runtime is None else [item for item in candidates if item.device_id in running]

    def outdated(_connection: Any, devices: Any, feature: str) -> list[str]:
        assert feature == CAPACITY_MOVE
        return sorted(str(item) for item in devices if str(item) in older)

    monkeypatch.setattr(placement, "announced", announced)
    monkeypatch.setattr(placement, "outdated_devices", outdated)
    monkeypatch.setattr(placement, "outdated_parent", lambda *_args: False)
    monkeypatch.setattr(placement, "_bound", lambda *_args: False)
    monkeypatch.setattr(placement, "one_vm", lambda *_args: False)
    monkeypatch.setattr(placement, "below_minimum", lambda _connection, device_id: str(device_id) in old)
    monkeypatch.setattr(load, "inputs", lambda *_args, **_kwargs: load.Inputs(list(found)))
    monkeypatch.setattr(load, "refreshed", lambda _connection, candidates: candidates)
    monkeypatch.setattr(load, "task_model", lambda *_args: False)
    # read only while the hub's settings are bound, which a test before this one in the same process may have left
    monkeypatch.setattr(load, "runtime_of", lambda *_args: None)
    monkeypatch.setattr(load, "with_runtime", with_runtime)
    # room by the hub's own formula without bookings, in the candidates' order: both branches
    # ask `with_room` once per placement
    monkeypatch.setattr(
        placement,
        "with_room",
        lambda _connection, items, _now: [
            item for item in items if capacity_room.has_room(item, CHILD_NEED, 0)
        ],
    )
    # the scene's candidates are the workgroup's devices: another one with `capacity.move` that runs the child's own
    # program lets a child wait (the task is pinned to no program), and the task is below its bound of sessions that
    # have not ended and the parent's device below its bound of waiting first children
    monkeypatch.setattr(
        placement,
        "other_mover",
        lambda _connection, _wg, parent, _task=None, *, runtime=None, needs=None, devices=None: any(
            item.device_id != str(parent)
            and (devices is None or item.device_id in devices)
            and item.device_id not in older
            and (runtime is None or item.device_id in running)
            for item in found
        ),
    )
    monkeypatch.setattr(placement, "task_full", lambda *_args: False)
    monkeypatch.setattr(placement, "device_full", lambda *_args: False)

    def run(
        parent: str,
        *candidates: Candidate,
        outdated: tuple[str, ...] = (),
        below: tuple[str, ...] = (),
        runs: tuple[str, ...] | None = None,
        takes: tuple[str, ...] = (),
        opens: tuple[str, ...] | None = None,
        unnames: tuple[str, ...] = (),
    ) -> UUID | placement.Waits | None:
        """`runs`: the child runs its own program (a reviewer, or one whose program the hub chose), which only these
        devices announced; None: the task's.
        `takes`: these devices start a child the hub placed on them after its registration (`subagent.beside`).
        `opens`: the devices that open its access (`Combination.devices`); None: any. `unnames`: the runners of these
        devices start a child they keep without its program (no `child.program`)."""
        found[:] = candidates
        older.clear()
        older.update(outdated)
        old.clear()
        old.update(below)
        beside.clear()
        beside.update(takes)
        running.clear()
        running.update(runs or ())
        unnamed.clear()
        unnamed.update(unnames)
        task: Any = type("Task", (), {"wg_id": "wg", "owner_id": "owner", "id": "task"})()
        own = runs is not None
        runtime = RUNTIME if own else None
        connection: Any = None  # every reader of the database is replaced above
        return placement.device_for(connection, task, UUID(parent), NOW, 30, runtime=runtime, own=own, devices=opens)

    return run
