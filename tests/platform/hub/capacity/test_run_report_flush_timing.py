"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 4, V66 of docs/platform/hub-call-inventory/):
`POST /v1/device/run-placements/report` and `/cancel` answer within 100 ms at a volume like production's; a report that
only renews a lease (`alive`, a repeated `accepted`) commits without waiting for the flush of the write-ahead log, and
every other report and the cancel wait for it (`agent_hub.runplace.store`, "No wait for the disk";
`agent_hub.db.flush`).

A synchronous commit returns only once the log is on the disk, and a disk that other writes keep busy makes that flush
take far longer than the commit's own work: a cancel's `COMMIT` took 107.9 ms in the timing runs of #1776 (V66.md),
the work start's 294.9 ms (V23.md). How busy the disk is at a given moment is the machine's, so the test asserts how
each call commits, which holds on every machine, and that each call holds the bound.

The estate is the one of `test_run_placement_timing` (the volume of `test_work_start_timing`, 600 running and 200,000
ended attempts of placed runs, every device a certified platform device that announced `run.placed`); the reports come
from an enrolled device of the test that takes the attempts (`reporter`, with the scene's own device the only devices
that announce `run.placed`), as in that test. Measured, `TRIES` calls each, at the hub (`HubTime`, ADR-1191 section 2):
`run report accepted`, `run report accepted, repeated`, `run report alive`, `run report started`, `run report ended`
(one attempt through its life), `run report refused` (an attempt the target refuses) and `run cancel` (the source's
cancel of a placed attempt).

