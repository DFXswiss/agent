"""U-HUB-analysis (views of the operations): why the hub gave a VM start of the workgroup no VM and which devices take
its test VMs (`agent_hub.analysis.starts`, 03-api.md section 6.1), read with `view` from
`GET /v1/device/workgroups/{wg}/operations`.

The starts are asked for and judged by the hub's own code (`POST /v1/device/work-start`) in the scene of the placed
runs: the session's device `short` and the device `room`, both platform devices of the class M6 that take test VMs.
Rows a judgement cannot give at will (another workgroup, another period, a hub from before the figures) are written
directly.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import vm_size
from agent_hub.analysis import starts as views
from agent_hub.capacity import disk, starts
from agent_hub.crypto.encoding import format_time
from agent_hub.events.paging import encode_cursor
from agent_hub.vm_size import memory_mib
from tests.platform.hub.analysis.support import NOT_FOUND, Reads, invalid, pages_read
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import FULL, GIB, ROOMY, operation, poll, scene
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.quiet import quiet

__all__ = ["scene"]

M6_DISK_GIB = {size.cpus: size.disk_gib for size in vm_size.CLASSES["M6"].sizes}
RETRY = int(starts.RETRY.total_seconds())
NO_FIGURES = {"judged_at": None, "disk": None, "memory": None, "cores": None}


@pytest.fixture
def reads(world: World, fleet: Fleet) -> Reads:
    return Reads.build(world, fleet)


def _read(scene: Moves, view: str, **query: str) -> dict[str, Any]:
    path = f"/v1/device/workgroups/{scene.desk.wg}/operations"
    answer = scene.fleet.client(scene.short).get(path, params={"view": view, **query})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _starts(scene: Moves, **query: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = _read(scene, "refused_starts", **query)["refused_starts"]
    return found


def _full(scene: Moves) -> None:
    for device in (scene.short, scene.room):
        scene.desk.online(device, {**FULL, "cpus": 12})


# --- why a start got no VM -------------------------------------------------------------------------------------------


def test_a_test_run_without_a_vm_names_its_operation_reason_and_figures(scene: Moves) -> None:
    """The defect: a `test.run` whose VM never came ended `timeout`, and no session could read why. It reads the reason
    `disk` with the need and the free disk, memory and cores of its device, while it waits and after its end."""
    task, session = scene.task(state="working")
    _full(scene)
    op = operation(scene, session)
    asked = scene.now()
    assert poll(scene, session, op, cpus=2).json() == {"state": "unplaced", "reason": "disk"}
    [name] = scene.desk.rows("SELECT name_hint FROM hub.device WHERE id = %s", scene.short.id)[0]
    expected = {
        "operation_id": op,
        "task_id": task,
        "session_id": session,
        "kind": "run",
        "state": "waiting",
        "cpus": 2,
        "device_id": scene.short.id,
        "device_name": name,
        "created_at": format_time(asked),
        "ended_at": None,
        "reason": "disk",
        "room_elsewhere": None,
        "judged_at": format_time(asked),
        "disk": {"need_mib": M6_DISK_GIB[2] * GIB, "free_mib": 0},
        "memory": {"need_mib": memory_mib(2, "M6"), "free_mib": 40000},
        "cores": {"need": 2, "device": 12},
    }
    assert _read(scene, "refused_starts") == {"refused_starts": [expected], "next_before": None}
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) + 1)
    _full(scene)
    ended = poll(scene, session, op, cpus=2).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")
    over = format_time(scene.now())
    assert _starts(scene) == [{**expected, "state": "closed", "ended_at": over, "judged_at": over}]


def test_a_start_on_its_own_device_says_that_another_device_had_room(scene: Moves) -> None:
    """A test VM of a hub that places none, and a work VM: no operation is known of it, but its reason, its figures and
    that the wait was no lack of room in the workgroup are."""
    _, session = scene.task(state="working")
    scene.desk.execute("UPDATE hub.session SET depth = 1, parent_session_id = id WHERE id = %s", session)
    scene.desk.online(scene.short, {**FULL, disk.ROOM: 8 * GIB, "cpus": 8})
    scene.desk.online(scene.room, ROOMY)
    answer = scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 1)).json()
    assert answer["state"] == "waiting"
    [row] = _starts(scene)
    assert (row["kind"], row["operation_id"], row["reason"]) == ("work", None, "disk")
    assert row["room_elsewhere"] is True
    assert {name: row[name] for name in ("disk", "memory", "cores")} == {
        name: answer["held_back"][name] for name in ("disk", "memory", "cores")
    }


def test_a_judgement_that_read_no_figures_names_the_need_alone(scene: Moves) -> None:
    """A run that waits its turn behind an older one of its device is judged before any device is read: what it needs
    is known, what was free is null, never guessed."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    _full(scene)
    poll(scene, first, operation(scene, first))
    scene.desk.hub.clock.advance(RETRY)
    assert poll(scene, second, operation(scene, second), 2).json()["reason"] == "turn"
    row = _starts(scene)[0]
    assert (row["session_id"], row["reason"]) == (second, "turn")
    assert row["disk"] == {"need_mib": 15 * GIB, "free_mib": None}
    assert row["memory"] == {"need_mib": memory_mib(1, "M6"), "free_mib": None}
    assert row["cores"] == {"need": 1, "device": None}


