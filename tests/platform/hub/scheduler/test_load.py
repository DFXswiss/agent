"""U-HUB-scheduler (load, ADR-819): the hub places a new session on the eligible device with the lowest stored load
score, from the database - the score and its time on `hub.device`, judged fresh by the hub's clock - and logs the
scores of all candidates; a device without a fresh score is no candidate, and a task waits with `load_unknown` when
no device reports its load (03-api.md section 4.6.2, `agent_hub.scheduler.load`)."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from agent_hub.scheduler import jobs, load, sessionvms
from agent_hub.scheduler.core import Decision, Free, Load, NoPlacement, Placement
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.tasks.support import CAPACITY, LOAD, Desk


def decide(desk: Desk, pin: load.Pin | None = None) -> Decision:
    with desk.hub.pool.connection() as connection:
        return load.decide(connection, desk.wg, desk.hub.clock(), 30, pin=pin)


def stored(desk: Desk) -> dict[str, Load | None]:
    with desk.hub.pool.connection() as connection:
        found = load.candidates(connection, desk.wg, desk.hub.clock(), 30)
    return {item.device_id: item.load for item in found}


def placed_lines(caplog: pytest.LogCaptureFixture, word: str = "scheduler.placed") -> list[str]:
    """The log lines of `word`, each placement line without its round (`round=<n>`, the hub's counter of decisions,
    ADR-1452: it depends on every decision before, and `test_symmetric` asserts it); every placement names one."""
    found = [record.getMessage() for record in caplog.records if word in record.getMessage()]
    if word == "scheduler.placed":
        assert all(ROUND.search(line) for line in found)
    return [ROUND.sub("", line) for line in found]


ROUND = re.compile(r" round=[0-9]+$")


def devices(desk: Desk) -> tuple[Actor, Actor]:
    """The two devices of the scene, the one with the smaller ID first."""
    first, second = sorted([desk.scene.device, desk.scene.other_device], key=lambda actor: actor.id)
    return first, second


def test_the_session_goes_to_the_device_with_the_lowest_stored_score(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """The cases of ADR-626's table (97 %, 72 %, 12 %) on two devices at a time: the lower score takes the session,
    although the other device has more free RAM, a warm pool and a running VM of the workgroup - one without room
    (ADR-3028)."""
    busy, idle = desk.scene.device, desk.scene.other_device
    desk.full_vm(busy)
    desk.online(busy, CAPACITY, load=(97, 40))
    ram = {"memory_measured_free_mib": 9000, "memory_free_mib": 9000}
    desk.online(idle, {**CAPACITY, **ram, "pool_ready": 0}, load=(12, 5))
    found = stored(desk)
    assert {device_id: None if item is None else item.score for device_id, item in found.items()} == {
        busy.id: 97,
        idle.id: 12,
    }
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == idle.id
    assert placed_lines(caplog) == [
        f"scheduler.placed session={session} device={idle.id} score=12 new_vm=yes pinned=no"
        f" candidates={idle.id}:12,{busy.id}:97 occupied={idle.id}:0/1,{busy.id}:0/1 not_eligible=-"
    ]
    # the first session's VM is not awaited any more, and the next measurement turns the order around: 72 % against 97 %
    desk.hub.clock.advance(sessionvms.AWAIT.total_seconds() + 1)
    desk.online(idle, {**CAPACITY, **ram, "pool_ready": 0}, load=(5, 97))
    desk.online(busy, CAPACITY, load=(72, 40))
    _task, second = desk.started()
    assert desk.session(second)["device_id"] == busy.id
    assert desk.session(second)["estimate_ms"] == 3000  # a new VM: the running one has no room
    # the first session's new VM is promised the idle device's free RAM: no room for another one there, so it is named
    assert placed_lines(caplog)[-1].endswith(
        f"score=72 new_vm=yes pinned=no candidates={busy.id}:72"
        f" occupied={busy.id}:0/1 not_eligible={idle.id}:full(memory need_mib=8192 free_mib=808)"
    )


def test_equal_scores_take_turns_and_one_point_decides(desk: Desk) -> None:
    """Equal scores (and equal occupancy): the devices take turns by the decision's round (ADR-1452) - the first
    decision of the database the smaller ID, the next one the other device; one point less decides whatever the turn."""
    first, second = devices(desk)
    desk.online(first, {**CAPACITY, "vm_slots_free": 1, "pool_ready": 0}, load=(40, 10))
    desk.full_vm(second)
    desk.online(second, CAPACITY, load=(10, 40))
    assert decide(desk) == Placement(first.id, 8000)
    assert decide(desk) == Placement(second.id, 3000)
    # one point less on the other device and it takes the session, also on the turn of the first one
    desk.measure(second, 10, 39)
    assert decide(desk) == Placement(second.id, 3000)
    assert decide(desk) == Placement(second.id, 3000)
    # two full devices tie as well: they take turns
    desk.measure(first, 100, 100)
    desk.measure(second, 100, 3)
    assert {decide(desk).device_id, decide(desk).device_id} == {first.id, second.id}  # type: ignore[union-attr]


def test_the_score_is_read_from_the_device_and_no_history_is_read(desk: Desk) -> None:
    """`Candidate.load` is the copy of the newest measurement on `hub.device`: its score and the hub's time of it, with
    the CPU use of that measurement's row alone."""
    device = desk.scene.device
    desk.hub.clock.advance(15)
    at = desk.measure(device, 63, 47)
    desk.online(desk.scene.other_device, load=None)
    found = stored(desk)[device.id]
    assert found == Load(score=63, measured_at=at, cpu_use_pct=63)
    assert found is not None
    assert (found.cpu_use_pct, found.memory_use_pct) == (63, None)  # the free CPU is part of the room (ADR-2928)
    assert desk.load(device) == (63, at)


