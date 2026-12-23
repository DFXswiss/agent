"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 4, V23 of docs/platform/hub-call-inventory/):
`POST /v1/device/work-start` answers within 100 ms at a volume like production's, and its commit does not wait for the
flush of the write-ahead log (`agent_hub.capacity.starts`, "No wait for the disk"; `agent_hub.db.flush`).

A synchronous commit returns only once the log is on the disk. A disk that other writes keep busy makes that flush take
far longer than the commit's own work: single `COMMIT`s of this route took 294.9 and 129.4 ms in the timing runs of
#1776, and up to 77.5 ms while the server wrote a large file to the same disk (V23.md). How busy the disk is at a given
moment is the machine's, not the test's, so the test does not wait for such a moment: it asserts how each call commits,
which holds on every machine - without the wait, except the close of a run ticket that ends a live attempt, whose end
must be on the disk before the answer (`starts._close`) - and that each call holds the bound.

The estate is the one of `test_run_placement_timing` (the volume of `test_work_start_timing`, 600 running and 200,000
ended attempts of placed runs, every device a certified platform device that announced `run.placed`), with no device
taking part in moves, so the kind `work` is granted on its caller. Measured, `TRIES` calls each, at the hub (`HubTime`,
ADR-1191 section 2):

- `run admission, placed`, `run poll, live attempt`, `run close, live attempt`: a new ticket of a `test.run` placed on
  the least occupied device, the poll of its live attempt and the source's close of the ticket, which ends the attempt;
- `work admission, grant`, `work renewal`, `work close`: a new ticket of a work VM granted on the caller, the renewal of
  that grant and its close.

Each call also states how its transaction committed: `starts.dispatch` is wrapped to read the setting
`synchronous_commit` at its end, inside the request's transaction (one statement more, measured with the call), and
every call must commit as said above (`WAITS`); on the code before the repair every call read `on`. The hub's own
record of its statements (`agent_hub.http.timing`) gives the slowest `COMMIT` of the route in each call, which the
report prints.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from agent_hub.capacity import starts
from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.capacity.test_run_placement_timing import _ATTEMPTS, _OPERATIONS, _PLATFORM, ENDED, RUNNING
from tests.platform.hub.capacity.test_work_start_timing import (
    _CLOSED,
    _WAITING,
    BOUND,
    CLOSED,
    WAITING,
    _estate,
    _mains,
)
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, HubTime
from tests.platform.hub.tasks.support import Desk

PATH = "/v1/device/work-start"
TRIES = 20
_SETTING = "SELECT pg_catalog.current_setting('synchronous_commit')"
_COMMIT = timing.command_shape(b"COMMIT")
WAITS = frozenset({"run close, live attempt"})
"""The calls whose commit waits for the disk (`agent_hub.capacity.starts`, "No wait for the disk")."""


def _uuid7() -> str:
    millis = int(time.time() * 1000)
    rand = uuid.uuid4().int
    value = (millis << 80) | (0x7 << 76) | ((rand >> 64) & 0xFFF) << 64 | (0b10 << 62) | (rand & ((1 << 62) - 1))
    return str(uuid.UUID(int=value))


@pytest.fixture
def estate(world: World, fleet: Fleet, migrated_db: HubDatabase) -> tuple[Desk, list[str], dict[str, str]]:
    """The volume of the module docstring (fixture setup, not measured); the scene's desk, the idle main sessions on
    the caller and the `test.run` of each."""
    desk = Desk(org_device_scene(world))
    hub = desk.hub
    with statement_budget.fixture_setup("estate"):
        mains = _mains(desk)
        _estate(desk, mains[-1])
        operations = {session: _uuid7() for session in mains}
        values = {"now": hub.clock(), "caller": desk.scene.device.id}
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(_CLOSED, {**values, "count": CLOSED})
            connection.execute(_WAITING, {**values, "count": WAITING})
            connection.execute(_PLATFORM)
            connection.execute("UPDATE hub.device SET features = array_remove(features, 'capacity.move')")
            connection.execute(_OPERATIONS, {**values, "ids": list(operations.values()), "sessions": list(operations)})
            connection.execute(_ATTEMPTS, {**values, "count": RUNNING + ENDED, "running": RUNNING})
            connection.execute("ANALYZE hub.work_start, hub.device, hub.operation, hub.run_placement")
        quiet(migrated_db, *SEEDED, "hub.work_start", "hub.operation", "hub.run_placement")
    return desk, mains, operations


