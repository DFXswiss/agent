"""U-HUB-capacity (timing, rule E-87, ADR-1191 sections 2 and 6): the calls of placed runs (rule E-92, ADR-1776),
measured each single call at a volume like production's; every call answers within the maximum, and every statement
stays within the maximum (the `statement_budget` plugin fails a test on any slower statement).

The estate is the one of `test_work_start_timing` (`DEVICES` devices of the scene's organization, all assigned to its
workgroup, online and with a fresh load score, `TASKS` tasks, `SESSIONS` ended and `RESTING` resting main sessions,
`CLOSED` closed and `WAITING` open tickets in `hub.work_start`), every device a certified platform device of the class
sold that announced `run.placed`, and `MAINS` idle main sessions on the scene's device, each with a `test.run` of its
own.

Measured, `TRIES` calls each, at the hub (`HubTime`). No request judges a ticket (V23): the hub's worker does after the
answer and the next poll tells it, so an admission below is these two requests and its figure the slower one
(`told.Told`):

- `run admission, placed`: a new run ticket judged in full - the operation verified, every device of the workgroup
  ranked, the bookings of all of them read at once - and placed on the least occupied device;
- `run poll, live attempt`: the poll of a ticket whose attempt lives;
- `run report accepted`, `run report alive`, `run report started`, `run report ended`, `run report ended, repeated`:
  the target's reports (each locks the ticket and then the attempt; the repeated end reads the time its result stays
  open);
- `run report alive, meeting a poll`: the target's report while the source's poll of the same ticket runs;
- `run cancel`: the source's cancel of a live attempt;
- `run report refused`, `run close, live attempt`, `run poll, closed ticket`: the paths that end an attempt before
  its start (`_ending`);
- `run admission, every target booked full`: every other device books a move that leaves it no room, so every one is
  weighed with its bookings (no cut after `starts.WEIGHED`) and the ticket waits `busy`;
- the model access of a placed run (ADR-2970, `_model_access`), with an ask, a key and a grant for every attempt of the
  estate: `run admission with model access` (the ask judged and bound), `run report alive, new key`, `run report alive,
  granted` (the ciphertext read), `run grant stored`, `100 run grants stored` (the most one call takes), `20 run usage
  items pushed` and `device state, executor` (the list of runs at its bound of 100);
- `run admission, ineligible`: no device announced `run.placed`; the ticket waits `ineligible`;
- `run poll during a rollout` (PR 3021): the same tickets judged again while a release request holds the caller closed;
- `device state, caller` and `device state, target`: `GET /v1/device/state` with the section `run_placements`;
- `occupancy counted, before` and `occupancy counted, after`: the work units of every device of the workgroup
  (`agent_hub.scheduler.occupancy.counts` under the placement lock, which every placement path reads), once with the
  statement of the base without the branch of running placed runs and once with it.

The estate also holds `RUNNING` running and `ENDED` ended attempts of earlier placed runs, so every call above runs
with them.
"""

from __future__ import annotations

import base64
import threading
import time
import uuid
from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto import central as central_crypto
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import record_features
from agent_hub.features import PLACED_TEST_RUNS, WORK_VM_ONE_CORE_ALL
from agent_hub.runplace import jobs, store
from agent_hub.runplace import stream as runstream
from agent_hub.scheduler import occupancy
from tests.platform import feature_switches
from tests.platform.hub import statement_budget
from tests.platform.hub.capacity.test_work_start_timing import (
    _CLOSED,
    _ROLLOUT,
    _WAITING,
    BOUND,
    CLOSED,
    ROOMY,
    WAITING,
    _estate,
    _mains,
)
from tests.platform.hub.capacity.told import Told
from tests.platform.hub.conftest import HubDatabase, root_private_key
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, HubTime
from tests.platform.hub.tasks.support import Desk