def test_a_score_older_than_thirty_seconds_is_no_candidate(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """A device that sends heartbeats without a measurement stays online, but its score ages: at 30 seconds it still
    counts, at 31 it does not, however low it is (ADR-819 section 6)."""
    idle, other = desk.scene.device, desk.scene.other_device
    start = desk.hub.clock.advance(1)
    desk.online(idle, load=(1, 1))
    desk.online(other, load=(90, 20))
    desk.hub.clock.advance(30)
    desk.online(idle, load=None)  # a heartbeat without a measurement
    desk.online(other, load=(90, 20))
    assert desk.load(idle) == (1, start)
    assert decide(desk) == Placement(idle.id, 3000)
    desk.hub.clock.advance(1)
    desk.online(idle, load=None)
    desk.online(other, load=(90, 20))
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    _task, session = desk.started()
    assert desk.session(session)["device_id"] == other.id
    assert placed_lines(caplog) == [
        f"scheduler.placed session={session} device={other.id} score=90 new_vm=yes pinned=no"
        f" candidates={other.id}:90 occupied={other.id}:0/1 not_eligible={idle.id}:stale(31)"
    ]
    # its next measurement makes it a candidate again, once the VM of the session placed above is awaited no more
    desk.hub.clock.advance(sessionvms.AWAIT.total_seconds())
    desk.online(idle, load=(2, 2))
    desk.online(other, load=(90, 20))
    assert decide(desk) == Placement(idle.id, 3000)


def test_no_device_reports_its_load_the_task_waits_with_load_unknown(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    """Both devices are online, hold the keys and are paid, and neither has a fresh score: the task waits with
    `load_unknown` (category `waiting_for_device`), the hub names the devices once, and the task is placed with the
    first measurement that makes a device eligible."""
    never, stale = desk.scene.device, desk.scene.other_device
    desk.execute("UPDATE hub.device SET load_score = NULL, load_measured_at = NULL WHERE id = %s", never.id)
    desk.hub.clock.advance(40)
    desk.online(never, load=None)
    desk.online(stale, load=None)
    assert stored(desk)[never.id] is None
    caplog.set_level(logging.INFO, logger="agent_hub.scheduler")
    task, session = desk.started()
    detail = desk.task(task)
    assert (detail["state"], detail["state_reason"]) == ("scheduling", "load_unknown")
    assert desk.session(session)["device_id"] is None
    names = ",".join(f"{actor.id}:{'none' if actor is never else 'stale(40)'}" for actor in devices(desk))
    waiting = [f"scheduler.waiting session={session} reason=load_unknown not_eligible={names}"]
    assert placed_lines(caplog, "scheduler.waiting") == waiting
    # the first pass of the sweep names it once more, a further one with the same reason logs nothing
    assert jobs.sweep(desk.hub.app.state.hub) == 0
    assert jobs.sweep(desk.hub.app.state.hub) == 0
    assert placed_lines(caplog, "scheduler.waiting") == waiting * 2
    assert placed_lines(caplog) == []
    # the device that never reported one reports: it takes the session
    desk.measure(never, 55, 20)
    assert jobs.sweep(desk.hub.app.state.hub) == 1
    assert desk.session(session)["device_id"] == never.id
    assert desk.task(task)["state"] == "starting"
    assert placed_lines(caplog) == [
        f"scheduler.placed session={session} device={never.id} score=55 new_vm=yes pinned=no"
        f" candidates={never.id}:55 occupied={never.id}:0/1 not_eligible={stale.id}:stale(40)"
    ]


def test_a_device_without_a_fresh_score_beside_a_full_one_is_not_load_unknown(desk: Desk) -> None:
    """One fresh score is enough to know the load: the reason is then the room."""
    full = {**CAPACITY, "memory_measured_free_mib": 0, "memory_free_mib": 0}
    desk.online(desk.scene.device, full)
    desk.execute(
        "UPDATE hub.device SET load_score = NULL, load_measured_at = NULL WHERE id = %s", desk.scene.other_device.id
    )
    desk.online(desk.scene.other_device, load=None)
    assert decide(desk) == NoPlacement("capacity_exhausted")


def test_a_chosen_device_is_a_preference_whatever_its_score(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """A device an operator chose for a task takes it also at 100 % while another device idles; without a fresh score
    it is not eligible, and the task goes to the other device instead of waiting (rule E-78 point 6)."""
    loaded, idle = desk.scene.device, desk.scene.other_device
    desk.online(loaded, load=(100, 60))
    desk.online(idle, load=(0, 0))
    pin = load.Pin(loaded.id)
    assert decide(desk) == Placement(idle.id, 3000)
    chosen = decide(desk, pin)
    assert chosen == Placement(loaded.id, 3000)
    assert isinstance(chosen, Placement)
    assert (
        ROUND.sub("", chosen.detail) == f"score=100 new_vm=yes pinned=yes candidates={loaded.id}:100,{idle.id}:0"
        f" occupied={loaded.id}:0/1,{idle.id}:0/1 not_eligible=-"
    )
    desk.hub.clock.advance(31)
    desk.online(loaded, load=None)
    desk.online(idle, load=(0, 0))
    moved = decide(desk, pin)
    assert moved == Placement(idle.id, 3000)
    assert isinstance(moved, Placement)
    assert f"pinned=no preferred={loaded.id}:stale(31)" in moved.detail
    # a chosen device that is no candidate of the workgroup (not assigned): the choice as without one
    assert decide(desk, load.Pin("0190f000-0000-7000-8000-0000000000ff")) == Placement(idle.id, 3000)


def test_the_stored_load_of_a_row() -> None:
    at = datetime(2026, 12, 8, 12, 0, 0, 500000, tzinfo=UTC)
    assert load.stored_load(None, None) is None
    assert load.stored_load(63, None) is None
    assert load.stored_load(None, at) is None
    assert load.stored_load(63, at) == Load(score=63, measured_at=at)
    # the history row: CPU use, RAM use and the three free shares of the same measurement (ADR-2020 D-2020-15)
    full = Load(score=63, measured_at=at, cpu_use_pct=63, memory_use_pct=47, free=Free(79, "disk", 370, 530, 79))
    assert load.stored_load(63, at, 79, "disk", [63, 47, 370, 530, 79]) == full
    # without disk figures: the two shares, no figure
    assert load.stored_load(63, at, None, None, [63, 47, 370, 530, None]) == Load(
        score=63, measured_at=at, cpu_use_pct=63, memory_use_pct=47, free=Free(None, None, 370, 530, None)
    )
    # a history row from before the figure, and one that is not readable
    assert load.stored_load(63, at, None, None, [63, 47, None, None, None]) == Load(
        score=63, measured_at=at, cpu_use_pct=63, memory_use_pct=47
    )
    assert load.stored_load(63, at, None, None, [None, 47, None, None, None]) == Load(
        score=63, measured_at=at, memory_use_pct=47
    )
    assert load.stored_load(63, at, None, None, None) == Load(score=63, measured_at=at)


def test_the_load_of_a_device_row_says_whether_it_is_fresh() -> None:
    """The hub judges the age, so no client judges it a second time (ADR-819 section 9)."""
    at = datetime(2026, 12, 8, 12, 0, 0, 500000, tzinfo=UTC)
    found = Load(score=63, measured_at=at, cpu_use_pct=63, memory_use_pct=47)
    unknown = {"free": None, "free_binding": None, "free_shares": {"cpu": None, "memory": None, "disk": None}}
    served = {"score_pct": 63, "cpu_pct": 63, "memory_pct": 47, "measured_at": "2026-12-08T12:00:00.500Z", **unknown}
    assert load.load_json(None, at) is None
    assert load.load_json(found, at) == {**served, "fresh": True}
    assert load.load_json(found, at + timedelta(seconds=30)) == {**served, "fresh": True}
    assert load.load_json(found, at + timedelta(seconds=31)) == {**served, "fresh": False}
    assert load.load_json(Load(score=7, measured_at=at), at) == {
        "score_pct": 7,
        "cpu_pct": None,
        "memory_pct": None,
        "measured_at": "2026-12-08T12:00:00.500Z",
        "fresh": True,
        **unknown,
    }


def test_the_load_of_a_device_row_serves_the_stored_free_figure() -> None:
    """ADR-2020 D-2020-15: `free` from 0 to 1 with three decimals, its binding resource and the three shares, from the
    stored thousandths; the disk share, the figure and the binding null without the disk figures."""
    at = datetime(2026, 12, 22, 13, 44, tzinfo=UTC)
    bound = Load(score=19, measured_at=at, cpu_use_pct=19, memory_use_pct=14, free=Free(20, "disk", 810, 860, 20))
    assert {key: value for key, value in (load.load_json(bound, at) or {}).items() if key.startswith("free")} == {
        "free": 0.02,
        "free_binding": "disk",
        "free_shares": {"cpu": 0.81, "memory": 0.86, "disk": 0.02},
    }
    unmeasured = replace(bound, free=Free(None, None, 810, 860, None))
    assert {key: value for key, value in (load.load_json(unmeasured, at) or {}).items() if key.startswith("free")} == {
        "free": None,
        "free_binding": None,
        "free_shares": {"cpu": 0.81, "memory": 0.86, "disk": None},
    }
    edge = replace(bound, free=Free(0, "cpu", 0, 1000, 1000))
    assert (load.load_json(edge, at) or {})["free_shares"] == {"cpu": 0.0, "memory": 1.0, "disk": 1.0}


def test_the_columns_of_a_device_list_read_the_figures_of_the_newest_measurement(desk: Desk) -> None:
    """`LOAD_COLUMNS`: the copy on the device and, by the primary key of the history, the two figures and the three
    free shares of that measurement - never those of an older row - in `LOAD_WIDTH` columns."""
    device = desk.scene.device
    desk.hub.clock.advance(15)
    desk.measure(device, 80, 10)
    desk.hub.clock.advance(15)
    at = desk.measure(device, 20, 47)
    rows = desk.rows(f"SELECT {load.LOAD_COLUMNS} FROM hub.device d WHERE d.id = %s", device.id)
    assert len(rows[0]) == load.LOAD_WIDTH
    assert load.stored_load(*rows[0]) == Load(
        score=47, measured_at=at, cpu_use_pct=20, memory_use_pct=47, free=Free(None, None, 800, 530, None)
    )
    assert desk.rows("SELECT count(*) FROM hub.device_load WHERE device_id = %s", device.id) == [(3,)]
    assert LOAD == (25, 13)
    never = desk.scene.other_device
    desk.execute("UPDATE hub.device SET load_score = NULL, load_measured_at = NULL WHERE id = %s", never.id)
    rows = desk.rows(f"SELECT {load.LOAD_COLUMNS} FROM hub.device d WHERE d.id = %s", never.id)
    assert rows == [(None, None, None, None, None)]
    assert load.stored_load(*rows[0]) is None
    assert UUID(never.id)


def _former_candidates_sql(*, by_free: bool, run: bool) -> str:
    """`candidates_sql` as it read before V7's repair: each candidate's row looked up the current key epochs of the
    workgroup and of its org itself (`a.wg_id`, `w.org_id`), where the statement now names the workgroup once."""
    found = load.candidates_sql(by_free=by_free, run=run)
    now = found.replace("AND e.scope_id = %(wg)s))", "AND e.scope_id = a.wg_id))").replace(
        "e.scope_id = (SELECT g.org_id FROM hub.wg g WHERE g.id = %(wg)s)))", "e.scope_id = w.org_id))"
    )
    assert now.count("%(wg)s") == 1
    assert now != found
    return now


_EPOCH = "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = %s AND scope_id = %s"
_NEW_EPOCH = "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES (%s, %s, %s, %s)"
_WRAP = (
    "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
    " VALUES (%s, %s, %s, %s, '\\x00', %s, decode(repeat('00', 64), 'hex'), %s)"
)


def test_the_candidates_statement_returns_the_rows_of_its_former_form(desk: Desk) -> None:
    """V7 (#2161): `candidates_sql` names the workgroup once for its current key epochs; its rows are those of the
    former statement, which looked the epochs up per device - for every form of the statement, in every state: both
    devices hold the current keys of the workgroup and of its org; a newer workgroup epoch is wrapped for one device
    only; then, both holding every key again, a newer org epoch is wrapped for one device only."""
    scene = desk.scene
    devices = (scene.device.id, scene.other_device.id)
    desk.online(scene.device)
    desk.online(scene.other_device)
    params = {"after": desk.hub.clock() - timedelta(seconds=60), "secs": 60, "wg": scene.wg}
    forms = [(by_free, run) for by_free in (False, True) for run in (False, True)]
    scopes = {"wg": scene.wg, "org": desk.org}

    def keys() -> dict[UUID, set[bool]]:
        """Each device's keys column over every form, after comparing each form's rows with the former statement."""
        found: dict[UUID, set[bool]] = {}
        with desk.hub.pool.connection() as connection:
            for by_free, run in forms:
                now = connection.execute(load.candidates_sql(by_free=by_free, run=run), params).fetchall()
                former = connection.execute(_former_candidates_sql(by_free=by_free, run=run), params).fetchall()
                assert now == former, (by_free, run)
                for row in now:
                    found.setdefault(row[0], set()).add(bool(row[6]))
        return found

    def wrapped(scope: str, epoch: int, *recipients: str) -> None:
        for recipient in recipients:
            desk.execute(_WRAP, scope, scopes[scope], epoch, recipient, scene.admin.id, desk.hub.clock())

    def newer(scope: str) -> int:
        epoch = int(desk.rows(_EPOCH, scope, scopes[scope])[0][0]) + 1
        desk.execute(_NEW_EPOCH, scope, scopes[scope], epoch, desk.hub.clock())
        return epoch

    one, other = UUID(devices[0]), UUID(devices[1])
    for scope in ("wg", "org"):
        wrapped(scope, int(desk.rows(_EPOCH, scope, scopes[scope])[0][0]), *devices)
    assert keys() == {one: {True}, other: {True}}, "both devices hold the current keys"
    epoch = newer("wg")
    wrapped("wg", epoch, devices[0])
    assert keys() == {one: {True}, other: {False}}, "only one device holds the newest workgroup epoch"
    wrapped("wg", epoch, devices[1])
    assert keys() == {one: {True}, other: {True}}, "both hold every key again"
    epoch = newer("org")
    wrapped("org", epoch, devices[0])
    assert keys() == {one: {True}, other: {False}}, "only one device holds the newest org epoch"