Each call also states how its transaction committed: `store.report` and `store.cancel` are wrapped to read the setting
`synchronous_commit` at their end, inside the request's transaction (one statement more, measured with the call); on
the code before the repair every call read `on`, and on the code of #2167 before its Review 1 every one but `started`
and `ended` read `off`. The hub's own record of its statements (`agent_hub.http.timing`)
gives the slowest `COMMIT` of the routes in each call, which the report prints.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.runplace import store
from tests.platform.hub import statement_budget
from tests.platform.hub.capacity.test_run_placement_timing import (
    _ATTEMPTS,
    _OPERATIONS,
    _PLATFORM,
    CANCEL,
    ENDED,
    PATH,
    REPORT,
    RUNNING,
)
from tests.platform.hub.capacity.test_work_start_timing import (
    _CLOSED,
    _WAITING,
    BOUND,
    CLOSED,
    ROOMY,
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

TRIES = 20
_SETTING = "SELECT pg_catalog.current_setting('synchronous_commit')"
_COMMIT = timing.command_shape(b"COMMIT")
_ROUTES = (f"POST {REPORT}", f"POST {CANCEL}")
LATER = frozenset({"run report accepted, repeated", "run report alive"})
"""The calls whose commit does not wait for the disk (`agent_hub.runplace.store`, "No wait for the disk"); every other
one waits."""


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
            connection.execute(_OPERATIONS, {**values, "ids": list(operations.values()), "sessions": list(operations)})
            connection.execute(_ATTEMPTS, {**values, "count": RUNNING + ENDED, "running": RUNNING})
            connection.execute("ANALYZE hub.work_start, hub.device, hub.operation, hub.run_placement")
        quiet(migrated_db, *SEEDED, "hub.work_start", "hub.operation", "hub.run_placement")
    return desk, mains, operations


class _Calls:
    """The measured calls: each one's time at the hub, the slowest `COMMIT` of the two routes in it (the hub's own
    record of its statements, `agent_hub.http.timing`), its answer and how its transaction committed (the setting
    `synchronous_commit` read at the end of `store.report` or `store.cancel`, in the request's transaction)."""

    def __init__(self, hub_time: HubTime, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hub_time = hub_time
        self.settings: list[str] = []
        self.commits: list[float] = []
        self.figures: dict[str, list[float]] = {}
        self.slowest_commit: dict[str, list[float]] = {}
        self.answers: dict[str, list[str]] = {}
        self.stated: dict[str, list[str]] = {}
        report, cancel, done = store.report, store.cancel, timing.statement_done

        def stated(work: Any) -> Any:
            def run(connection: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
                answer = work(connection, *args, **kwargs)
                row = connection.execute(_SETTING).fetchone()
                self.settings.append(str(row[0]))
                return dict(answer)

            return run

        def recorded(query: Any, seconds: float, *, command: bool = False, fixed: Any = None) -> None:
            done(query, seconds, command=command, fixed=fixed)
            owner = timing.CURRENT.get()
            if command and owner is not None and owner.name in _ROUTES and timing.command_shape(query) == _COMMIT:
                self.commits.append(seconds)

        monkeypatch.setattr(store, "report", stated(report))
        monkeypatch.setattr(store, "cancel", stated(cancel))
        monkeypatch.setattr(timing, "statement_done", recorded)

    def measured(self, name: str, client: Any, path: str, body: dict[str, Any]) -> dict[str, Any]:
        before, said, committed = len(self.hub_time.seconds), len(self.settings), len(self.commits)
        response = client.post(path, json=body)
        assert response.status_code == 200, response.text
        assert len(self.hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        assert len(self.settings) == said + 1, "a measured call is one report or cancel"
        assert len(self.commits) > committed, "the route's transaction commits"
        found = dict(response.json())
        self.figures.setdefault(name, []).append(self.hub_time.seconds[-1])
        self.slowest_commit.setdefault(name, []).append(max(self.commits[committed:]))
        self.answers.setdefault(name, []).append(str(found.get("state")))
        self.stated.setdefault(name, []).append(self.settings[-1])
        return found

    def report(self) -> None:
        print(
            "\n".join(
                f"RUN-REPORT-FLUSH {name}: {max(found) * 1000:.1f} ms at the hub, median"
                f" {sorted(found)[len(found) // 2] * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in found]};"
                f" slowest COMMIT of each call ms {[round(v * 1000, 2) for v in self.slowest_commit[name]]};"
                f" answers {sorted(set(self.answers[name]))}; commit {sorted(set(self.stated[name]))}"
                for name, found in self.figures.items()
            )
        )


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_reports_and_the_cancel_answer_within_100_ms_and_skip_the_wait_only_to_renew_a_lease(
    world: World,
    fleet: Fleet,
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, mains, operations = estate
    scene, hub = desk.scene, desk.hub
    reporter = world.device()  # an enrolled device with its keys, the target of the attempts
    world.join(scene.draft, reporter, wgs={desk.wg: "device"})
    desk.online(reporter, ROOMY)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_PLATFORM + " WHERE id = %s", (reporter.id,))
        connection.execute(
            "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id <> ALL(%s::uuid[])",
            ([scene.device.id, reporter.id],),
        )
    devices = {reporter.id: reporter, scene.device.id: scene.device}
    source = fleet.client(scene.device)
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    calls = _Calls(hub_time, monkeypatch)

    def ticket(session: str, number: int, action: str = "poll") -> dict[str, Any]:
        response = source.post(
            PATH,
            json={
                "session_id": session,
                "ticket": f"{number:016x}",
                "cpus": 2,
                "kind": "run",
                "action": action,
                "operation_id": operations[session],
                "declared": None,
            },
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    def placed(session: str, number: int) -> tuple[str, Any]:
        """A new ticket of `session` placed (unmeasured): its attempt and the client of its target."""
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        answer = ticket(session, number)
        assert answer["state"] == "placed", answer
        return str(answer["placement_id"]), fleet.client(devices[answer["device_id"]])

    for index in range(TRIES):
        attempt, target = placed(mains[index], 5000 + index)
        calls.measured("run report accepted", target, REPORT, {"placement_id": attempt, "event": "accepted"})
        calls.measured("run report accepted, repeated", target, REPORT, {"placement_id": attempt, "event": "accepted"})
        calls.measured("run report alive", target, REPORT, {"placement_id": attempt, "event": "alive"})
        calls.measured(
            "run report started", target, REPORT, {"placement_id": attempt, "event": "started", "token": "a" * 32}
        )
        calls.measured(
            "run report ended", target, REPORT, {"placement_id": attempt, "event": "ended", "outcome": "passed"}
        )
    for index in range(TRIES):
        attempt, target = placed(mains[TRIES + index], 6000 + index)
        body = {"placement_id": attempt, "event": "refused", "reason": "disk"}
        calls.measured("run report refused", target, REPORT, body)
        ticket(mains[TRIES + index], 6000 + index, "close")  # unmeasured: it holds no later ticket of the caller back
        attempt, _target = placed(mains[2 * TRIES + index], 7000 + index)
        calls.measured("run cancel", source, CANCEL, {"placement_id": attempt, "reason": "operation_ended"})
    calls.report()
    assert set(calls.answers["run report started"]) == {"running"}, calls.answers
    assert set(calls.answers["run report ended"]) == {"ended"}, calls.answers
    assert set(calls.answers["run report refused"]) == {"refused"}, calls.answers
    assert set(calls.answers["run cancel"]) == {"cancelled"}, calls.answers
    expected = {name: {"off" if name in LATER else "on"} for name in calls.stated}
    assert {name: set(found) for name, found in calls.stated.items()} == expected, calls.stated
    assert all(max(found) < BOUND for found in calls.figures.values()), calls.figures