PATH = "/v1/device/work-start"
REPORT = "/v1/device/run-placements/report"
CANCEL = "/v1/device/run-placements/cancel"
RUN_GRANTS = "/v1/device/run-relay-grants"
TRIES = 20
POLL_HOLD = 0.021
"""How long a poll's transaction holds a ticket's row while a report waits for it (`_meeting`): the slowest placing
poll measured here, 20.7 ms."""
RUNNING = 600
"""Running placed runs added for the occupancy (two per device of the estate)."""
ENDED = 200_000
"""Ended attempts added for the occupancy (the history a production hub keeps, E-66)."""
_OFF = feature_switches.without(WORK_VM_ONE_CORE_ALL, PLACED_TEST_RUNS)
"""The hub's switches with `placed_test_runs` off, for the job of a switched-off hub."""
_BRANCH = (
    " UNION ALL SELECT p.target FROM hub.run_placement p WHERE p.target = ANY(%(devices)s::uuid[])"
    " AND p.state IN ('accepted', 'running') AND p.expires_at > transaction_timestamp()"
)
"""The branch of `occupancy.COUNTS` that counts accepted and running placed runs; the statement without it is the
base's."""
_ATTEMPTS = """
WITH d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device),
  w AS (SELECT w.seq, w.session_id, s.task_id, row_number() OVER (ORDER BY w.seq) AS i
        FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id
        WHERE w.closed_at IS NOT NULL ORDER BY w.seq LIMIT %(count)s),
  m AS (SELECT w.*, md5('placement' || w.i) AS p, md5('operation' || w.i) AS o FROM w)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, start_nonce, outcome, created_at, expires_at, accepted_at, started_at, ended_at)
SELECT (substr(p, 1, 8) || '-' || substr(p, 9, 4) || '-7' || substr(p, 14, 3) || '-8' || substr(p, 18, 3) || '-'
    || substr(p, 21, 12))::uuid, w.seq,
  (substr(o, 1, 8) || '-' || substr(o, 9, 4) || '-7' || substr(o, 14, 3) || '-8' || substr(o, 18, 3) || '-'
    || substr(o, 21, 12))::uuid, w.session_id, w.task_id, %(caller)s, d.a[1 + w.i %% cardinality(d.a)], 2, 4096, 20480,
  CASE WHEN w.i <= %(running)s THEN 'running' ELSE 'ended' END, md5(w.i::text),
  CASE WHEN w.i <= %(running)s THEN NULL ELSE 'passed' END,
  %(now)s - interval '1 hour', transaction_timestamp() + interval '1 hour', %(now)s - interval '50 minutes',
  %(now)s - interval '50 minutes', CASE WHEN w.i <= %(running)s THEN NULL ELSE %(now)s - interval '10 minutes' END
FROM m w, d
"""
"""`ENDED + RUNNING` attempts on closed tickets of the estate, the first `RUNNING` running on every device in turn
(their IDs shaped as version 7 from a hash, like every ID of the contracts)."""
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
RELAY: list[Any] = []
"""The central executor of the scene, which issued the grants of the estate, and the running attempts without one."""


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
            connection.execute(_ATTEMPTS, {**values, "count": RUNNING + ENDED, "running": RUNNING})
            connection.execute("ANALYZE hub.work_start, hub.device, hub.operation, hub.run_placement")
        quiet(migrated_db, *SEEDED, "hub.work_start", "hub.operation", "hub.run_placement")
        with hub.pool.connection() as connection:
            booked = connection.execute(_BOOKED_SESSIONS, values).fetchall()
    BOOKED[:] = [(str(row[0]), str(row[1])) for row in booked]
    RELAY[:] = _relay_history(desk, fleet, mains[6 * TRIES : 7 * TRIES])
    quiet(migrated_db, *RELAY_SEEDED)
    return desk, mains, operations


def _relay_history(desk: Desk, fleet: Fleet, mains: list[str]) -> list[Any]:
    """The model access of the estate's attempts and of the sessions `mains` (`_RELAY_HISTORY`), as `RELAY` holds it."""
    hub = desk.hub
    central, _seq = fleet.platform_device()
    certificate = central_crypto.make_certificate(
        root_private_key(), device=central.id, seq=len(fleet.platform.entries) - 1
    )
    assert hub.root.post("/v1/platform/central", json={"certificate": certificate}).status_code == 200
    with statement_budget.fixture_setup("model access"), hub.pool.connection() as connection, connection.transaction():
        record_features(connection, central.id, ["central.relay"])
        waiting = [
            str(row[0])
            for row in connection.execute(
                "SELECT id FROM hub.run_placement WHERE state = 'running' ORDER BY created_at, id LIMIT %s", (OPEN,)
            ).fetchall()
        ]
        values = {
            "models": [MODEL],
            "key": bytes(32),
            "executor": central.id,
            "open": waiting,
            "mains": mains,
            "now": hub.clock(),
            "cause": '{"trigger": "start", "reason": null}',
        }
        for statement in _RELAY_HISTORY:
            connection.execute(statement, values)
    return [central, waiting]


