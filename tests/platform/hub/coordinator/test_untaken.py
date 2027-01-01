"""U-HUB-coordinator, a job no session takes (ADR-3370; `machine.retold`, `store.wake`,
`agent_hub.coordinator.untaken`), against a real PostgreSQL."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.billing import credit
from agent_hub.coordinator import machine, store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.failover import outdated
from agent_hub.notices import coordinator as coordinator_notices
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision.rules import DELIVERY_BOUND
from agent_hub.usage import binding
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    _checks,
    _driver,
    _ended,
    _helper,
    _hinted,
    _jobs,
    _main_sessions,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _state,
    _sweep,
)
from tests.platform.hub.coordinator.test_coordinator_timing import BOUND_S, CALLS
from tests.platform.hub.coordinator.test_hand_back import ELSEWHERE, KEY, _take_part
from tests.platform.hub.coordinator.test_leads import _two_pulls, _wrote
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]
HOUR = timedelta(minutes=61)
"""Just past `machine.TAKE_WAIT`."""
ABLE = HOUR - DELIVERY_BOUND
"""When the session must be able to take the job to be replaced after `HOUR`."""


pytestmark = pytest.mark.usefixtures("leads")


def _ordered(ops: Ops) -> tuple[str, str, datetime]:
    """A task whose idle session has an undelivered job, ordered at the returned time: `(task, session, time)`."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops)
    _ended(ops, session, "idle", now)
    _sweep(ops, now)
    assert _state(ops, task).waiting
    return task, session, now


def _rows_kept(ops: Ops, repo: str, at: datetime, rows: str = "open") -> None:
    """The hub's facts of the head, built at `at`: every light check passed, and the rows of the heavy runs `rows`."""
    green = {"red": False, "checks": "success"}
    _checks(ops, repo, "pending", built=at, more={"heavy_rows_v2": rows, "light_alone": green})


def _rows_ordered(ops: Ops) -> tuple[str, str, str, datetime]:
    """As `_ordered`, with a job for the rows of the heavy runs: `(task, session, repository, time)`."""
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _ended(ops, session, "idle", now)
    _rows_kept(ops, repo, now)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert machine.rows_job(order)
    return task, session, repo, now


def _online(ops: Ops, at: datetime, *, both: bool = True) -> None:
    """The device of the session is online at `at`, and with `both` the other one, else that one is away."""
    ops.desk.online(ops.device, seen=at)
    if both:
        ops.desk.online(ops.scene.other_device, seen=at)
    else:
        ops.desk.offline(ops.scene.other_device)


def _able(ops: Ops, now: datetime, *, both: bool = True) -> None:
    """A pass in the last 15 minutes of the hour after `now`: from it on the session could take the job."""
    _online(ops, now + ABLE, both=both)
    _sweep(ops, now + ABLE)


def _device(ops: Ops, session: str) -> str | None:
    [(device,)] = ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)
    return None if device is None else str(device)


def test_the_device_is_told_of_an_undelivered_job_at_growing_intervals(ops: Ops, published: MemoryPublisher) -> None:
    """Red on the old state: the device was told once more, 15 minutes after the order, and never again."""
    task, _session_id, now = _ordered(ops)
    ops.desk.offline(ops.device)
    ops.desk.offline(ops.scene.other_device)  # no device could take a new session: the job waits and is told again
    told = []
    for minute in range(1, 60 * 8, 2):
        published.clear()
        _sweep(ops, now + timedelta(minutes=minute))
        if _hinted(published):
            assert _hinted(published) == [str(ops.device.id)]
            told.append(minute)
    assert told == [17, 47, 107, 227, 347, 467]  # after 15, 45, 105 minutes, then every 120
    assert len(_main_sessions(ops, task)) == 1
    reasons = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver")]
    assert reasons.count("undelivered") == 1  # one row, however often the device is told


def test_a_hub_that_was_down_tells_the_device_once() -> None:
    now = datetime.fromisoformat("2026-12-27T12:00:00+00:00")
    order = machine.Order(id=UUID(int=1), kind=machine.REVIEW_1, head="a" * 40, at=now)
    assert machine.retold(order, now + timedelta(minutes=15)) == order
    late = machine.retold(order, now + timedelta(hours=8))
    assert (late.overdue, late.told) == (True, 5)
    assert machine.retold(late, now + timedelta(hours=8, minutes=1)) == late
    assert machine.Order.of(late.json()) == late
    # a job without them keeps its stored form
    assert not {"told", "starts", "able_since", "able_seen", "offered", "held"} & set(order.json())
    able = replace(order, able_since=now, able_seen=now + timedelta(minutes=5), offered=now, held=machine.NO_DEVICE)
    assert machine.Order.of(able.json()) == able


@pytest.mark.parametrize("both", [True, False], ids=["another device", "the same device"])
def test_a_resting_session_that_never_takes_its_job_is_replaced(ops: Ops, both: bool) -> None:
    """Red on the old state: a session on a device that is online but never takes the job was never `gone`, so the
    pull request rested without an end."""
    task, session, now = _ordered(ops)
    job = _state(ops, task).order
    assert job is not None
    _able(ops, now, both=both)
    early = now + timedelta(hours=1)
    _online(ops, early, both=both)
    _sweep(ops, early)
    assert _main_sessions(ops, task) == [(session, "idle", None)]  # briefly away: the session stays
    later = now + HOUR
    _online(ops, later, both=both)
    _sweep(ops, later)
    old, new = _main_sessions(ops, task)
    assert old[:2] == (session, "stopped")
    assert ops.desk.rows("SELECT state_reason FROM hub.session WHERE id = %s", session) == [("stalled",)]
    assert (new[1], new[2]) == ("requested", "platform_open_pull")
    assert _device(ops, new[0]) == str(ops.scene.other_device.id if both else ops.device.id)
    order = _state(ops, task).order
    assert order is not None
    assert (order.id, str(order.woken), order.starts) == (job.id, new[0], 0)
    hub = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert hub[-1] == "session_ended"
    # never two: the next pass starts nothing beside it, and the old session can no longer take the job
    _sweep(ops, later + timedelta(minutes=1))
    assert len(_main_sessions(ops, task)) == 2
    assert _post(ops, str(job.id), session).status_code == 404