def test_only_figures_of_the_reason_are_shown(scene: Moves) -> None:
    """A reason written without a judgement (a device that refused its grant) and a start from before the column have
    no figures; those of another reason are never shown beside it."""
    _, session = scene.task(state="working")
    _full(scene)
    poll(scene, session, operation(scene, session))
    [judged] = _starts(scene)
    scene.desk.execute("UPDATE hub.work_start SET reason = 'refused'")
    assert _starts(scene) == [{**judged, "reason": "refused", **NO_FIGURES}]
    scene.desk.execute("UPDATE hub.work_start SET reason = 'disk', held = NULL")
    assert _starts(scene) == [{**judged, **NO_FIGURES}]
    scene.desk.execute("UPDATE hub.work_start SET reason = NULL")
    assert _starts(scene) == [{**judged, "reason": None, **NO_FIGURES}]


def test_starts_that_got_a_vm_are_not_listed(scene: Moves) -> None:
    """A placed run, a second ticket of its operation, and a CI check are no refused starts; a run whose placement was
    refused before its VM started is one again."""
    _, session = scene.task(state="working")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    op = operation(scene, session)
    assert poll(scene, session, op).json()["state"] == "placed"
    assert poll(scene, session, op, 2).json()["duplicate"] is True
    ci = sized(session, 3, 1, kind="ci")
    _full(scene)
    assert scene.fleet.client(scene.short).post(PATH, json=ci).json()["state"] == "waiting"
    assert _starts(scene) == []
    scene.desk.execute("UPDATE hub.run_placement SET state = 'refused', ended_at = created_at")
    assert [row["operation_id"] for row in _starts(scene)] == [op, op]


def test_a_granted_start_is_not_listed(scene: Moves) -> None:
    _, session = scene.task(state="working")
    scene.desk.execute("UPDATE hub.device SET features = '{}'")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    scene.desk.offline(scene.room)
    assert scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 1)).json()["state"] == "grant"
    assert _starts(scene) == []


# --- period, pages, workgroup ----------------------------------------------------------------------------------------


def _start(reads: Reads, session: str, at: datetime, closed: datetime | None = None) -> None:
    """A start without a VM that waited for the disk, judged by a hub from before the figures."""
    reads.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at,"
        " retry_at, closed_at, disk_mib, reason) VALUES (%s, %s, %s, 1, 2048, 'work', %s, %s, %s, %s, 15360, 'disk')",
        session,
        reads.scene.device.id,
        new_id().replace("-", "")[-16:],
        at,
        at + timedelta(seconds=30),
        at,
        closed,
    )


def _times(body: dict[str, Any]) -> list[str]:
    return [row["created_at"] for row in body["refused_starts"]]


