"""ML-20 (timing, rule E-87, ADR-1191 sections 2 and 6): every route of `agent_hub.ciplace`, every step of its job
`ciplace.place` and the statements ML-20 adds or changes, each single call measured at a volume above production's;
every one answers within the maximum.

The estate is the one of `tests/platform/hub/capacity/test_work_start_timing.py` (`DEVICES` devices of the scene's
organization, all assigned to its workgroup, online, with room and a fresh load score, `TASKS` tasks, `SESSIONS` ended
and `RESTING` resting main sessions), every device announcing `ci.placed_check`, plus `HISTORY` ended placements (the
hub keeps every one, E-66), `OPEN_PER_DEVICE` open placements on every device and the million audit rows of the central
builds' timing test (each write route appends its generic audit row to that chain). The caller, the scene's device, and
the copies of the estate have no free RAM for a check, so every placement reads every device of the workgroup and its
occupancy and places the check on one of the two devices with room, the scene's other device and one more, which report
as themselves.

Measured, `TRIES` calls each, at the hub (ADR-1191 section 2, `HubTime`; the time at the client holds the harness's
contract check and is printed only):

- `room`: whether a device has room (the candidates of the workgroup, read without the placement lock);
- `place`: a new check's request stored (`requested`, its own row only);
- `place, repeated`: the same ticket again (its row, nothing written);
- `poll`: the state of a placement (a read);
- `report running`, `report ended`: the target's reports;
- `report refused`: the target refused the VM (its row `requested` again);
- `report gone`: a claimed check whose result its target cannot seal (its row `gone` `unsealed`, Review 2 pass 2);
- `cancel`: the controller cancels a placed check;
- `cancel, by ticket`, `cancel, unknown ticket`: a source settles a request whose answer was lost (`store.withdraw`);
- `poll, lost targets`: `POLL_MAX` placements of one device that went offline an hour ago (`_lost`), read only.

The job, each step on its own (`jobs.step`, one transaction: the placement lock, the row lock, the candidates,
their occupancy and the open placements) and each round's read of the due rows (`store.due`): `job place` (the
`TRIES` new requests), `job refused` (the refused ones placed anew) and `job lost targets` (one round over the lost
device's placements: the running ones `vm_lost`, the placed ones placed anew), and the end path without the
placement lock (`job unplaced`: `TRIES` new requests ended `gone` `unplaced` by the step that places nothing, as the job
does with a request past `store.UNPLACED_AFTER` whose lock stayed held, and with every request while the switch is off;
Review 2 defects 1 and 3).

Every device has a stored free figure (`FIGURES`). The calls that read the candidates run with the switch
`placement_free_figure` (ML-22) in both states (`STATES`, the figures named `[off]` and `[on]`): `room` in each, the
first `job place` in the first, and the second `job place`, `job refused` and `job lost targets` in the second. On, the
candidates' statement also reads the figure and the placed sessions' work VMs, and the order goes by the figure.

The statements: `store.device_orders` of a device (`ci_placements` of its desired state) and the occupancy of every
device (`occupancy.counts`, which counts the open placements since ML-20), each read by its index.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.ciplace import jobs, store
from agent_hub.http import maximum
from agent_hub.scheduler import load, occupancy
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_work_start_timing import ROOMY, _estate
from tests.platform.hub.centralbuilds.test_routes_timing import AUDIT_ROWS, SEED_AUDIT
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.images.occupancy_switch import Switched
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import SEEDED, HubTime
from tests.platform.hub.seeding import seeding
from tests.platform.hub.tasks.support import Desk

BASE = "/v1/device/ci-placements"
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
HISTORY = 300_000
"""Ended placements: the hub keeps every one (E-66); far more than months of checks of the fleet."""
OPEN_PER_DEVICE = 2
FULL = {**ROOMY, "memory_free_mib": 1000}
ORDER = "o" * 2048
RESULT = "r" * 12000
_HISTORY = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device)
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, reason, result_sealed, created_at, placed_at, started_at, ended_at)
SELECT gen_random_uuid(), d.a[1 + i %% cardinality(d.a)], lpad(to_hex(i), 32, '0'), s.a[1 + i %% cardinality(s.a)],
  %(wg)s, 1, 2, 4096, repeat('o', 2048), d.a[1 + (i * 7) %% cardinality(d.a)], 'ended', NULL, repeat('r', 4096),
  %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day', %(now)s - interval '1 day'
FROM s, d, generate_series(1, %(count)s) i
"""
_OPEN = """
WITH s AS (SELECT array_agg(id) AS a FROM hub.session WHERE state = 'stopped'),
  d AS (SELECT array_agg(id ORDER BY id) AS a FROM hub.device WHERE id <> %(caller)s)
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, created_at, placed_at, started_at)
SELECT gen_random_uuid(), %(caller)s, 'f' || lpad(to_hex(i), 31, '0'), s.a[1 + i %% cardinality(s.a)], %(wg)s, 1, 2,
  4096, repeat('o', 2048), d.a[1 + i %% cardinality(d.a)], CASE WHEN i %% 2 = 0 THEN 'placed' ELSE 'running' END,
  %(now)s, %(now)s, CASE WHEN i %% 2 = 0 THEN NULL ELSE %(now)s + interval '1 second' END
FROM s, d, generate_series(1, %(count)s * cardinality(d.a)) i
"""
"""The open placements of every other device: half placed, half running, each running one claimed (`started_at`, as
`store.report` writes it) after its device's capacity sample, so the room rule counts every one of them."""
FIGURES = "UPDATE hub.device SET free_milli = mod(abs(hashtext(id::text)), 1000), free_binding = 'disk'"
"""Every device a stored free figure (ML-22), so with the switch `placement_free_figure` on the candidates' statement
reads it and the order goes by it (`core.free_ordered`); with the switch off nothing reads it."""
STATES = ("off", "on")
"""The switch `placement_free_figure` (ML-22): `room` and the job's placing read the candidates in both states."""