@pytest.mark.parametrize("online", [True, False], ids=["online", "offline"])
def test_a_session_on_an_own_device_never_moves_to_a_dfx_device(ops: Ops, online: bool) -> None:
    """ADR-087 section 3: beside a DFX device with more room the session is replaced on its organization's own device,
    and while that one is away it stays."""
    task, session, now = _ordered(ops)
    ops.desk.execute(
        "UPDATE hub.device SET kind = 'platform', owner_org = NULL WHERE id = %s", str(ops.scene.other_device.id)
    )
    _able(ops, now)
    later = now + HOUR
    ops.desk.online(ops.device, seen=later, load=(60, 60))
    ops.desk.online(ops.scene.other_device, seen=later)
    if not online:
        ops.desk.offline(ops.device)
    _sweep(ops, later)
    sessions = _main_sessions(ops, task)
    if online:
        assert [row[1] for row in sessions] == ["stopped", "requested"]
        assert _device(ops, sessions[-1][0]) == str(ops.device.id)
    else:
        assert sessions == [(session, "idle", None)]


def test_a_session_on_a_device_being_updated_stays_for_the_grace(ops: Ops) -> None:
    """ADR-1299 section 3: a device below the minimum runner version is listed no job, so its session is replaced only
    after `outdated.GRACE`."""
    task, session, now = _ordered(ops)
    ops.desk.execute(
        "UPDATE hub.device SET runner_version = NULL, runner_below_since = %s WHERE id = %s", now, str(ops.device.id)
    )
    _able(ops, now)
    later = now + HOUR
    _online(ops, later)
    _sweep(ops, later)
    assert _main_sessions(ops, task) == [(session, "idle", None)]
    for minutes in (1, 10, 17):
        assert len(_main_sessions(ops, task)) == 1
        at = now + outdated.GRACE + timedelta(minutes=minutes)
        _online(ops, at)
        _sweep(ops, at)
    old, new = _main_sessions(ops, task)
    assert (old[:2], new[1]) == ((session, "stopped"), "requested")
    assert _device(ops, new[0]) == str(ops.scene.other_device.id)


def _connected(ops: Ops, at: datetime) -> None:
    """The device of the session connected at `at`."""
    _online(ops, at)
    ops.desk.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", at, str(ops.device.id))


def test_a_session_whose_runner_was_just_updated_takes_the_job_in_place(ops: Ops) -> None:
    """The runner is updated 70 minutes after the order: neither its restart nor the first minutes of its new connection
    replace the session, which only then can take the job. When it still does not, it is replaced."""
    task, session, now = _ordered(ops)
    device = str(ops.device.id)
    [(version,)] = ops.desk.rows("SELECT runner_version FROM hub.device WHERE id = %s", device)
    ops.desk.execute("UPDATE hub.device SET runner_version = NULL, runner_below_since = %s WHERE id = %s", now, device)
    _able(ops, now)
    restart = now + timedelta(minutes=70)
    _away(ops, restart)
    _sweep(ops, restart + timedelta(minutes=1))
    assert _main_sessions(ops, task) == [(session, "idle", None)]
    ops.desk.execute(
        "UPDATE hub.device SET runner_version = %s, runner_below_since = NULL WHERE id = %s", version, device
    )
    connected = restart + timedelta(minutes=2)
    _connected(ops, connected)
    for after in (timedelta(seconds=20), timedelta(minutes=10)):
        _online(ops, connected + after)
        _sweep(ops, connected + after)
        assert _main_sessions(ops, task) == [(session, "idle", None)]
    later = connected + timedelta(minutes=16)
    _online(ops, later)
    _sweep(ops, later)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def _away(ops: Ops, since: datetime) -> None:
    """The device of the session went offline at `since`; the other one stays online for the next minute."""
    _online(ops, since)
    ops.desk.online(ops.scene.other_device, seen=since + timedelta(minutes=1))
    ops.desk.execute(
        "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s", since, str(ops.device.id)
    )


def test_a_restart_of_the_device_keeps_the_session(ops: Ops) -> None:
    """The hour is over and another device could take the task, but the runner went offline a minute ago."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    _away(ops, now + timedelta(minutes=60))
    _sweep(ops, now + HOUR)
    assert _main_sessions(ops, task) == [(session, "idle", None)]


def test_a_device_that_was_away_for_hours_takes_the_job_in_place(ops: Ops) -> None:
    """The order is 14 hours old when the only device connects: the session gets 15 minutes to take it."""
    task, session, now = _ordered(ops)
    back = now + timedelta(hours=14)
    _sweep(ops, back - timedelta(minutes=1))
    _online(ops, back, both=False)
    ops.desk.execute("UPDATE hub.device_presence SET connected_at = %s WHERE device_id = %s", back, str(ops.device.id))
    for after in (timedelta(seconds=20), timedelta(minutes=14)):
        _online(ops, back + after, both=False)
        _sweep(ops, back + after)
        assert _main_sessions(ops, task) == [(session, "idle", None)]
    _online(ops, back + timedelta(minutes=16), both=False)
    _sweep(ops, back + timedelta(minutes=16))
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_a_device_whose_connection_keeps_breaking_holds_no_job_for_good(ops: Ops) -> None:
    """The passes see every break: a new connection, then an outage of a minute, and so on."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    last = now + ABLE + outdated.GRACE + DELIVERY_BOUND
    at, away = now + ABLE + timedelta(minutes=5), False
    while at <= last:
        if away:
            _away(ops, at - timedelta(minutes=1))
        else:
            _connected(ops, at)
        _sweep(ops, at)
        assert _main_sessions(ops, task) == [(session, "idle", None)]
        at, away = at + timedelta(minutes=10), not away
    after = last + timedelta(minutes=1)
    _connected(ops, after)
    _sweep(ops, after)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