@pytest.mark.timing
@pytest.mark.timeout(1800)
@pytest.mark.usefixtures("work_starts_left")
def test_the_calls_of_placed_runs_answer_within_the_maximum_at_production_volume(
    world: World,
    *,
    fleet: Fleet,
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    migrated_db: HubDatabase,
    central_images: Switched,
) -> None:
    desk, mains, operations = estate
    scene, hub = desk.scene, desk.hub
    with statement_budget.fixture_setup("image builds"):
        central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    values = {"now": hub.clock(), "caller": scene.device.id}
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    caller = Told(fleet.client(scene.device), hub_time)
    figures: dict[str, list[float]] = {}
    answers: dict[str, list[str]] = {}

    def at_hub(name: str, call: Callable[[int], str], prepare: Callable[[int], object] | None = None) -> None:
        figures[name], answers[name] = [], []
        for index in range(TRIES):
            if prepare is not None:
                prepare(index)
            before = len(hub_time.seconds)
            state = call(index)
            assert len(hub_time.seconds) == before + 1, "a measured call leaves exactly one figure"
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
        # a due poll names the rollout, the one that tells the judgement after it is no due one (`_no_target`)
        return {**{name: caller.first[name] for name in ("rollout",) if name in caller.first}, **response.json()}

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
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_job_of_a_switched_off_hub_ends_the_live_runs_in_short_steps_at_production_volume(
    estate: tuple[Desk, list[str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`runplace.switched_off` (`agent_hub.runplace.jobs`) on the estate of the module docstring with the switch off:
    its `RUNNING` running attempts are ended in steps of `jobs.STEP`, each step one transaction timed from its start to
    its end; every step stays within the maximum (a job is no call, ADR-1191 section 3, but it holds the rows it takes
    for its step), and so does every statement (the statement budget). The waiting tickets of the estate, of other
    kinds, stay as they are."""
    desk, _mains, _operations = estate
    hub = desk.hub
    steps: list[float] = []
    real_step = jobs.step

    def timed(connection: Any, now: Any) -> tuple[int, list[UUID], int]:
        started = time.perf_counter()
        try:
            return real_step(connection, now)
        finally:
            steps.append(time.perf_counter() - started)

    monkeypatch.setattr(jobs, "step", timed)
    monkeypatch.setattr(jobs, "PASS_STEPS", RUNNING // jobs.STEP + 2)
    # the open tickets by the partial indexes of the waiting and the granted ones (`work_start_waiting`,
    # `work_start_granted`), never the million closed tickets of the estate
    waiting = (
        "SELECT (SELECT count(*) FROM hub.work_start WHERE closed_at IS NULL AND target IS NULL)"
        " + (SELECT count(*) FROM hub.work_start WHERE closed_at IS NULL AND target IS NOT NULL)"
    )
    with hub.pool.connection() as connection:
        open_before = connection.execute(waiting).fetchone()
    context = SimpleNamespace(pool=hub.pool, clock=hub.clock, config=SimpleNamespace(features=_OFF))
    started = time.perf_counter()
    ended = jobs.switched_off(context)
    whole = time.perf_counter() - started
    with hub.pool.connection() as connection:
        live = connection.execute(
            "SELECT count(*) FROM hub.run_placement WHERE state IN ('placed', 'accepted', 'running')"
        ).fetchone()
        open_after = connection.execute(waiting).fetchone()
    print(
        f"RUN-PLACEMENT switched off job: {ended} ended or closed in {len(steps)} steps, {whole * 1000:.1f} ms in all;"
        f" every step ms {[round(value * 1000, 1) for value in steps]}"
    )
    assert ended == RUNNING
    assert live == (0,)
    assert open_after == open_before
    assert max(steps) < BOUND, steps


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
            count, _last_ended = store.failed_attempts(connection, found.work_start)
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
    events: tuple[tuple[str, str, dict[str, str]], ...] = (
        ("accepted", "accepted", {}),
        ("alive", "alive", {}),
        ("started", "started", {"token": "a" * 32}),
        ("ended", "ended", {"outcome": "passed"}),
        # a target that restarted reports the end again and is answered the time its result stays open
        ("ended, repeated", "ended", {"outcome": "passed"}),
    )
    for name, _event, _extra in events:
        figures[f"run report {name}"], answers[f"run report {name}"] = [], []
    for index in range(TRIES):
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        answer = poll(mains[4 * TRIES + index], 5000 + index)
        assert answer["state"] == "placed", answer
        target = fleet.client(devices[answer["device_id"]])
        for name, event, extra in events:
            before = len(hub_time.seconds)
            response = target.post(REPORT, json={"placement_id": answer["placement_id"], "event": event, **extra})
            assert response.status_code == 200, response.text
            assert len(hub_time.seconds) == before + 1
            figures[f"run report {name}"].append(hub_time.seconds[-1])
            answers[f"run report {name}"].append(str(response.json()["state"]))
    _meeting(desk, fleet=fleet, devices=devices, figures=figures, answers=answers, mains=mains, poll=poll)
    _gone_reports(
        desk,
        fleet=fleet,
        hub_time=hub_time,
        devices=devices,
        figures=figures,
        answers=answers,
        mains=mains,
        operations=operations,
        poll=poll,
    )
    _ending(
        desk,
        fleet=fleet,
        caller=caller,
        hub_time=hub_time,
        devices=devices,
        figures=figures,
        answers=answers,
        mains=mains,
        operations=operations,
        poll=poll,
    )
    _model_access(
        desk,
        fleet=fleet,
        caller=caller,
        hub_time=hub_time,
        devices=devices,
        figures=figures,
        answers=answers,
        mains=mains,
        operations=operations,
    )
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
    _no_target(desk, answers=answers, mains=mains, poll=poll, at_hub=at_hub)
    _occupancy(desk, figures=figures, answers=answers)


def _no_target(
    desk: Desk,
    *,
    answers: dict[str, list[str]],
    mains: list[str],
    poll: Callable[[str, int], dict[str, Any]],
    at_hub: Callable[..., None],
) -> None:
    """No device takes a placed run: the tickets wait, and are judged again during a rollout of the caller."""
    scene, hub = desk.scene, desk.hub
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    at_hub(
        "run admission, ineligible",
        lambda index: str(poll(mains[3 * TRIES + index], 4000 + index).get("reason")),
    )
    assert set(answers["run admission, ineligible"]) == {"ineligible"}, answers
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(_ROLLOUT, {"now": hub.clock(), "caller": scene.device.id})
    hub.clock.advance(4)  # every ticket is due again
    at_hub(
        "run poll during a rollout",
        lambda index: str(poll(mains[3 * TRIES + index], 4000 + index).get("rollout")),
    )
    assert set(answers["run poll during a rollout"]) == {"True"}, answers


_GONE = {
    # each reason of `store.source_gone`: what makes the source gone, read before (the value to set back) and set back
    "operation": (
        "SELECT state FROM hub.operation WHERE id = %(op)s",
        "UPDATE hub.operation SET state = 'succeeded' WHERE id = %(op)s",
        "UPDATE hub.operation SET state = %(was)s WHERE id = %(op)s",
    ),
    "session": (
        "SELECT state FROM hub.session WHERE id = %(session)s",
        "UPDATE hub.session SET state = 'stopping' WHERE id = %(session)s",
        "UPDATE hub.session SET state = %(was)s WHERE id = %(session)s",
    ),
    "task": (
        "SELECT t.state FROM hub.task t JOIN hub.session s ON s.task_id = t.id WHERE s.id = %(session)s",
        "UPDATE hub.task SET state = 'closed', closed_at = %(now)s"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %(session)s)",
        "UPDATE hub.task SET state = %(was)s, closed_at = NULL"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %(session)s)",
    ),
    "grant": (
        "SELECT 1",
        "UPDATE hub.work_start SET expires_at = %(now)s - interval '1 second'"
        " WHERE seq = (SELECT work_start FROM hub.run_placement WHERE id = %(placement)s)",
        "SELECT %(was)s",
    ),
}
"""The four ways a source is gone (`agent_hub.runplace.store.source_gone`) as the test makes and undoes them."""


def _gone_reports(
    desk: Desk,
    *,
    fleet: Fleet,
    hub_time: HubTime,
    devices: dict[str, Any],
    figures: dict[str, list[float]],
    answers: dict[str, list[str]],
    mains: list[str],
    operations: dict[str, str],
    poll: Callable[[str, int], dict[str, Any]],
) -> None:
    """`run report, source gone`: a report of the target that finds its source gone and ends the attempt (`_gone`: the
    attempt's end and its ticket's write), measured whole at the hub `TRIES` times, the four reasons in turn - an ended
    operation, a session out of its live states, a closed task, a lapsed grant. The admission's
    sessions take part again under new tickets; the test makes each reason and sets it back, unmeasured."""
    hub = desk.hub
    name = "run report, source gone"
    figures[name], answers[name] = [], []
    kinds = tuple(_GONE)
    for index in range(TRIES):
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        main = mains[index]
        answer = poll(main, 7000 + index)
        assert answer["state"] == "placed", answer
        target = fleet.client(devices[answer["device_id"]])
        pid = answer["placement_id"]
        target.post(REPORT, json={"placement_id": pid, "event": "accepted"})
        read, make, undo = _GONE[kinds[index % len(kinds)]]
        params: dict[str, Any] = {"session": main, "op": operations[main], "now": hub.clock(), "placement": pid}
        with hub.pool.connection() as connection, connection.transaction():
            was = connection.execute(read, params).fetchone()
            assert was is not None
            connection.execute(make, params)
        before = len(hub_time.seconds)
        response = target.post(REPORT, json={"placement_id": pid, "event": "alive"})
        assert response.status_code == 200, response.text
        assert len(hub_time.seconds) == before + 1
        figures[name].append(hub_time.seconds[-1])
        answers[name].append(str(response.json()["state"]))
        with hub.pool.connection() as connection, connection.transaction():
            connection.execute(undo, {**params, "was": was[0]})
    assert set(answers[name]) == {"cancelled"}, answers[name]


def _ending(
    desk: Desk,
    *,
    fleet: Fleet,
    caller: Any,
    hub_time: HubTime,
    devices: dict[str, Any],
    figures: dict[str, list[float]],
    answers: dict[str, list[str]],
    mains: list[str],
    operations: dict[str, str],
    poll: Callable[[str, int], dict[str, Any]],
) -> None:
    """The paths that end an attempt before its start, each measured whole at the hub `TRIES` times (Review 2 of
    #1776): `run report refused` (the attempt's end and its ticket's grant given back, `store._refused`), `run close,
    live attempt` (the source closes its ticket and ends the live attempt with it, `starts._close`) and `run poll,
    closed ticket` (the poll of that closed ticket, answered by the attempt's end, `starts._placed_run`). The
    admission's sessions take part again under new tickets; a refused ticket is closed afterwards, unmeasured, so it
    holds no later ticket of its session back."""
    hub = desk.hub
    names = ("run report refused", "run close, live attempt", "run poll, closed ticket")
    for name in names:
        figures[name], answers[name] = [], []

    def measured(name: str, client: Any, path: str, body: dict[str, Any]) -> Any:
        before = len(hub_time.seconds)
        response = client.post(path, json=body)
        assert response.status_code == 200, response.text
        assert len(hub_time.seconds) == before + 1
        figures[name].append(hub_time.seconds[-1])
        found = response.json()
        answers[name].append(str(found.get("placement_state") or found.get("state")))
        return found

    def ticket_body(main: str, ticket: int, action: str) -> dict[str, Any]:
        return {
            "session_id": main,
            "ticket": f"{ticket:016x}",
            "cpus": 2,
            "kind": "run",
            "action": action,
            "operation_id": operations[main],
            "declared": None,
        }

    for index in range(TRIES):
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        main = mains[index]
        answer = poll(main, 8000 + index)
        assert answer["state"] == "placed", answer
        target = fleet.client(devices[answer["device_id"]])
        body = {"placement_id": answer["placement_id"], "event": "refused", "reason": "disk"}
        measured("run report refused", target, REPORT, body)
        caller.post(PATH, json=ticket_body(main, 8000 + index, "close"))
        hub.clock.advance(4)
        for device in devices.values():
            desk.online(device, ROOMY)
        answer = poll(main, 9000 + index)
        assert answer["state"] == "placed", answer
        measured("run close, live attempt", caller, PATH, ticket_body(main, 9000 + index, "close"))
        measured("run poll, closed ticket", caller, PATH, ticket_body(main, 9000 + index, "poll"))
    assert set(answers["run report refused"]) == {"refused"}, answers["run report refused"]


def _meeting(
    desk: Desk,
    *,
    fleet: Fleet,
    devices: dict[str, Any],
    figures: dict[str, list[float]],
    answers: dict[str, list[str]],
    mains: list[str],
    poll: Callable[[str, int], dict[str, Any]],
) -> None:
    """`run report alive, meeting a poll`: the target's report while a poll of the same ticket holds the ticket's row.
    The hold is made certain: a transaction of its own locks the row as the poll does (`starts._dispatch_run`) for
    `POLL_HOLD`, the slowest placing poll measured above, while the report runs (`_held_report`); the report must wait
    for it (its time at the hub is at least the hold) and is measured whole at the hub, by its path, `TRIES` times."""
    hub = desk.hub
    name = "run report alive, meeting a poll"
    figures[name], answers[name] = [], []
    timed: list[tuple[str, float]] = []
    inner = hub.app.middleware_stack

    async def by_path(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return
        begun = time.perf_counter()

        async def timed_send(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                timed.append((str(scope["path"]), time.perf_counter() - begun))

        await inner(scope, receive, timed_send)

    hub.app.middleware_stack = by_path
    try:
        for index in range(TRIES):
            hub.clock.advance(4)
            for device in devices.values():
                desk.online(device, ROOMY)
            main, ticket = mains[5 * TRIES + index], 6000 + index
            answer = poll(main, ticket)
            assert answer["state"] == "placed", answer
            target = fleet.client(devices[answer["device_id"]])
            target.post(REPORT, json={"placement_id": answer["placement_id"], "event": "accepted"})
            timed.clear()
            responses = _held_report(hub, target, answer["placement_id"])
            seconds = [found for path, found in timed if path == REPORT][-1]
            assert seconds >= POLL_HOLD, seconds  # the report waited for the held row
            figures[name].append(seconds)
            answers[name].append(str(responses[0].json()["state"]))
            # the attempt ends (unmeasured), so its grant leaves the device for the next pass
            source = fleet.client(desk.scene.device)
            source.post(CANCEL, json={"placement_id": answer["placement_id"], "reason": "operation_ended"})
    finally:
        hub.app.middleware_stack = inner


def _held_report(hub: Any, target: Any, placement: str) -> list[Any]:
    """The report `alive` of `placement` sent while a transaction of its own holds the attempt's ticket row as a poll
    does: the row is released only `POLL_HOLD` after the report is seen waiting for it (a lock not granted in
    `pg_locks`). The one answer of the report, checked."""
    responses: list[Any] = []
    body = {"placement_id": placement, "event": "alive"}
    reporter = threading.Thread(target=lambda: responses.append(target.post(REPORT, json=body)))
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "SELECT 1 FROM hub.work_start WHERE seq = (SELECT work_start FROM hub.run_placement WHERE id = %s)"
            " FOR UPDATE",
            (placement,),
        )
        reporter.start()
        with hub.pool.connection() as watch:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                # a lock another backend waits for (the report's row lock on the held ticket; `pg_locks` shows every
                # role's locks, where `pg_stat_activity` hides another role's statement)
                row = watch.execute("SELECT count(*) FROM pg_locks WHERE NOT granted").fetchone()
                if row is not None and int(row[0]) >= 1:
                    break
                time.sleep(0.001)
            else:
                raise AssertionError("the report never waited for the held ticket row")
        time.sleep(POLL_HOLD)  # the poll's transaction holds the row this much longer
    reporter.join(30)
    assert not reporter.is_alive()
    assert len(responses) == 1
    assert responses[0].status_code == 200, responses[0].text
    return responses


_RELAY_HISTORY = (
    "INSERT INTO hub.run_relay_ask (operation_id, session_id, models, max_tokens, created_at)"
    " SELECT operation_id, session_id, %(models)s, 1000000, created_at FROM hub.run_placement ON CONFLICT DO NOTHING",
    "INSERT INTO hub.run_relay_key (placement_id, session_id, run_key, reported_at)"
    " SELECT id, session_id, %(key)s, created_at FROM hub.run_placement",
    "INSERT INTO hub.run_relay_grant (placement_id, grant_id, session_id, executor_id, sealed, created_at)"
    " SELECT id, overlay(gen_random_uuid()::text PLACING '7' FROM 15 FOR 1)::uuid, session_id, %(executor)s,"
    " decode(repeat('ab', 400), 'hex'), created_at"
    " FROM hub.run_placement WHERE id <> ALL(%(open)s::uuid[])",
    "INSERT INTO hub.session_access (session_id, seq, kind, source, cause, applied, decided_at)"
    " SELECT DISTINCT session_id, 1, 'subscription', 'own', %(cause)s::jsonb, true, %(now)s FROM hub.run_placement"
    " WHERE state = 'running' ON CONFLICT (session_id) DO NOTHING",
    "INSERT INTO hub.session_access (session_id, seq, kind, source, cause, applied, decided_at)"
    " SELECT id, 1, 'subscription', 'own', %(cause)s::jsonb, true, %(now)s FROM unnest(%(mains)s::uuid[]) AS m(id)"
    " ON CONFLICT (session_id) DO UPDATE SET kind = 'subscription', source = 'own', key = NULL,"
    " cause = EXCLUDED.cause",
    "UPDATE hub.session SET bound_family = 'claude', bound_model_id = NULL, model_access = 'subscription'"
    " WHERE id = ANY(%(mains)s::uuid[]) OR id IN (SELECT session_id FROM hub.run_placement WHERE state = 'running')",
    "ANALYZE hub.run_relay_ask, hub.run_relay_key, hub.run_relay_grant, hub.session_access, hub.run_placement",
)
"""The model access of every attempt of the estate (ADR-2970): an ask, a key and a grant each - but for the running
attempts `open`, which wait for theirs - and the access of the sessions concerned."""
RELAY_SEEDED = (
    "hub.run_relay_ask",
    "hub.run_relay_key",
    "hub.run_relay_grant",
    "hub.run_placement",
    "hub.session_access",
    "hub.session",
)
"""The tables `_RELAY_HISTORY` works on: the ones it fills, and the ones whose rows its foreign keys lock or it updates.
Without the latter the server works those locks off next to the measured calls (`tests/platform/hub/quiet.py`)."""
OPEN = 200
"""The running attempts of the estate without a grant: two calls of the 100 grants one call may carry."""
MODEL = "claude-haiku-4-5"


def _model_access(
    desk: Desk,
    *,
    fleet: Fleet,
    caller: Any,
    hub_time: HubTime,
    devices: dict[str, Any],
    figures: dict[str, list[float]],
    answers: dict[str, list[str]],
    mains: list[str],
    operations: dict[str, str],
) -> None:
    """The calls of a run's model access (module docstring), each measured whole at the hub."""
    hub = desk.hub
    central, waiting = RELAY
    key = base64.urlsafe_b64encode(bytes(32)).rstrip(b"=").decode()
    sealed = base64.urlsafe_b64encode(b"\xab" * 400).rstrip(b"=").decode()
    own = mains[6 * TRIES : 7 * TRIES]
    executor = fleet.client(central)

    def measured(name: str, send: Callable[[], Any], say: Callable[[Any], object]) -> Any:
        before = len(hub_time.seconds)
        response = send()
        assert response.status_code == 200, response.text
        assert len(hub_time.seconds) == before + 1
        found = response.json()
        figures.setdefault(name, []).append(hub_time.seconds[-1])
        answers.setdefault(name, []).append(str(say(found)))
        return found

    def grant(placement: str) -> dict[str, str]:
        return {"placement_id": placement, "grant_id": _uuid7(), "run_key": key, "sealed": sealed}

    for index, main in enumerate(own):
        hub.clock.advance(4)
        for device in (*devices.values(), central):
            desk.online(device, ROOMY)
        ticket = {
            "session_id": main,
            "ticket": f"{9500 + index:016x}",
            "cpus": 2,
            "kind": "run",
            "action": "poll",
            "operation_id": operations[main],
            "declared": None,
            "model": {"models": [MODEL], "max_tokens": 1_000_000},
        }
        answer = measured(
            "run admission with model access", partial(caller.post, PATH, json=ticket), lambda found: found["state"]
        )
        assert answer["state"] == "placed", answer
        placement = answer["placement_id"]
        target = fleet.client(devices[answer["device_id"]])
        target.post(REPORT, json={"placement_id": placement, "event": "accepted"})
        alive = partial(target.post, REPORT, json={"placement_id": placement, "event": "alive", "run_key": key})
        measured("run report alive, new key", alive, lambda found: found["relay"]["state"])
        post = partial(executor.post, RUN_GRANTS, json={"items": [grant(placement)]})
        measured("run grant stored", post, lambda found: len(found["stored"]))
        measured("run report alive, granted", alive, lambda found: found["relay"]["state"])
        items = [
            {
                "origin_seq": index * TRIES + count + 1,
                "item_kind": "run_usage",
                "body": {
                    "placement_id": placement,
                    "model": MODEL,
                    "delta": {
                        "requests": 1,
                        "input_tokens": 100,
                        "output_tokens": 20,
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                        "thinking_tokens": 0,
                        "cost_micro_usd": 50,
                    },
                    "cost_basis": "subscription_equivalent",
                    "access_origin": "own",
                    "at": format_time(hub.clock()),
                },
            }
            for count in range(TRIES)
        ]
        measured(
            "20 run usage items pushed",
            partial(executor.post, "/v1/device/outbox", json={"items": items}),
            lambda found: {result["status"] for result in found["results"]},
        )
        measured(
            "device state, executor",
            partial(executor.get, "/v1/device/state"),
            lambda found: len(found["central"]["relay"]["runs"]),
        )
        caller.post(CANCEL, json={"placement_id": placement, "reason": "operation_ended"})
    for first in range(0, OPEN, 100):
        grants = [grant(found) for found in waiting[first : first + 100]]
        measured(
            "100 run grants stored",
            partial(executor.post, RUN_GRANTS, json={"items": grants}),
            lambda found: len(found["stored"]),
        )
    assert set(answers["run report alive, new key"]) == {"waiting"}, answers
    assert set(answers["run report alive, granted"]) == {"granted"}, answers
    assert set(answers["run grant stored"]) == {"1"}, answers
    assert answers["100 run grants stored"] == ["100", "100"], answers
    assert set(answers["20 run usage items pushed"]) == {"{'ok'}"}, answers
    assert set(answers["device state, executor"]) == {"100"}, answers
    # the devices of the later phases are those of the earlier ones: the executor takes no part in them
    desk.offline(central)


def _occupancy(desk: Desk, *, figures: dict[str, list[float]], answers: dict[str, list[str]]) -> None:
    """The changed statement of the occupancy (`occupancy.COUNTS`), before and after, at this volume with the running
    and ended attempts of the estate (ADR-1191: a changed statement shows its figures before and after), each single
    one with the placement lock in a transaction of its own."""
    hub = desk.hub
    with hub.pool.connection() as connection:
        devices = [str(row[0]) for row in connection.execute("SELECT id FROM hub.device").fetchall()]
    assert occupancy.COUNTS.count(_BRANCH) == 1
    for name, statement in (
        ("occupancy counted, before", occupancy.COUNTS.replace(_BRANCH, "")),
        ("occupancy counted, after", occupancy.COUNTS),
    ):
        figures[name], answers[name] = [], []
        for _ in range(TRIES):
            started = time.perf_counter()
            with hub.pool.connection() as connection, connection.transaction():
                occupancy.lock(connection)
                rows = connection.execute(statement, {"devices": devices, "incoming": True}).fetchall()
            figures[name].append(time.perf_counter() - started)
            answers[name].append(str(sum(int(row[1]) for row in rows)))
    # every running attempt counts once more after the change
    assert int(answers["occupancy counted, after"][0]) - int(answers["occupancy counted, before"][0]) == RUNNING
