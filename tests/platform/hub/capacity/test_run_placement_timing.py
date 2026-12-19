"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the calls of placed runs (rule E-92, ADR-1776),
measured each single call at a volume like production's; every call answers within 100 ms, and every statement stays
within 100 ms (the `statement_budget` plugin fails a test on any slower statement).

The estate is the one of `test_work_start_timing` (`DEVICES` devices of the scene's organization, all assigned to its
workgroup, online and with a fresh load score, `TASKS` tasks, `SESSIONS` ended and `RESTING` resting main sessions,
`CLOSED` closed and `WAITING` open tickets in `hub.work_start`), every device a certified platform device of the class
sold that announced `run.placed`, and `MAINS` idle main sessions on the scene's device, each with a `test.run` of its
own.

Measured, `TRIES` calls each, at the hub (`HubTime`):

- `run admission, placed`: a new run ticket judged in full - the operation verified, every device of the workgroup
  ranked, the bookings of all of them read at once - and placed on the least occupied device;
- `run poll, live attempt`: the poll of a ticket whose attempt lives;
- `run report accepted`, `run report alive`, `run report started`, `run report ended`: the target's reports;
- `run cancel`: the source's cancel of a live attempt;
- `run admission, every target booked full`: every other device books a move that leaves it no room, so every one is
  weighed with its bookings (no cut after `starts.WEIGHED`) and the ticket waits `busy`;
- `run admission, ineligible`: no device announced `run.placed`; the ticket waits `ineligible`;
- `device state, caller` and `device state, target`: `GET /v1/device/state` with the section `run_placements`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.runplace import store
from agent_hub.runplace import stream as runstream
from tests.platform.hub import statement_budget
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

PATH = "/v1/device/work-start"
REPORT = "/v1/device/run-placements/report"
CANCEL = "/v1/device/run-placements/cancel"
TRIES = 20
_PLATFORM = (
    "UPDATE hub.device SET kind = 'platform', owner_org = NULL, vm_class = 'M6',"
    " features = array_append(array_remove(features, 'run.placed'), 'run.placed')"
)
_OPERATIONS = """
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)
SELECT o.id, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'test.run', 'executing', %(now)s
FROM unnest(%(ids)s::uuid[], %(sessions)s::uuid[]) AS o(id, session) JOIN hub.session s ON s.id = o.session
"""


_BOOKED_SESSIONS = """
SELECT DISTINCT ON (x.device_id) x.id, x.device_id FROM hub.session x
WHERE x.state = 'stopped' AND x.device_id <> %(caller)s
  AND NOT EXISTS (SELECT 1 FROM hub.session m WHERE m.task_id = x.task_id AND m.device_id = %(caller)s)
ORDER BY x.device_id, x.id
"""
"""The sessions `test_work_start_timing._BOOKED_FULL` marks, one per device but the caller, read in the fixture."""
BOOKED: list[tuple[str, str]] = []


def _uuid7() -> str:
    millis = int(time.time() * 1000)
    rand = uuid.uuid4().int
    value = (millis << 80) | (0x7 << 76) | ((rand >> 64) & 0xFFF) << 64 | (0b10 << 62) | (rand & ((1 << 62) - 1))
    return str(uuid.UUID(int=value))