@pytest.mark.parametrize("fresh", [True, False], ids=["a fresh connection", "a steady connection"])
def test_an_outage_no_pass_saw_gives_the_session_its_time_again(ops: Ops, fresh: bool) -> None:
    """The time already runs when the device and the hub's passes are both away for five hours. Red on the old state:
    the first pass after them took the hours for a connection that kept breaking, or for time the session had, and
    replaced it before it could take the job."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert order.able_since is not None
    back = now + timedelta(hours=5)
    if fresh:
        _connected(ops, back)
    for after in (timedelta(seconds=20), timedelta(minutes=14)):
        _online(ops, back + after)
        _sweep(ops, back + after)
        assert _main_sessions(ops, task) == [(session, "idle", None)]
    _online(ops, back + timedelta(minutes=16))
    _sweep(ops, back + timedelta(minutes=16))
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_a_report_that_waited_while_its_session_was_replaced_is_refused(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The report reads the old session as the newest one, waits for the audit lock of the pass that replaces it, and
    gets the lock after that pass committed. Red on the old state: it marked the job, whose ID stays the same,
    delivered, and the new session never got it."""
    monkeypatch.setattr(coordinator_notices, "LOCK_WAIT_MS", 10_000)  # the test ends the wait, not the bound
    task, session, now = _ordered(ops)
    order = _state(ops, task).order
    assert order is not None
    job = str(order.id)
    _able(ops, now, both=False)
    later = now + HOUR
    _online(ops, later, both=False)
    online = ops.hub.app.state.hub.config.device_online_seconds
    answers: list[Any] = []
    with ops.hub.pool.connection() as replacing, replacing.transaction():
        assert store.step(replacing, UUID(task), later, None, online_seconds=online, effects=Effects()) is not None
        report = threading.Thread(target=lambda: answers.append(_post(ops, job, session)))
        report.start()
        deadline = time.monotonic() + 10
        blocked = (  # by the audit lock, the first one the report waits for after its read
            "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE wait_event = 'advisory'"
            " AND %s = ANY(pg_catalog.pg_blocking_pids(pid))"
        )
        with ops.hub.pool.connection() as probe:
            probe.autocommit = True
            while probe.execute(blocked, (replacing.info.backend_pid,)).fetchone() == (0,):
                assert report.is_alive()  # it read the old session and waits for the lock, it does not end before
                assert time.monotonic() < deadline
                time.sleep(0.001)
    report.join()
    [answer] = answers
    assert answer.status_code == 404, answer.text
    assert _state(ops, task).waiting
    old, new = _main_sessions(ops, task)
    assert (old[:2], new[1]) == ((session, "stopped"), "requested")
    _session(ops, new[0], "idle")
    assert [(item["id"], item["session_id"]) for item in _jobs(ops)] == [(job, new[0])]
    assert _post(ops, job, new[0]).status_code == 200


def test_a_resume_under_way_keeps_the_time_of_the_session(ops: Ops) -> None:
    """Red on the old state: a pass that met the session while it resumed started its 15 minutes again."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    resumed = now + ABLE + timedelta(minutes=5)
    _ended(ops, session, "resuming", resumed)
    _online(ops, resumed)
    _sweep(ops, resumed)
    assert _main_sessions(ops, task) == [(session, "resuming", None)]
    _ended(ops, session, "suspended", resumed + timedelta(seconds=5))
    later = now + HOUR
    _online(ops, later)
    _sweep(ops, later)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_an_outage_shorter_than_the_bound_never_restarts_the_time(ops: Ops) -> None:
    """A pass runs every minute; the device is lost 10 seconds after one and back 14:55 minutes later, again and again,
    so the first pass that sees it online runs 15:50 after its last contact. Red on the old state: that pass started the
    time again, each time, and the session was never replaced."""
    task, session, now = _ordered(ops)
    start, cycle = now + ABLE, 16
    _able(ops, now)
    bound = int((outdated.GRACE + DELIVERY_BOUND) / timedelta(minutes=1))
    for minute in range(1, bound + 3):
        at, first = start + timedelta(minutes=minute), start + timedelta(minutes=minute // cycle * cycle)
        if minute % cycle == 0:
            _connected(ops, at - timedelta(seconds=55))
            _online(ops, at)
        else:
            _online(ops, at)
            ops.desk.execute(
                "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
                *(first + timedelta(seconds=10), str(ops.device.id)),
            )
        _sweep(ops, at)
        if minute < bound:
            assert _main_sessions(ops, task) == [(session, "idle", None)], minute
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_a_long_resume_never_restarts_the_time(ops: Ops) -> None:
    """The device stays online and each resume takes 16 minutes and fails; one pass meets the session at rest between
    two of them. Red on the old state: the contact stood still during a resume, so the pass started the time again."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    at = now + ABLE
    for _resume in range(3):
        _ended(ops, session, "resuming", at + timedelta(seconds=30))
        for minute in range(1, 17):
            _online(ops, at + timedelta(minutes=minute))
            _sweep(ops, at + timedelta(minutes=minute))
            assert _main_sessions(ops, task) == [(session, "resuming", None)]
        _ended(ops, session, "suspended", at + timedelta(minutes=16, seconds=30))
        at += timedelta(minutes=17)
        _online(ops, at)
        _sweep(ops, at)
        if len(_main_sessions(ops, task)) > 1:
            break
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_a_gap_no_pass_saw_during_a_resume_starts_the_time_again(ops: Ops) -> None:
    """No pass runs for 30 minutes of a resume: the time starts again with the first pass after them, still during the
    resume. Red on the old state: it started only with the first pass at rest, so the session stayed longer."""
    task, session, now = _ordered(ops)
    _able(ops, now)
    start = now + ABLE
    _ended(ops, session, "resuming", start + timedelta(seconds=30))
    for minute, state, sessions in (
        (1, "resuming", 1),
        (31, "resuming", 1),
        (36, "resuming", 1),
        (40, "suspended", 1),  # 40 minutes after the first pass, 9 after the gap
        (47, "suspended", 2),
    ):
        at = start + timedelta(minutes=minute)
        if minute == 40:
            _ended(ops, session, "suspended", at)
        _online(ops, at)
        _sweep(ops, at)
        found = _main_sessions(ops, task)
        assert (len(found), found[0][1]) == (sessions, state if sessions == 1 else "stopped"), minute