def _mains(desk: Desk) -> list[str]:
    """`TRIES` working main sessions on the scene's device, each with a registered pull-request link."""
    scene = desk.scene
    desk.online(scene.device, ROOMY)
    desk.offline(scene.other_device)
    found = []
    for _ in range(TRIES):
        task, session = desk.started()
        desk.walk(session, "vm_assigning", "prompt_delivering", "working")
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, %s)",
            desk.wg,
            "tag-" + session,
            task,
            session,
            desk.hub.clock(),
        )
        found.append(session)
    return found


def _seeded(desk: Desk, fleet: Fleet, migrated_db: HubDatabase) -> tuple[list[str], dict[str, Any]]:
    """The volume of the module docstring, quieted; the main sessions and the two devices with room by their IDs."""
    hub = desk.hub
    mains = _mains(desk)
    _estate(desk, mains[-1])
    extra = Moves(desk, fleet).device(ROOMY)
    roomy = {desk.scene.other_device.id: desk.scene.other_device, extra.id: extra}
    values = {"now": hub.clock(), "caller": desk.scene.device.id, "wg": desk.wg}
    with seeding(hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(
            "UPDATE hub.device SET features = array_append(array_remove(features, %s), %s)", (store.FEATURE,) * 2
        )
        connection.execute(_HISTORY, {**values, "count": HISTORY})
        connection.execute(_OPEN, {**values, "count": OPEN_PER_DEVICE})
        connection.execute(
            "UPDATE hub.device SET capacity = %s WHERE NOT id = ANY(%s::uuid[])", (Jsonb(FULL), list(roomy))
        )
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, hub.clock()) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at, "count": AUDIT_ROWS})
        connection.execute("ANALYZE hub.ci_placement, hub.device, hub.pr_link, hub.audit")
    for device in roomy.values():
        desk.online(device, ROOMY)
    desk.execute(FIGURES)  # after the reports of the devices with room, which store no figure of their own
    quiet(migrated_db, *SEEDED, "hub.ci_placement", "hub.audit")
    return mains, roomy


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_every_route_of_a_placed_check_answers_within_the_maximum_at_production_volume(  # noqa: PLR0915 - every path in turn
    world: World,
    fleet: Fleet,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    central_images: Switched,
) -> None:
    desk = Desk(org_device_scene(world))
    scene, hub = desk.scene, desk.hub
    mains, roomy = _seeded(desk, fleet, migrated_db)
    central_images.seed(migrated_db)  # ML-05: the run with the switch on counts the live image builds too
    stack = hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    caller = fleet.client(scene.device)
    figures: dict[str, list[float]] = {}
    client: dict[str, list[float]] = {}

    def at_hub(name: str, call: Callable[[int], Any]) -> list[Any]:
        figures[name], client[name], answers = [], [], []
        for index in range(TRIES):
            before = len(hub_time.seconds)
            started = time.perf_counter()
            answers.append(call(index))
            client[name].append(time.perf_counter() - started)
            assert len(hub_time.seconds) == before + 1, "a measured call makes exactly one request"
            figures[name].append(hub_time.seconds[-1])
        return answers

    def post(path: str, body: dict[str, Any], device: Any = None) -> dict[str, Any]:
        response = (caller if device is None else fleet.client(device)).post(BASE + path, json=body)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def placed(index: int, ticket: int) -> dict[str, Any]:
        body = {"session_id": mains[index], "ticket": f"{ticket:032x}", "cpus": 2, "epoch": 1, "order_sealed": ORDER}
        return post("", body)

    def job(name: str) -> int:
        return _job(hub, figures, name)

    def switched(state: str) -> str:
        """The switch `placement_free_figure` as `state` names it; the suffix of the figures."""
        monkeypatch.setitem(load._bound, "placement_free_figure", state == "on")
        return f" [{state}]"

    for state in STATES:
        rooms = at_hub("room" + switched(state), lambda index: post("/room", {"session_id": mains[index], "cpus": 2}))
        assert all(answer == {"room": True} for answer in rooms)
    opening, closing = STATES
    stored = at_hub("place", lambda index: placed(index, 1000 + index))
    assert all(answer["state"] == "requested" and answer["target_id"] is None for answer in stored)
    again = at_hub("place, repeated", lambda index: placed(index, 1000 + index))
    assert again == stored
    assert job("job place" + switched(opening)) == TRIES
    first = [post("/poll", {"ids": [answer["id"]]})["placements"][0] for answer in stored]
    assert all(answer["state"] == "placed" and answer["target_id"] in roomy for answer in first)
    at_hub("poll", lambda index: post("/poll", {"ids": [first[index]["id"]]}))
    targets = {answer["id"]: roomy[answer["target_id"]] for answer in first}
    at_hub(
        "report running",
        lambda index: post("/report", {"id": first[index]["id"], "state": "running"}, targets[first[index]["id"]]),
    )
    ended = at_hub(
        "report ended",
        lambda index: post(
            "/report",
            {"id": first[index]["id"], "state": "ended", "result_sealed": RESULT},
            targets[first[index]["id"]],
        ),
    )
    assert all(answer["state"] == "ended" for answer in ended)
    # the checks the next paths use, placed by the job with the switch in its other state
    requests = [placed(index, 2000 + index)["id"] for index in range(TRIES)]
    assert job("job place" + switched(closing)) == TRIES
    second = post("/poll", {"ids": requests})["placements"]
    refused = at_hub(
        "report refused",
        lambda index: post(
            "/report", {"id": second[index]["id"], "state": "refused"}, roomy[second[index]["target_id"]]
        ),
    )
    assert all(answer["state"] == "requested" for answer in refused)
    assert job("job refused" + switched(closing)) == TRIES
    assert all(item["state"] == "placed" for item in post("/poll", {"ids": requests})["placements"])
    cancelled = at_hub("cancel", lambda index: post("/cancel", {"id": second[index]["id"], "reason": "superseded"}))
    assert all(answer["state"] == "ended" for answer in cancelled)

    def withdrawn(first: int, index: int) -> dict[str, Any]:
        named = {"ticket": f"{first + index:032x}", "session_id": mains[index], "cpus": 2}
        return post("/cancel", {**named, "reason": "stopped"})

    asked, unknown = 10 * HISTORY, 20 * HISTORY  # tickets beyond those of the ended placements
    for index in range(TRIES):
        placed(index, asked + index)
    for name, ticket in (("cancel, by ticket", asked), ("cancel, unknown ticket", unknown)):
        settled = at_hub(name, functools.partial(withdrawn, ticket))
        assert all(answer["state"] == "ended" for answer in settled)
    lost = _lost(hub, desk.wg, scene.device.id, mains, list(roomy))
    polled = at_hub("poll, lost targets", lambda _index: post("/poll", {"ids": lost}))
    assert all(len(answer["placements"]) == store.POLL_MAX for answer in polled)
    assert job("job lost targets" + switched(closing)) == store.DUE_MAX
    after = post("/poll", {"ids": lost})["placements"]
    assert sum(item["state"] == "gone" or item["target_id"] in roomy for item in after) == store.DUE_MAX
    # what that round left on the lost device would fill the next ones, since a round takes lost placements first
    desk.execute(
        "UPDATE hub.ci_placement SET state = 'gone', reason = 'lost', ended_at = %s WHERE id = ANY(%s::uuid[])"
        " AND state IN ('placed', 'running') AND NOT target_id = ANY(%s::uuid[])",
        hub.clock(),
        lost,
        list(roomy),
    )
    # the end path (Review 2 defects 1 and 3): requests the job ends `unplaced` without the placement lock
    waiting = [placed(index, 3000 + index)["id"] for index in range(TRIES)]
    assert _job(hub, figures, "job unplaced", place=False) == TRIES
    ends = post("/poll", {"ids": waiting})["placements"]
    assert all((item["state"], item["reason"]) == ("gone", store.UNPLACED) for item in ends), ends
    # a claimed check whose result its target cannot seal (Review 2 pass 2, defect 1): `gone` ends it `unsealed`
    unsealed = [placed(index, 4000 + index)["id"] for index in range(TRIES)]
    assert job("job place" + switched(closing)) == TRIES
    third = post("/poll", {"ids": unsealed})["placements"]
    for item in third:
        post("/report", {"id": item["id"], "state": "running"}, roomy[item["target_id"]])
    gone = at_hub(
        "report gone",
        lambda index: post("/report", {"id": third[index]["id"], "state": "gone"}, roomy[third[index]["target_id"]]),
    )
    assert all(answer["state"] == "gone" for answer in gone)
    _statements(hub, figures)
    _report(figures, client)
    assert all(max(found) < BOUND for found in figures.values()), figures
    central_images.check()  # switch on: one `IMAGE_BUILDS` per occupancy count; off: none