class _Calls:
    """The measured calls of the caller: each one's time at the hub, the slowest `COMMIT` of the route in it (the hub's
    own record of its statements, `agent_hub.http.timing`), its answer and how its transaction committed (the setting
    `synchronous_commit` read at the end of `starts.dispatch`, in the request's transaction)."""

    def __init__(self, client: Any, hub_time: HubTime, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client, self.hub_time = client, hub_time
        self.settings: list[str] = []
        self.commits: list[float] = []
        self.figures: dict[str, list[float]] = {}
        self.slowest_commit: dict[str, list[float]] = {}
        self.answers: dict[str, list[str]] = {}
        self.stated: dict[str, list[str]] = {}
        dispatch, done = starts.dispatch, timing.statement_done

        def stated(db: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            answer = dispatch(db, *args, **kwargs)
            row = db.execute(_SETTING).fetchone()
            self.settings.append(str(row[0]))
            return answer

        def recorded(query: Any, seconds: float, *, command: bool = False, fixed: Any = None) -> None:
            done(query, seconds, command=command, fixed=fixed)
            owner = timing.CURRENT.get()
            if (
                command
                and owner is not None
                and owner.name == f"POST {PATH}"
                and timing.command_shape(query) == _COMMIT
            ):
                self.commits.append(seconds)

        monkeypatch.setattr(starts, "dispatch", stated)
        monkeypatch.setattr(timing, "statement_done", recorded)

    def measured(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        before, said, committed = len(self.hub_time.seconds), len(self.settings), len(self.commits)
        response = self.client.post(PATH, json=body)
        assert response.status_code == 200, response.text
        assert len(self.hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        assert len(self.settings) == said + 1, "a measured call is one admission"
        assert len(self.commits) > committed, "the route's transaction commits"
        found = dict(response.json())
        self.figures.setdefault(name, []).append(self.hub_time.seconds[-1])
        self.slowest_commit.setdefault(name, []).append(max(self.commits[committed:]))
        self.answers.setdefault(name, []).append(str(found.get("placement_state") or found.get("state")))
        self.stated.setdefault(name, []).append(self.settings[-1])
        return found

    def report(self) -> None:
        print(
            "\n".join(
                f"WORK-START-FLUSH {name}: {max(found) * 1000:.1f} ms at the hub, median"
                f" {sorted(found)[len(found) // 2] * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in found]};"
                f" slowest COMMIT of each call ms {[round(v * 1000, 2) for v in self.slowest_commit[name]]};"
                f" answers {sorted(set(self.answers[name]))}; commit {sorted(set(self.stated[name]))}"
                for name, found in self.figures.items()
            )
        )


def _run(operations: dict[str, str], session: str, ticket: int, action: str = "poll") -> dict[str, Any]:
    return {
        "session_id": session,
        "ticket": f"{ticket:016x}",
        "cpus": 2,
        "kind": "run",
        "action": action,
        "operation_id": operations[session],
        "declared": None,
    }


def _work(session: str, ticket: int, action: str = "poll") -> dict[str, Any]:
    return {"session_id": session, "ticket": f"{ticket:016x}", "cpus": 2, "kind": "work", "action": action}


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_work_start_answers_within_100_ms_and_waits_for_the_disk_only_to_end_a_live_attempt(
    world: World,
    fleet: Fleet,
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, mains, operations = estate
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    calls = _Calls(fleet.client(desk.scene.device), hub_time, monkeypatch)
    for index in range(TRIES):
        session = mains[index]
        calls.measured("run admission, placed", _run(operations, session, 1000 + index))
        calls.measured("run poll, live attempt", _run(operations, session, 1000 + index))
        calls.measured("run close, live attempt", _run(operations, session, 1000 + index, "close"))
    for index in range(TRIES):
        session = mains[TRIES + index]
        calls.measured("work admission, grant", _work(session, 2000 + index))
        calls.measured("work renewal", _work(session, 2000 + index))
        calls.measured("work close", _work(session, 2000 + index, "close"))
    calls.report()
    assert set(calls.answers["run admission, placed"]) == {"placed"}, calls.answers
    assert set(calls.answers["work admission, grant"]) == {"grant"}, calls.answers
    expected = {name: {"on" if name in WAITS else "off"} for name in calls.stated}
    assert {name: set(found) for name, found in calls.stated.items()} == expected, calls.stated
    assert all(max(found) < BOUND for found in calls.figures.values()), calls.figures