@pytest.mark.parametrize(("back", "kept"), [(5, True), (10, False)])
def test_two_outages_between_two_passes_count_by_their_length(ops: Ops, back: int, kept: bool) -> None:
    """The device is lost at 0:10, back at 15:05 or 15:10 and lost again at 15:40; the pass at 16:00 meets it offline.
    Red on the old states: only a device that was online at the pass had come back, so the time ended after a short
    outage too; then one of exactly `DELIVERY_BOUND` kept it."""
    task, _session_id, now = _ordered(ops)
    start, device = now + ABLE, str(ops.device.id)
    _able(ops, now)
    order = _state(ops, task).order
    assert order is not None
    since = order.able_since
    assert since is not None
    lost = "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s"
    for minute in range(1, 16):
        _online(ops, start + timedelta(minutes=minute))
        ops.desk.execute(lost, start + timedelta(seconds=10), device)
        _sweep(ops, start + timedelta(minutes=minute))
    _connected(ops, start + timedelta(minutes=15, seconds=back))
    ops.desk.execute(lost, start + timedelta(minutes=15, seconds=40), device)
    _sweep(ops, start + timedelta(minutes=16))
    order = _state(ops, task).order
    assert order is not None
    assert order.able_since == (since if kept else None)


def test_a_pass_at_the_end_of_a_long_outage_starts_the_time_again(ops: Ops) -> None:
    """The device is lost at 0:10 and back at 15:10, the moment of the pass. Red on the old state: the contact was not
    older than `DELIVERY_BOUND` yet, so the time went on over an outage of that length."""
    task, _session_id, now = _ordered(ops)
    start, device = now + ABLE, str(ops.device.id)
    _able(ops, now)
    for minute in range(1, 16):
        _online(ops, start + timedelta(minutes=minute))
        ops.desk.execute(
            "UPDATE hub.device_presence SET disconnected_at = %s WHERE device_id = %s",
            *(start + timedelta(seconds=10), device),
        )
        _sweep(ops, start + timedelta(minutes=minute))
    back = start + timedelta(minutes=15, seconds=10)
    _connected(ops, back)
    _sweep(ops, back)
    order = _state(ops, task).order
    assert order is not None
    assert order.able_since == back


def _held(ops: Ops, patch: pytest.MonkeyPatch, session: str, case: str, at: datetime) -> str | None:
    """The hold `case` of the session begins at `at`; returns the ID of its operation."""
    if case == "operation":
        operation = str(uuid7())
        ops.desk.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'test.run', 'executing', %s"
            " FROM hub.session WHERE id = %s",
            *(operation, at, session),
        )
        return operation
    if case == "quota":
        ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", at + timedelta(hours=3), session)
    elif case == "credit":
        ops.desk.execute("UPDATE hub.session SET state_reason = 'credit_exhausted' WHERE id = %s", session)
        patch.setattr(credit, "exhausted", lambda *_args: True)
    elif case == "budget":
        ops.desk.execute("UPDATE hub.session SET state_reason = 'budget_exceeded' WHERE id = %s", session)
        patch.setattr(binding, "budget_limit", lambda: Decimal(0))
    else:
        ops.desk.execute(
            "UPDATE hub.device SET runner_version = NULL, runner_below_since = %s WHERE id = %s", at, str(ops.device.id)
        )
    return None


@pytest.mark.parametrize("case", ["operation", "quota", "credit", "budget", "update"])
def test_a_hold_during_a_resume_gives_the_session_its_time_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """The time already runs when the session resumes. The hold begins and ends during the resume, which fails right
    after it. Red on the old state: no hold was judged during a resume, so the first pass at rest replaced the session
    a minute after the hold."""
    task, session, now = _ordered(ops)
    device = str(ops.device.id)
    [(version,)] = ops.desk.rows("SELECT runner_version FROM hub.device WHERE id = %s", device)
    _able(ops, now)
    start = now + ABLE
    _ended(ops, session, "resuming", start + timedelta(seconds=30))
    with monkeypatch.context() as patch:
        held = _held(ops, patch, session, case, start + timedelta(seconds=40))
        for minute in range(1, 21):
            _online(ops, start + timedelta(minutes=minute))
            _sweep(ops, start + timedelta(minutes=minute))
            assert _main_sessions(ops, task) == [(session, "resuming", None)]
    over = start + timedelta(minutes=20, seconds=10)
    if case == "operation":
        ops.desk.execute("UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE id = %s", over, held)
    elif case == "quota":
        ops.desk.execute("UPDATE hub.session SET wait_until = NULL WHERE id = %s", session)
    elif case == "update":
        ops.desk.execute(
            "UPDATE hub.device SET runner_version = %s, runner_below_since = NULL WHERE id = %s", version, device
        )
    _ended(ops, session, "suspended", start + timedelta(minutes=20, seconds=20))
    for minute, sessions in ((21, 1), (35, 1), (37, 2)):
        _online(ops, start + timedelta(minutes=minute))
        _sweep(ops, start + timedelta(minutes=minute))
        assert len(_main_sessions(ops, task)) == sessions, minute


def test_a_resume_that_fails_does_not_restart_the_hour(ops: Ops) -> None:
    task, session, now = _ordered(ops)
    for minute in (20, 50):
        _ended(ops, session, "resuming", now + timedelta(minutes=minute))
        _ended(ops, session, "suspended", now + timedelta(minutes=minute, seconds=5))
    _able(ops, now)
    later = now + HOUR
    _online(ops, later)
    _sweep(ops, later)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_stale_facts_never_restart_the_hour_of_a_job_for_the_rows(ops: Ops) -> None:
    """Review 1 of #4539: a pass with stale facts withdrew the job, and the one that came back waited its hour from the
    start, so a session that never takes its job was never replaced while the base branch moves."""
    task, session, repo, now = _rows_ordered(ops)
    job = _state(ops, task).order
    assert job is not None
    for minute in (20, 40):
        _online(ops, now + timedelta(minutes=minute))
        _sweep(ops, now + timedelta(minutes=minute))  # the facts are older than `hubfacts.MAX_AGE_S`
        order = _state(ops, task).order
        assert order is not None
        assert (order.id, order.at) == (job.id, job.at)
        _rows_kept(ops, repo, now + timedelta(minutes=minute))
    _rows_kept(ops, repo, now + ABLE)
    _able(ops, now)
    able = _state(ops, task).order
    assert able is not None
    assert able.able_since == now + ABLE
    _online(ops, now + ABLE + timedelta(minutes=11))
    _sweep(ops, now + ABLE + timedelta(minutes=11))  # stale again within the last minutes
    hidden = _state(ops, task).order
    assert hidden is not None
    assert (hidden.id, hidden.able_since) == (job.id, able.able_since)
    later = now + HOUR
    _online(ops, later)
    _rows_kept(ops, repo, later)
    _sweep(ops, later)
    old, new = _main_sessions(ops, task)
    assert old[:2] == (session, "stopped")
    order = _state(ops, task).order
    assert order is not None
    assert (order.id, str(order.woken)) == (job.id, new[0])