def _job(hub: Any, figures: dict[str, list[float]], name: str, *, place: bool = True) -> int:
    """One round of the job `ciplace.place`: its read of the due rows (`job due`) and each step (`name`) timed on its
    own; the number of rows it stepped through. `place` false: the steps that place nothing (`store.decide`), each
    request ended `unplaced` at once."""
    online = hub.app.state.hub.config.device_online_seconds
    figures.setdefault("job due", [])
    figures.setdefault(name, [])
    with hub.pool.connection() as connection:
        started = time.perf_counter()
        due = store.due(connection, hub.clock(), online)
        figures["job due"].append(time.perf_counter() - started)
    for item in due:
        started = time.perf_counter()
        until = time.monotonic() + jobs.STEP_RETRY_SECONDS
        told = jobs.step(hub.pool, item.id, hub.clock, online, until, place=place)
        figures[name].append(time.perf_counter() - started)
        assert isinstance(told, list), "a check of a device's controller never waits for room in the queue"
    return len(due)


LOST_RUNNING = 10
"""Of the `POLL_MAX` placements of the lost device, the running ones (the rest are placed); the oldest by ID, so the
job's round over the first `DUE_MAX` of them ends these `vm_lost` and places the next ones anew."""
_LOST = """
INSERT INTO hub.ci_placement (id, source_id, ticket, session_id, wg_id, epoch, cpus, memory_mib, order_sealed,
  target_id, state, created_at, placed_at, started_at)
SELECT ('0e' || lpad(to_hex(i), 6, '0') || '-0000-7000-8000-' || lpad(to_hex(i), 12, '0'))::uuid, %(caller)s,
  'e' || lpad(to_hex(i), 31, '0'), (%(sessions)s::uuid[])[1 + i %% %(count)s],
  %(wg)s, 1, 2, 4096, repeat('o', 2048), %(lost)s, CASE WHEN i <= %(running)s THEN 'running' ELSE 'placed' END,
  %(now)s - interval '2 hours', %(now)s - interval '2 hours',
  CASE WHEN i <= %(running)s THEN %(now)s - interval '2 hours' END
FROM generate_series(1, %(total)s) i
RETURNING id::text
"""