@pytest.fixture
def estate(world: World, fleet: Fleet, migrated_db: HubDatabase) -> tuple[Desk, list[str], dict[str, str]]:
    """The volume of the module docstring (fixture setup: its statements are the scene's, not measured calls); the
    scene's desk, the idle main sessions on the caller and the `test.run` of each."""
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
            connection.execute("ANALYZE hub.work_start, hub.device, hub.operation")
        quiet(migrated_db, *SEEDED, "hub.work_start", "hub.operation")
        with hub.pool.connection() as connection:
            booked = connection.execute(_BOOKED_SESSIONS, values).fetchall()
    BOOKED[:] = [(str(row[0]), str(row[1])) for row in booked]
    return desk, mains, operations


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_calls_of_placed_runs_answer_within_100_ms_at_production_volume(
    world: World,
    fleet: Fleet,
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk, mains, operations = estate
    scene, hub = desk.scene, desk.hub
    values = {"now": hub.clock(), "caller": scene.device.id}
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    caller = fleet.client(scene.device)
    figures: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def at_hub(name: str, call: Callable[[int], str], prepare: Callable[[int], object] | None = None) -> None:
        figures[name], answers[name] = [], []
        for index in range(TRIES):
            if prepare is not None:
                prepare(index)
            before = len(hub_time.seconds)
            state = call(index)
            assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
            figures[name].append(hub_time.seconds[-1])
            answers[name].append(state)

    def poll(session: str, ticket: int) -> dict[str, Any]:
        response = caller.post(
            PATH,
            json={
                "session_id": session,
                "ticket": f"{ticket:016x}",
                "cpus": 2,
                "kind": "run",
                "action": "poll",
                "operation_id": operations[session],
                "declared": None,
            },
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    placed: list[dict[str, Any]] = []

    def admit(index: int) -> str:
        answer = poll(mains[index], 1000 + index)
        placed.append(answer)
        return str(answer.get("placement_state") or answer.get("reason"))

    try:
        _measure(
            desk,
            world=world,
            fleet=fleet,
            caller=caller,
            hub_time=hub_time,
            figures=figures,
            answers=answers,
            mains=mains,
            operations=operations,
            values=values,
            admit_list=placed,
            poll=poll,
            admit=admit,
            at_hub=at_hub,
        )
    finally:
        _report(figures, answers)
    assert all(max(found) < BOUND for found in figures.values()), figures


def _directly(
    hub: Any, figures: dict[str, list[float]], answers: dict[str, list[str]], placed: list[dict[str, Any]]
) -> None:
    """`stream end opened (admitted)` and `run attempts counted`: the functions the device socket and the admission
    call, each in a transaction of its own, timed from its start to its end (`TRIES` each)."""
    for name in ("stream end opened (admitted)", "run attempts counted"):
        figures[name], answers[name] = [], []
    for answer in placed[:TRIES]:
        placement, target = UUID(answer["placement_id"]), UUID(answer["device_id"])
        started = time.perf_counter()
        with hub.pool.connection() as connection, connection.transaction():
            found = runstream.admitted(connection, target, placement, phase="workspace", role="target", now=hub.clock())
        figures["stream end opened (admitted)"].append(time.perf_counter() - started)
        answers["stream end opened (admitted)"].append(found.state)
        started = time.perf_counter()
        with hub.pool.connection() as connection, connection.transaction():
            count = store.failed_attempts(connection, found.work_start)
        figures["run attempts counted"].append(time.perf_counter() - started)
        answers["run attempts counted"].append(str(count))


def _report(figures: dict[str, list[float]], answers: dict[str, list[str]]) -> None:
    print(
        "\n".join(
            f"RUN-PLACEMENT {name}: {max(found) * 1000:.1f} ms at the hub, median"
            f" {sorted(found)[len(found) // 2] * 1000:.1f} ms; every call ms {[round(v * 1000, 1) for v in found]};"
            f" answers {answers[name]}"
            for name, found in figures.items()
            if found
        )
    )


def _measure(
    desk: Desk,
    *,
    world: World,
    fleet: Fleet,
    caller: Any,
    hub_time: HubTime,
    figures: dict[str, list[float]],
    answers: dict[str, list[str]],
    mains: list[str],
    operations: dict[str, str],
    values: dict[str, Any],
    admit_list: list[dict[str, Any]],
    poll: Callable[[str, int], dict[str, Any]],
    admit: Callable[[int], str],
    at_hub: Callable[..., None],
) -> None:
    scene, hub = desk.scene, desk.hub
    placed = admit_list
    at_hub("run admission, placed", admit)
    assert all(answer["state"] == "placed" for answer in placed), placed
    at_hub("run poll, live attempt", lambda index: str(poll(mains[index], 1000 + index)["placement_state"]))
    # what the stream adds to the device socket (ADR-1776 section 4): the check of an end when it opens, in a worker
    # thread of the socket (`agent_hub.stream.service._admit_run_end`), and the count of a ticket's failed attempts
    # behind a poll - each single one timed with its statements at this volume
    _directly(hub, figures, answers, placed)

    for answer in placed:  # the measured attempts end (unmeasured): their grants leave the devices
        caller.post(CANCEL, json={"placement_id": answer["placement_id"], "reason": "operation_ended"})
    # the reports: the target signs them, so the attempts go to the scene's two devices (the copies of the estate hold
    # no keys of the test) - one attempt at a time, each measured through accepted, alive, started and ended
    reporter = world.device()  # an enrolled device with its keys, a target of this phase
    world.join(scene.draft, reporter, wgs={desk.wg: "device"})
    desk.online(reporter, ROOMY)
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_PLATFORM + " WHERE id = %s", (reporter.id,))
        connection.execute(
            "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id <> ALL(%s::uuid[])",
            ([scene.device.id, reporter.id],),
        )
    devices = {reporter.id: reporter, scene.device.id: scene.device}
    events: tuple[tuple[str, dict[str, str]], ...] = (
        ("accepted", {}),
        ("alive", {}),
        ("started", {"token": "a" * 32}),
        ("ended", {"outcome": "passed"}),
    )
    for event, _extra in events:
        figures[f"run report {event}"], answers[f"run report {event}"] = [], []
    for index in range(TRIES):
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        answer = poll(mains[4 * TRIES + index], 5000 + index)
        assert answer["state"] == "placed", answer
        target = fleet.client(devices[answer["device_id"]])
        for event, extra in events:
            before = len(hub_time.seconds)
            response = target.post(REPORT, json={"placement_id": answer["placement_id"], "event": event, **extra})
            assert response.status_code == 200, response.text
            assert len(hub_time.seconds) == before + 1
            figures[f"run report {event}"].append(hub_time.seconds[-1])
            answers[f"run report {event}"].append(str(response.json()["state"]))
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_PLATFORM)

    # the desired state of the caller (121 sessions of its own, the section `run_placements` among every other one)
    # and of the target that took the attempts of the report phase
    at_hub("device state, caller", lambda _index: str(caller.get("/v1/device/state").status_code))
    reporter_client = fleet.client(reporter)
    at_hub("device state, target", lambda _index: str(reporter_client.get("/v1/device/state").status_code))

    cancelled: list[dict[str, Any]] = []
    at_hub(
        "run cancel",
        lambda index: str(
            caller.post(
                CANCEL, json={"placement_id": cancelled[index]["placement_id"], "reason": "operation_ended"}
            ).json()["state"]
        ),
        lambda index: cancelled.append(poll(mains[TRIES + index], 2000 + index)),
    )

    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.session s SET release_target = b.device, release_requested_at = %s, release_closed_at = NULL,"
            " release_need_mib = 2000000, release_cut = false FROM unnest(%s::uuid[], %s::uuid[]) AS b(id, device)"
            " WHERE s.id = b.id",
            (hub.clock(), [row[0] for row in BOOKED], [row[1] for row in BOOKED]),
        )
    at_hub(
        "run admission, every target booked full",
        lambda index: str(poll(mains[2 * TRIES + index], 3000 + index).get("reason")),
    )
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    at_hub(
        "run admission, ineligible",
        lambda index: str(poll(mains[3 * TRIES + index], 4000 + index).get("reason")),
    )
    assert set(answers["run admission, ineligible"]) == {"ineligible"}, answers