def test_a_session_is_never_replaced_for_a_job_stale_facts_hide(ops: Ops) -> None:
    """No session is replaced while the job is hidden. After more than 15 hidden minutes it gets its 15 minutes once the
    facts are fresh again, however old the job is by then; a shorter time hidden stops nothing
    (`test_stale_facts_never_restart_the_hour_of_a_job_for_the_rows`)."""
    task, session, repo, now = _rows_ordered(ops)
    _rows_kept(ops, repo, now + ABLE)
    _able(ops, now)
    for minute in range(56, 120, 5):
        _online(ops, now + timedelta(minutes=minute))
        _sweep(ops, now + timedelta(minutes=minute))
    assert _main_sessions(ops, task) == [(session, "idle", None)]
    fresh = now + timedelta(hours=2)
    for minutes in (0, 14, 16):
        at = fresh + timedelta(minutes=minutes)
        _online(ops, at)
        _rows_kept(ops, repo, at)
        _sweep(ops, at)
        assert len(_main_sessions(ops, task)) == (2 if minutes == 16 else 1), minutes


def test_stale_facts_never_restart_the_waits_between_two_starts(ops: Ops) -> None:
    """Review 1 of #4539: the job that came back knew no start before it, so the hub started the next session at once
    instead of after 30, 60 and then 120 minutes; and no session is started for a job stale facts hide."""
    task, session, repo, now = _rows_ordered(ops)
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 1  # the facts are stale: no session could take the job now
    _rows_kept(ops, repo, at)
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 2
    for index, wait in enumerate((30, 60, 120)):
        _ended(ops, _main_sessions(ops, task)[-1][0], "failed", at)
        _sweep(ops, at + timedelta(minutes=wait - 1))  # stale
        _rows_kept(ops, repo, at + timedelta(minutes=wait - 1))
        _sweep(ops, at + timedelta(minutes=wait, seconds=-1))
        assert len(_main_sessions(ops, task)) == 2 + index
        at += timedelta(minutes=wait, seconds=1)
        _sweep(ops, at)
        assert len(_main_sessions(ops, task)) == 3 + index
        order = _state(ops, task).order
        assert order is not None
        assert (str(order.woken), order.starts) == (_main_sessions(ops, task)[-1][0], index + 1)


def test_the_new_session_takes_the_job(ops: Ops) -> None:
    task, _session_id, now = _ordered(ops)
    _able(ops, now, both=False)
    later = now + HOUR
    _online(ops, later, both=False)
    _sweep(ops, later)
    new = _main_sessions(ops, task)[-1][0]
    _session(ops, new, "idle")
    [job] = _jobs(ops)
    assert job["session_id"] == new
    assert _post(ops, job["id"], new).status_code == 200
    assert not _state(ops, task).waiting


def _worked_unreported(ops: Ops, published: MemoryPublisher) -> tuple[str, str, str, datetime]:
    """#3336 at e023c97a (2026-12-27, 15:38:45 to 15:54:48 UTC): the hub ordered a job, the session went
    `working` a second later and `idle` after 2:42 minutes, its work done, and the device never reported the delivery.
    The first job of a head was `quick_checks` then and is Review 1 now (ADR-3486).
    The order lies 46 minutes back, so a report of the test comes after the device was told twice. Returns
    `(task, session, job, time of the order)`."""
    task, session = _on(ops)
    _pull(ops, task)
    now = _now(ops) - timedelta(minutes=46)
    _ended(ops, session, "idle", now)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == machine.REVIEW_1
    _ended(ops, session, "working", now + timedelta(seconds=1))
    _ended(ops, session, "idle", now + timedelta(minutes=2, seconds=42))
    for minute in (16, 46):
        published.clear()
        _sweep(ops, now + timedelta(minutes=minute))
        assert _hinted(published) == [str(ops.device.id)]  # the session that did the work is told the same job again
        assert [(job["id"], job["session_id"]) for job in _jobs(ops)] == [(str(order.id), session)]
    hub = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[0] == "hub"]
    assert (hub[-1]["job"], hub[-1]["reason"]) == (machine.REVIEW_1, "undelivered")
    assert _main_sessions(ops, task) == [(session, "idle", None)]
    return task, session, str(order.id), now


def test_a_job_done_but_never_reported_goes_on_in_its_session_once_the_told_device_reports(
    ops: Ops, published: MemoryPublisher
) -> None:
    """The case of #3336. Red on the old state: the device was told once, after 15 minutes, and never again. Told again
    after 45 minutes, it reports the prompt its session already took (`agent_runner.notices.delivery`). Its turn left no
    review and nobody works on one, so the run ended without its result (`machine._run_ended`) and the hub orders
    Review 1 again in the same session: none starts."""
    task, session, job, now = _worked_unreported(ops, published)
    assert _post(ops, job, session).status_code == 200
    assert not _state(ops, task).waiting
    # the turn ran before the report, so the delivered job holds the next one for `DELIVERY_BOUND` (`store._running`)
    _sweep(ops, now + timedelta(minutes=62))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head, order.delivered_at) == (machine.REVIEW_1, HEAD, None)
    assert [item["session_id"] for item in _jobs(ops)] == [session]
    assert len(_main_sessions(ops, task)) == 1