def test_the_starts_of_the_workgroup_in_the_period_newest_first(reads: Reads) -> None:
    """Never a start of another workgroup, although the device that asked is the same."""
    session = reads.session(reads.task(reads.ago(days=20)), reads.ago(days=20))
    foreign = reads.session(reads.task(reads.ago(days=1), wg=reads.other_wg), reads.ago(days=1), wg=reads.other_wg)
    at = [reads.ago(days=10), reads.ago(hours=2), reads.ago(hours=1), reads.now()]
    _start(reads, session, at[0], at[0] + timedelta(minutes=5))
    _start(reads, session, at[1])
    _start(reads, foreign, at[2])
    _start(reads, session, at[3])
    body = reads.ok("operations", view="refused_starts")
    assert _times(body) == [format_time(at[i]) for i in (3, 1, 0)]
    assert [(row["state"], row["ended_at"]) for row in body["refused_starts"]] == [
        ("waiting", None),
        ("lapsed", format_time(at[1] + timedelta(seconds=30))),
        ("closed", format_time(at[0] + timedelta(minutes=5))),
    ]
    week = {"since": format_time(reads.ago(days=7)), "until": format_time(reads.ago(minutes=1))}
    assert _times(reads.ok("operations", view="refused_starts", **week)) == [format_time(at[1])]


def test_the_starts_page_by_time_and_order_and_by_what_one_request_reads(
    reads: Reads, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = reads.session(reads.task(reads.ago(days=2)), reads.ago(days=2))
    at = reads.ago(hours=3)
    for _ in range(3):
        _start(reads, session, at)
    _start(reads, session, reads.ago(hours=4))
    for scan in (views.SCAN, 1):  # with one start a request the page ends before its limit, and goes on
        monkeypatch.setattr(views, "SCAN", scan)
        size = "3" if scan == 1 else "1"
        seen, page = [], reads.ok("operations", view="refused_starts", limit=size)
        while True:
            assert len(page["refused_starts"]) == 1
            seen += _times(page)
            if page["next_before"] is None:
                break
            page = reads.ok("operations", view="refused_starts", limit=size, before=page["next_before"])
        assert seen == [format_time(at)] * 3 + [format_time(reads.ago(hours=4))]


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"view": "starts"}, "/view"),
        ({"view": "refused_starts", "type": "test.run"}, "/type"),
        ({"view": "refused_starts", "state": "failed"}, "/state"),
        ({"view": "devices", "group_by": "type"}, "/group_by"),
        ({"view": "refused_starts", "before": "abc"}, "/before"),
        ({"view": "refused_starts", "before": encode_cursor(datetime(2026, 11, 20, tzinfo=UTC), "-1")}, "/before"),
        ({"view": "refused_starts", "limit": "201"}, "/limit"),
        ({"view": "refused_starts", "since": "x"}, "/since"),
    ],
)
def test_the_views_refuse_what_does_not_belong_to_them(reads: Reads, query: dict[str, str], pointer: str) -> None:
    assert reads.refused("operations", **query) == invalid(pointer)


@pytest.mark.parametrize("view", ["refused_starts", "devices"])
def test_the_views_of_a_workgroup_the_device_does_not_serve_are_not_found(reads: Reads, view: str) -> None:
    for wg in (reads.other_wg, new_id()):
        assert reads.refused("operations", wg=wg, view=view) == NOT_FOUND, wg


# --- the devices of the test VMs -------------------------------------------------------------------------------------


def test_the_devices_that_take_a_test_vm_now(scene: Moves) -> None:
    """With the switch on: a device that takes part is a target, also a full one; one that is away or announced no
    placed runs is none."""
    _full(scene)
    body = _read(scene, "devices")
    assert (body["own_device_only"], body["truncated"]) == (False, False)
    found = {row["device_id"]: row for row in body["devices"]}
    assert set(found) == {scene.short.id, scene.room.id}
    assert {row["takes_test_vms"] for row in body["devices"]} == {True}
    short = found[scene.short.id]
    assert (short["vm_class"], short["online"], short["session_device"]) == ("M6", True, True)
    assert short["test_vm_cpus"] == sorted(vm_size.CLASSES["M6"].cpus)
    assert found[scene.room.id]["session_device"] is False
    scene.desk.offline(scene.room)
    away = {row["device_id"]: row for row in _read(scene, "devices")["devices"]}
    assert (away[scene.room.id]["online"], away[scene.room.id]["takes_test_vms"]) == (False, False)
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    assert [row["takes_test_vms"] for row in _read(scene, "devices")["devices"]] == [False, False]