def _lost(hub: Any, wg: str, caller: str, mains: list[str], roomy: list[str]) -> list[str]:
    """`POLL_MAX` placements of the caller on one device of the estate that went offline an hour ago - `LOST_RUNNING`
    running (the job ends each `vm_lost`) and the rest placed (the job places each anew under the placement lock); a
    poll of all of them only reads."""
    with hub.pool.connection() as connection, connection.transaction():
        [(lost,)] = connection.execute(
            "SELECT id::text FROM hub.device WHERE id <> %s AND NOT id = ANY(%s::uuid[]) ORDER BY id LIMIT 1",
            (caller, roomy),
        ).fetchall()
        connection.execute(
            "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
            (hub.clock() - timedelta(hours=1), lost),
        )
        rows = connection.execute(
            _LOST,
            {
                "caller": caller,
                "sessions": mains,
                "count": len(mains),
                "wg": wg,
                "lost": lost,
                "running": LOST_RUNNING,
                "total": store.POLL_MAX,
                "now": hub.clock(),
            },
        ).fetchall()
        connection.execute("ANALYZE hub.ci_placement")
    return sorted(str(row[0]) for row in rows)


def _statements(hub: Any, figures: dict[str, list[float]]) -> None:
    """`device_orders` and the occupancy of every device: each single call within the bound, read by their indexes."""
    with hub.pool.connection() as connection:
        ids = [str(row[0]) for row in connection.execute("SELECT id FROM hub.device").fetchall()]
        target = ids[-1]
        figures["device_orders"], figures["occupancy.counts"] = [], []
        for _ in range(TRIES):
            started = time.perf_counter()
            store.device_orders(connection, UUID(target))
            figures["device_orders"].append(time.perf_counter() - started)
            started = time.perf_counter()
            occupancy.counts(connection, ids, locked=False)
            figures["occupancy.counts"].append(time.perf_counter() - started)
        plan = "\n".join(
            str(row[0])
            for row in connection.execute(
                "EXPLAIN SELECT id FROM hub.ci_placement WHERE target_id = %s AND state IN ('placed', 'running')",
                (target,),
            )
        )
    print(f"ML-20 device_orders plan\n{plan}")
    assert "ci_placement_target" in plan, plan


def _report(figures: dict[str, list[float]], client: dict[str, list[float]]) -> None:
    print(
        "\n".join(
            f"ML-20 {name}: {max(found) * 1000:.1f} ms at the hub,"
            f" median {sorted(found)[len(found) // 2] * 1000:.1f} ms;"
            f" every call ms {[round(value * 1000, 1) for value in found]}"
            + (f"; client {max(client[name]) * 1000:.1f} ms" if name in client else "")
            for name, found in figures.items()
        )
    )