def test_a_job_done_but_never_reported_goes_to_a_new_session_while_the_device_stays_silent(
    ops: Ops, published: MemoryPublisher
) -> None:
    """The case of #3336 to its end: the device reports nothing, however often it is told. Red on the old state: the
    pull request rested without an end. One hour after the session came to rest a new one gets the job, Review 1 of
    the same head."""
    task, session, job, now = _worked_unreported(ops, published)
    rested = now + timedelta(minutes=2, seconds=42)
    _able(ops, rested, both=False)
    _online(ops, rested + timedelta(hours=1), both=False)
    _sweep(ops, rested + timedelta(hours=1))
    assert len(_main_sessions(ops, task)) == 1  # the bound counts from the rest, not from the order
    later = rested + HOUR
    _online(ops, later, both=False)
    _sweep(ops, later)
    old, new = _main_sessions(ops, task)
    assert (old[:2], new[1:]) == ((session, "stopped"), ("requested", "platform_open_pull"))
    _session(ops, new[0], "idle")
    assert [(item["id"], item["session_id"]) for item in _jobs(ops)] == [(job, new[0])]
    assert _post(ops, job, new[0]).status_code == 200
    _sweep(ops, later + timedelta(minutes=1))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == (machine.REVIEW_1, HEAD)
    assert len(_main_sessions(ops, task)) == 2


@pytest.mark.parametrize(
    ("case", "hold"),
    [
        ("operation", machine.SESSION_BUSY),
        ("quota", machine.SESSION_PAUSED),
        ("credit", machine.SESSION_PAUSED),
        ("budget", machine.SESSION_PAUSED),
        ("held", None),
        ("no_device", machine.NO_DEVICE),
        ("delivered", None),
    ],
)
def test_a_session_with_a_reason_to_rest_stays(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, case: str, hold: str | None
) -> None:
    """An operation of its own, a deliberate pause, a session another writer holds and a workgroup without a free device
    keep the session; its job stays ordered. The job names what keeps it, and the audit has one row of it (ADR-4700)."""
    task, session, now = _ordered(ops)
    later = now + HOUR
    if case == "operation":
        ops.desk.execute(
            "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
            " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, 'test.run', 'executing', %s"
            " FROM hub.session WHERE id = %s",
            *(str(uuid7()), now, session),
        )
    elif case == "quota":
        ops.desk.execute("UPDATE hub.session SET state = 'suspended', wait_until = %s WHERE id = %s", later, session)
    elif case == "credit":
        ops.desk.execute(
            "UPDATE hub.session SET state = 'suspended', state_reason = 'credit_exhausted' WHERE id = %s", session
        )
        monkeypatch.setattr(credit, "exhausted", lambda *_args: True)
    elif case == "budget":
        ops.desk.execute("UPDATE hub.session SET state_reason = 'budget_exceeded' WHERE id = %s", session)
        monkeypatch.setattr(binding, "budget_limit", lambda: Decimal(0))
    elif case == "delivered":
        order = _state(ops, task).order
        assert order is not None
        assert _post(ops, str(order.id), session).status_code == 200
    if case != "delivered":
        _able(ops, now)
    _online(ops, later)
    if case == "no_device":
        ops.desk.execute(  # online, but none takes a new session
            "UPDATE hub.device SET placement_paused_at = %s, placement_pause_reason = 'maintenance',"
            " placement_paused_by = (SELECT owner_id FROM hub.session WHERE id = %s)",
            *(later, session),
        )
    if case == "held":
        with transaction(ops.hub.pool) as other:
            other.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (session,))
            _sweep(ops, later)
    else:
        _sweep(ops, later)
    assert [row[0] for row in _main_sessions(ops, task)] == [session]
    assert _main_sessions(ops, task)[0][1] in store.TURN_ENDED
    order = _state(ops, task).order
    assert order is not None
    assert order.held == hold
    _sweep(ops, later + timedelta(seconds=30))
    named = [row[3]["reason"] for row in audit_rows(ops.desk, "task.mode_driver") if "reason" in row[3]]
    assert [reason for reason in named if reason in machine.TAKE_HOLDS] == ([] if hold is None else [hold])


def test_a_subagent_that_runs_holds_no_replacement(ops: Ops) -> None:
    """ADR-4700. Red on the old state: a session that never took its job stayed as long as any subagent of the task ran,
    and its 15 minutes began again after each of them."""
    task, session, now = _ordered(ops)
    _helper(ops, session, now, profile="development")
    _able(ops, now)
    _online(ops, now + HOUR)
    _sweep(ops, now + HOUR)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


@pytest.mark.parametrize("ordered_led", [False, True], ids=["never led", "switched off after the order"])
@pytest.mark.parametrize("work", ["subagent", "operation"])
def test_where_the_hub_does_not_lead_all_work_of_the_task_keeps_its_session(
    ops: Ops, work: str, ordered_led: bool
) -> None:
    """ADR-4700 holds only while the hub leads: else a subagent that runs, or a pending operation of any session of the
    task, keeps the session without an end, and the job names nothing. Red on the old state: the session was replaced
    after an hour and its running subagent ended, also for a job ordered before the setting was switched off."""
    if not ordered_led:
        lead(ops.desk, enabled=False)
    task, session, now = _ordered(ops)
    lead(ops.desk, enabled=False)
    helper = _helper(ops, session, now, state="working" if work == "subagent" else "idle", profile="development")
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", str(ops.device.id), helper)
    if work == "operation":
        _held(ops, pytest.MonkeyPatch(), helper, "operation", now)
    over = now + machine.CHECKS_WAIT + HOUR
    for at in (now + ABLE, now + HOUR, over - DELIVERY_BOUND, over):
        _online(ops, at)
        _sweep(ops, at)
        assert _main_sessions(ops, task) == [(session, "idle", None)]
        order = _state(ops, task).order
        assert order is not None
        assert (order.leads, order.held, order.able_since) == (ordered_led, None, None)
    ended = "UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE session_id = %s"
    ops.desk.execute(ended, over, helper)
    _ended(ops, helper, "idle", over)
    for minutes, sessions in ((1, 1), (14, 1), (17, 2)):
        _online(ops, over + timedelta(minutes=minutes))
        _sweep(ops, over + timedelta(minutes=minutes))
        assert len(_main_sessions(ops, task)) == sessions, minutes