def test_a_device_without_a_class_offers_no_size_and_the_list_says_when_it_is_cut(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.desk.execute("UPDATE hub.device SET vm_class = NULL")
    for row in _read(scene, "devices")["devices"]:
        assert (row["vm_class"], row["test_vm_cpus"], row["takes_test_vms"]) == (None, [], False)
    monkeypatch.setattr(views, "DEVICES_MAX", 1)
    cut = _read(scene, "devices")
    assert (len(cut["devices"]), cut["truncated"]) == (1, True)


# --- time ------------------------------------------------------------------------------------------------------------

STARTS = 200_000
CALLS = 20
BOUND_MS = 100.0
PAGES = 12_000
"""At most this many visits of a page of a table or an index per request: a page looks at 501 starts, each with its
session, its device and the four probes of its placements."""
_SEED = """
WITH made AS (
  INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at, retry_at,
    closed_at, disk_mib, reason, operation_id, held)
  SELECT s.id, s.device_id, lpad(to_hex(i), 16, '0'), 1, 2048, 'run', at.at, at.at, at.at, at.at, 15360, 'disk',
    overlay(overlay(md5('op-' || i) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid, %(held)s
  FROM hub.session s CROSS JOIN generate_series(1, %(rows)s) i
    CROSS JOIN LATERAL (SELECT %(now)s - i * %(step)s AS at) at
  WHERE s.id = %(session)s RETURNING seq, operation_id, session_id, caller, created_at
)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, created_at, expires_at, started_at, ended_at)
SELECT operation_id, seq, operation_id, session_id, %(task)s, caller, caller, 1, 2048, 15360, 'ended', created_at,
  created_at, created_at, created_at FROM made WHERE seq %% 200 <> 0
"""


@pytest.mark.timing
def test_every_request_of_the_views_stays_within_100_ms_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """200,000 test runs of one workgroup in 91 days, of which one of 200 got no VM: a page reads its 500 starts and
    ends there, however few of them it lists."""
    reads = Reads.build(world, fleet)
    task = reads.task(reads.ago(days=92))
    session = reads.session(task, reads.ago(days=92))
    held = {
        "at": format_time(reads.now()),
        "reason": "disk",
        "disk": {"need_mib": 15360, "free_mib": 0},
        "memory": {"need_mib": 2048, "free_mib": None},
        "cores": {"need": 1, "device": None},
    }
    with migrated_db.admin() as admin:
        step = (reads.now() - reads.ago(days=91)) / STARTS
        seed = {"now": reads.now(), "step": step, "rows": STARTS, "session": session, "task": task, "held": Jsonb(held)}
        admin.execute(_SEED, seed)
    quiet(migrated_db, "hub.work_start", "hub.run_placement", "hub.work_placement")
    first, last = reads.ago(days=92), reads.now() + timedelta(seconds=1)
    with reads.hub.pool.connection() as connection:
        touched = pages_read(
            connection,
            lambda at: views.refused(at, UUID(reads.wg), first, last, before=None, limit=200, now=reads.now()),
        )
    print(f"\npages: {touched}")
    assert touched <= PAGES
    since = format_time(first)
    calls = {
        "starts": {"view": "refused_starts", "since": since, "limit": "200"},
        "starts far back": {"view": "refused_starts", "since": since, "until": format_time(reads.ago(days=80))},
        "devices": {"view": "devices"},
    }
    slowest: dict[str, float] = {}
    ask = reads.timed(monkeypatch)
    for label, query in calls.items():
        for _ in range(CALLS):
            took, body = ask("operations", **query)
            slowest[label] = max(slowest.get(label, 0.0), took)
        if label != "devices":
            assert 1 <= len(body["refused_starts"]) <= 3
            assert body["next_before"] is not None
    started = time.perf_counter()
    page, listed, requests = reads.ok("operations", view="refused_starts", limit="200", since=since), 0, 0
    while page["next_before"] is not None and requests < CALLS:
        listed, requests = listed + len(page["refused_starts"]), requests + 1
        page = reads.ok("operations", view="refused_starts", limit="200", since=since, before=page["next_before"])
    print(f"{requests} pages with {listed} starts: {(time.perf_counter() - started) * 1000:.0f} ms")
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