def test_what_kept_a_session_goes_from_the_job_with_the_session(ops: Ops) -> None:
    """Red on the old state: the job of the new session still named what had kept the one before."""
    task, session, now = _ordered(ops)
    _held(ops, pytest.MonkeyPatch(), session, "operation", now)
    _able(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert order.held == machine.SESSION_BUSY
    _ended(ops, session, "stopped", now + ABLE)
    _online(ops, now + ABLE + timedelta(minutes=11))
    _sweep(ops, now + ABLE + timedelta(minutes=11))
    order = _state(ops, task).order
    assert order is not None
    assert (order.held, str(order.woken)) == (None, _main_sessions(ops, task)[-1][0])
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_a_fix_never_reported_replaces_its_session_beside_work_on_another_pull_request(ops: Ops) -> None:
    """ADR-4700. The device never reports the delivery of a job `fix_checks`, while a subagent that wrote another pull
    request of the task works for three hours. Red on the old state: the session stayed for all of them."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 0 WHERE number = %s", NUMBER + 1)
    helper = _helper(ops, session, now - timedelta(minutes=30), profile="development")
    _wrote(ops, task, helper, repo, number=NUMBER + 1, at=now - timedelta(minutes=5))
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _ended(ops, session, "idle", now)

    def order(at: datetime) -> dict[str, Any]:
        _online(ops, at)
        _rows_kept(ops, repo, at)
        _sweep(ops, at)
        [older] = _driver(ops, task)[store.OTHERS].values()
        found: dict[str, Any] = older["order"]
        return found

    given = order(now)
    assert (given["kind"], given["delivered_at"]) == (machine.FIX_CHECKS, None)
    first = order(now + timedelta(minutes=16))
    assert (first["overdue"], first.get("told", 0)) == (True, 0)  # told as overdue; `told` counts the times after it
    assert order(now + ABLE)["told"] == 1
    assert _main_sessions(ops, task) == [(session, "idle", None)]
    late = order(now + HOUR)
    old, new = _main_sessions(ops, task)
    assert (old[:2], new[1]) == ((session, "stopped"), "requested")
    assert (late["id"], late["woken"]) == (given["id"], new[0])


def test_an_operation_that_never_ends_holds_the_replacement_for_a_bounded_time(ops: Ops) -> None:
    """ADR-4700. Red on the old state: it held the replacement without an end."""
    task, session, now = _ordered(ops)
    _held(ops, pytest.MonkeyPatch(), session, "operation", now)
    over = now + machine.CHECKS_WAIT
    for minutes, sessions in ((-1, 1), (1, 1), (14, 1), (17, 2)):
        _online(ops, over + timedelta(minutes=minutes))
        _sweep(ops, over + timedelta(minutes=minutes))
        assert len(_main_sessions(ops, task)) == sessions, minutes


def test_a_session_whose_quota_wait_just_ended_takes_the_job_in_place(ops: Ops) -> None:
    """The hub lifts the wait before the runner knows: the session gets 15 minutes from then on, and is replaced when it
    still does not take the job. The reason of the pause stays on the session (the watchdog's rule)."""
    task, session, now = _ordered(ops)
    ops.desk.execute(
        "UPDATE hub.session SET state = 'suspended', state_reason = 'model_quota_exhausted', wait_until = %s"
        " WHERE id = %s",
        *(now + timedelta(hours=3), session),
    )
    lifted = now + timedelta(hours=3)
    for minutes, sessions in ((-1, 1), (0, 1), (14, 1), (16, 2)):
        at = lifted + timedelta(minutes=minutes)
        if minutes == 0:
            ops.desk.execute("UPDATE hub.session SET wait_until = NULL WHERE id = %s", session)
        _online(ops, at)
        _sweep(ops, at)
        assert len(_main_sessions(ops, task)) == sessions


@pytest.mark.parametrize("reason", ["credit_exhausted", "budget_exceeded"])
def test_a_stop_that_is_over_holds_no_job(ops: Ops, reason: str) -> None:
    """The reason of a credit or budget stop stays on the session after the credit or the budget is back."""
    task, session, now = _ordered(ops)
    ops.desk.execute("UPDATE hub.session SET state_reason = %s WHERE id = %s", reason, session)
    _able(ops, now)
    _online(ops, now + HOUR)
    _sweep(ops, now + HOUR)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]


def test_sessions_that_keep_ending_are_started_again_at_growing_intervals(ops: Ops) -> None:
    """Red on the old state: one start per job, so the second end left the pull request alone."""
    task, session, now = _ordered(ops)
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 2
    for index, wait in enumerate((30, 60, 120, 120)):
        newest = _main_sessions(ops, task)[-1][0]
        _ended(ops, newest, "failed", at)
        _sweep(ops, at + timedelta(minutes=wait, seconds=-1))
        assert len(_main_sessions(ops, task)) == 2 + index
        at += timedelta(minutes=wait, seconds=1)
        _sweep(ops, at)
        assert len(_main_sessions(ops, task)) == 3 + index
        order = _state(ops, task).order
        assert order is not None
        assert (str(order.woken), order.starts) == (_main_sessions(ops, task)[-1][0], index + 1)
    reasons = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver")]
    assert reasons.count("session_ended") == 5  # each start has its row


def test_sessions_that_keep_ending_are_started_at_the_waits_of_the_task(ops: Ops) -> None:
    """ADR-3486: each start gets the jobs of all pull requests, so a job no session was started for yet starts none
    beside the waits of the others."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _sweep(ops, at)
    assert len(_main_sessions(ops, task)) == 2
    for index, wait in enumerate((30, 60, 120)):
        _ended(ops, _main_sessions(ops, task)[-1][0], "failed", at)
        _sweep(ops, at + timedelta(minutes=wait, seconds=-1))
        assert len(_main_sessions(ops, task)) == 2 + index
        at += timedelta(minutes=wait, seconds=1)
        _sweep(ops, at)
        assert len(_main_sessions(ops, task)) == 3 + index


@pytest.mark.parametrize("closed", [NUMBER, NUMBER + 1], ids=["the older one", "the newest one"])
def test_a_shared_start_counts_for_the_job_that_stays(ops: Ops, closed: int) -> None:
    """The session was started for the jobs of both pull requests and failed, then one of the two is closed: the other
    job waits its 30 minutes, whichever of them the start was made for."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _sweep(ops, at)
    started = _main_sessions(ops, task)[-1][0]
    own = _driver(ops, task)
    assert [state["order"]["woken"] for state in (own, *own[store.OTHERS].values())] == [started] * 2
    reasons = [row[3].get("reason") for row in audit_rows(ops.desk, "task.mode_driver")]
    assert reasons.count("session_ended") == 1  # one start, one row
    _ended(ops, started, "failed", at)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", closed)
    for minutes, sessions in ((12, 2), (29, 2), (31, 3)):
        _sweep(ops, at + timedelta(minutes=minutes))
        assert len(_main_sessions(ops, task)) == sessions


def test_a_job_ordered_after_the_last_end_waits_for_no_failed_start_of_another(ops: Ops) -> None:
    """The session that ended never got the new job, so only `GUARD_AFTER` holds its start, as before ADR-3486."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 0 WHERE number = %s", NUMBER + 1)
    _sweep(ops, now)
    _ended(ops, session, "failed", now)
    at = now + timedelta(minutes=11)
    _sweep(ops, at)
    _ended(ops, _main_sessions(ops, task)[-1][0], "failed", at)
    _sweep(ops, at + timedelta(minutes=12))
    assert len(_main_sessions(ops, task)) == 2  # the job the start was for waits 30 minutes
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 1 WHERE number = %s", NUMBER + 1)
    _sweep(ops, at + timedelta(minutes=13))
    assert len(_main_sessions(ops, task)) == 3


def test_one_new_session_takes_the_undelivered_jobs_of_every_pull_request(ops: Ops) -> None:
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _ended(ops, session, "idle", now)
    _sweep(ops, now)

    def orders() -> list[dict[str, Any]]:
        own = _driver(ops, task)
        return [state["order"] for state in (own, *own[store.OTHERS].values())]

    waiting = [order["id"] for order in orders()]
    assert len(waiting) == 2
    _able(ops, now, both=False)
    assert all(order["able_since"] for order in orders())
    later = now + HOUR
    _online(ops, later, both=False)
    _sweep(ops, later)
    old, new = _main_sessions(ops, task)
    assert (old[0], old[1]) == (session, "stopped")
    _session(ops, new[0], "idle")
    _online(ops, later + timedelta(minutes=1), both=False)
    _sweep(ops, later + timedelta(minutes=1))
    assert len(_main_sessions(ops, task)) == 2  # the job the start was not named for starts no second one
    assert [order["id"] for order in orders() if "able_since" in order] == []
    [job] = _jobs(ops)
    assert (job["session_id"], sorted(job["covers"])) == (new[0], sorted(waiting))
    assert _post(ops, job["id"], new[0], covers=job["covers"]).status_code == 200
    assert all(order["session_id"] == new[0] for order in orders())


def test_a_hand_back_no_session_takes_is_told_again_and_replaces_the_session(
    ops: Ops, core_org: CoreOrg, published: MemoryPublisher
) -> None:
    """The same for the job `hand_back`. Red on the old state: told once more, then left."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "pushed", ELSEWHERE)
    now = _now(ops)
    _ended(ops, session, "idle", now)
    _sweep(ops, now)
    _sweep(ops, now + timedelta(minutes=16))
    published.clear()
    _able(ops, now)
    assert _hinted(published) == [str(ops.device.id)]
    assert _driver(ops, task)[store.OTHERS][KEY]["order"]["told"] == 1
    later = now + HOUR
    _online(ops, later)
    _sweep(ops, later)
    assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]
    assert _driver(ops, task)[store.OTHERS][KEY]["order"]["woken"] == _main_sessions(ops, task)[-1][0]


@pytest.mark.timing
def test_the_pass_that_replaces_a_session_stays_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The whole decision with the end of the old session, the placement and the start (`store.step`), in every one of
    `CALLS` calls (ADR-1191), beside 20,000 ended sessions of other tasks."""
    task, session, now = _ordered(ops)
    owner.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT gen_random_uuid(), gen_random_uuid(), org_id, wg_id, owner_id, device_id, 0, 'stopped', created_at"
        " FROM hub.session, generate_series(1, 20000) WHERE id = %s",
        (session,),
    )
    quiet(migrated_db, "hub.session", "hub.session_transition", "hub.task_mode")
    _able(ops, now)
    later = now + HOUR
    _online(ops, later)
    [(state,)] = ops.desk.rows("SELECT driver_state::text FROM hub.task_mode WHERE task_id = %s", task)
    online = ops.hub.app.state.hub.config.device_online_seconds
    elsewhere, _elsewhere_session = ops.session()
    spent = []
    for _ in range(CALLS):
        # the sessions of the call before move to another task, and a new one rests beside the same job
        fresh = str(uuid7())
        ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE task_id = %s", elsewhere, task)
        ops.desk.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
            " SELECT %s, id, org_id, wg_id, owner_id, %s, 0, 'idle', %s FROM hub.task WHERE id = %s",
            *(fresh, str(ops.device.id), now, task),
        )
        _ended(ops, fresh, "idle", now)
        ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s::jsonb WHERE task_id = %s", state, task)
        started = time.perf_counter()
        with transaction(ops.hub.pool) as connection:
            stepped = store.step(connection, UUID(task), later, None, online_seconds=online, effects=Effects())
        spent.append(time.perf_counter() - started)
        assert stepped is not None
        assert [row[1] for row in _main_sessions(ops, task)] == ["stopped", "requested"]
    print(f"\nstep (a session replaced): max {max(spent) * 1000:.1f} ms over {CALLS} calls")
    assert max(spent) < BOUND_S
