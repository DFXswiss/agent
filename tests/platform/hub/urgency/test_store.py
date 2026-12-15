"""U-HUB-urgency (ADR-1148 sections 6 to 8): `hub.urgency_hold` keeps one row per hold - at most one open row per
session, never deleted - with the audit `session.urgency_held` / `session.urgency_released` (actor hub) and the log
lines `urgency.held` / `urgency.released`; the sweep ends the holds of ended sessions; the reads of the task page, "My
subscriptions" and the metrics."""

from __future__ import annotations

import logging
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.details import detail_violation
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.sessions.taskstate import lock_task
from agent_hub.subscriptions.summary import OrgFigure
from agent_hub.urgency import rule, store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.urgency.support import (
    Figures,
    audits,
    figure_at,
    holds,
    no_platform,
    now,
    recorded,
    started,
    subject,
)


def test_a_hold_is_written_audited_and_logged_once(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    task, session = started(keys)
    found = subject(keys, session, task, urgency="high", fable=True)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        verdict = recorded(keys, found, 2.979)
    assert verdict.hold
    [row] = holds(keys, session)
    assert row[:3] == ("high", 3.0, "fable")
    assert row[3] == pytest.approx(2.979)
    assert row[4:] == (found.now, None, None, None)
    assert audits(keys, session) == [
        (
            "session.urgency_held",
            "hub",
            task,
            session,
            {"urgency": "high", "threshold": 3, "variant": "fable", "free_percent": "2.97"},
        )
    ]
    assert f"urgency.held session={session} task={task} urgency=high threshold=3 variant=fable free=2.97" in caplog.text
    # judged again while it holds: nothing new
    assert recorded(keys, found, 1.0).hold
    assert len(holds(keys, session)) == 1
    assert len(audits(keys, session)) == 1
    with keys.hub.pool.connection() as connection:
        opened = store.open_hold(connection, session)
    assert opened is not None
    assert (opened.session_id, opened.task_id, opened.org_id) == (UUID(session), UUID(task), UUID(keys.org))
    assert (opened.urgency, opened.variant) == ("high", "fable")
    assert opened.held_at == opened.measured_at == found.now


def test_a_release_ends_the_row_and_a_new_hold_adds_one(keys: Keys, caplog: pytest.LogCaptureFixture) -> None:
    task, session = started(keys)
    found = subject(keys, session, task)
    recorded(keys, found, 5.0)
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds() + 0.5)
    later = replace(found, now=now(keys))
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert recorded(keys, later, 7.5).cause == "figure"
    [row] = holds(keys, session)
    assert row[5:7] == (later.now, "figure")
    assert row[7] == pytest.approx(7.5)
    assert audits(keys, session)[-1][0::4] == (
        "session.urgency_released",
        {"cause": "figure", "free_percent": "7.50", "held_seconds": 900},
    )
    assert f"urgency.released session={session} task={task} cause=figure free=7.50 held_s=900" in caplog.text
    with keys.hub.pool.connection() as connection:
        assert store.open_hold(connection, session) is None
    # a release without a figure keeps none
    keys.hub.clock.advance(1)
    again = replace(found, now=now(keys))
    assert recorded(keys, again, 1.0).hold
    keys.hub.clock.advance(1)
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        assert recorded(keys, replace(found, now=now(keys)), None).cause == "no_figure"
    assert [row[6] for row in holds(keys, session)] == ["figure", "no_figure"]
    assert holds(keys, session)[1][7] is None
    assert audits(keys, session)[-1][4] == {"cause": "no_figure", "free_percent": None, "held_seconds": 1}
    assert "cause=no_figure free=- held_s=1" in caplog.text


def test_a_release_with_a_time_before_the_hold_ends_it_at_its_start(keys: Keys) -> None:
    """A caller may carry a time read before it took the task's lock (a raise that waited for the row while the review
    began the hold): the end is the hold's start, never before it (`released_at >= held_at`), held 0 seconds."""
    task, session = started(keys)
    found = subject(keys, session, task)
    keys.hub.clock.advance(5)
    assert recorded(keys, replace(found, now=now(keys)), 5.0).hold
    [(held_at,)] = keys.rows("SELECT held_at FROM hub.urgency_hold WHERE session_id = %s", session)
    # the raise to `urgent` decided with the time it read before the hold began
    assert recorded(keys, replace(found, urgency="urgent"), 5.0).cause == "urgency"
    [row] = holds(keys, session)
    assert row[4:7] == (held_at, held_at, "urgency")
    assert audits(keys, session)[-1][4] == {"cause": "urgency", "free_percent": None, "held_seconds": 0}


def test_one_open_row_per_session_and_no_delete(keys: Keys) -> None:
    task, session = started(keys)
    recorded(keys, subject(keys, session, task), 1.0)
    held = now(keys)
    with pytest.raises(psycopg.errors.UniqueViolation), keys.hub.pool.connection() as connection:
        connection.execute(
            f"INSERT INTO hub.urgency_hold ({store.COLUMNS}) VALUES (%s, %s, %s, %s, 'low', 10, 'general', 1, %s, %s)",
            (uuid7(), session, task, keys.org, held, held),
        )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), keys.hub.pool.connection() as connection:
        connection.execute("DELETE FROM hub.urgency_hold")
    with pytest.raises(psycopg.errors.CheckViolation), keys.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.urgency_hold SET release_cause = 'figure'")  # an end without its time


@pytest.mark.parametrize(
    ("value", "text"), [(5.979, "5.97"), (6.0, "6.00"), (0.004, "0.00"), (100.0, "100.00"), (9.999, "9.99")]
)
def test_a_figure_in_the_audit_is_cut_off_text(value: float, text: str) -> None:
    assert store.percent_text(value) == text
    detail = {"cause": "figure", "free_percent": text, "held_seconds": 0}
    assert detail_violation("session.urgency_released", detail) is None


def test_the_audit_details_fit_their_schemas() -> None:
    held = {"urgency": "normal", "threshold": 6, "variant": "general", "free_percent": "5.97"}
    assert detail_violation("session.urgency_held", held) is None
    assert detail_violation("session.urgency_held", {**held, "urgency": "urgent"}) == "urgency"
    assert detail_violation("session.urgency_held", {**held, "free_percent": 5.97}) == "free_percent"
    released = {"cause": "ended", "free_percent": None, "held_seconds": 3}
    assert detail_violation("session.urgency_released", released) is None
    for cause in rule.CAUSES:
        assert detail_violation("session.urgency_released", {**released, "cause": cause}) is None
    assert detail_violation("session.urgency_released", {**released, "cause": "manual"}) == "cause"
    assert detail_violation("session.urgency_released", {**released, "held_seconds": -1}) == "held_seconds"


def _hold_of(keys: Keys, **columns: Any) -> tuple[str, str]:
    """A main session of the scene held now (normal urgency, 5 percent); `(task, session)`."""
    task, session = started(keys, **columns)
    assert recorded(keys, subject(keys, session, task), 5.0).hold
    return task, session


def test_the_sweep_ends_the_holds_of_ended_sessions(keys: Keys) -> None:
    stopped_task, stopped = _hold_of(keys)
    failed_task, failed = _hold_of(keys)
    _live_task, live = _hold_of(keys)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", stopped)
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", failed)
    keys.hub.clock.advance(30)
    at = now(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert store.end_ended(connection, at) == 2
    for session, task in ((stopped, stopped_task), (failed, failed_task)):
        assert holds(keys, session)[0][5:] == (at, "ended", None)
        assert audits(keys, session)[-1][2:] == (
            task,
            session,
            {"cause": "ended", "free_percent": None, "held_seconds": 30},
        )
    assert holds(keys, live)[0][5] is None
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert store.end_ended(connection, at) == 0


def test_the_sweep_ends_a_hold_that_began_after_its_time_with_the_others(keys: Keys) -> None:
    """A clock stepped back: one hold began after the sweep's time; it ends at its start (held 0 seconds) and does not
    keep the other ended hold from ending."""
    early_task, early = _hold_of(keys)
    at = now(keys)
    keys.hub.clock.advance(30)
    late_task, late = _hold_of(keys)
    [(late_at,)] = keys.rows("SELECT held_at FROM hub.urgency_hold WHERE session_id = %s", late)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s)", [early, late])
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert store.end_ended(connection, at) == 2
    assert holds(keys, early)[0][5:7] == (at, "ended")
    assert holds(keys, late)[0][5:7] == (late_at, "ended")
    assert audits(keys, late)[-1][2:] == (late_task, late, {"cause": "ended", "free_percent": None, "held_seconds": 0})
    assert audits(keys, early)[-1][4]["held_seconds"] == 0
    assert early_task != late_task


def test_a_hold_the_review_released_after_the_sweeps_read_is_not_ended_twice(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep reads the open holds of ended sessions without a lock and locks their tasks afterwards. A decision
    of the periodic review that picked the session while it still lived releases the hold in that gap (cause `figure`,
    committed): the sweep's end then changes no row - one release audit, one log line, a count of 0."""
    task, session = _hold_of(keys)
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds())
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    released = replace(subject(keys, session, task), now=now(keys))

    def lock_after_the_review(connection: Any, task_id: Any) -> Any:
        # the review's own transaction, between the sweep's read and its lock of the task
        assert recorded(keys, released, 50.0).cause == "figure"
        return lock_task(connection, task_id)

    monkeypatch.setattr(store, "lock_task", lock_after_the_review)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert store.end_ended(connection, now(keys)) == 0
    assert [row[6] for row in holds(keys, session)] == ["figure"]
    assert [action for action, *_rest in audits(keys, session)] == ["session.urgency_held", "session.urgency_released"]
    assert audits(keys, session)[-1][4]["cause"] == "figure"


def test_the_sweep_locks_each_task_once(keys: Keys) -> None:
    """Two ended sessions of one task: its row is locked once, both holds end."""
    task, first = _hold_of(keys)
    second = str(uuid7())
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'stopped', created_at FROM hub.session"
        " WHERE id = %s",
        second,
        first,
    )
    recorded(keys, subject(keys, second, task), 4.0)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", first)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert store.end_ended(connection, now(keys)) == 2


def test_the_counts_per_urgency(keys: Keys) -> None:
    with keys.hub.pool.connection() as connection:
        assert store.open_counts(connection) == store.totals(connection) == {"low": 0, "normal": 0, "high": 0}
    _hold_of(keys)
    _task, ended = _hold_of(keys)
    task, session = started(keys)
    recorded(keys, subject(keys, session, task, urgency="low"), 9.0)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", ended)
    # a hold that ended: the switch went off
    high_task, high = started(keys)
    held = subject(keys, high, high_task, urgency="high")
    recorded(keys, held, 1.0)
    keys.hub.clock.advance(1)
    assert recorded(keys, replace(held, now=now(keys)), 1.0, on=False).cause == "switch_off"
    with keys.hub.pool.connection() as connection:
        # the gauge counts the open holds of live sessions, the counter every hold so far
        assert store.open_counts(connection) == {"low": 1, "normal": 1, "high": 0}
        assert store.totals(connection) == {"low": 1, "normal": 2, "high": 1}


def test_the_hold_of_a_task(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[UUID, bool]] = []
    figure: list[OrgFigure | None] = [None]
    state: Any = object()

    def org_figure(_connection: Any, org: UUID, _now: Any, platform: Any, fable: bool) -> OrgFigure | None:
        assert platform is state
        asked.append((org, fable))
        return figure[0]

    monkeypatch.setattr(rule, "org_figure", org_figure)
    task, session = started(keys)
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, now(keys), state) is None
    held = subject(keys, session, task, fable=True)
    recorded(keys, held, 5.0)
    at = now(keys)
    with keys.hub.pool.connection() as connection:
        found = store.task_hold(connection, task, at, state)
        assert found == {
            "session_id": session,
            "urgency": "normal",
            "threshold": 6.0,
            "variant": "fable",
            "held_since": format_time(held.now),
            "figure": None,
        }
        figure[0] = figure_at(4.5, held.now)
        again = store.task_hold(connection, task, at, state)
        assert again is not None
        assert again["figure"] == {"free_percent": 4.5, "measured_at": format_time(held.now)}
    assert asked == [(UUID(keys.org), True), (UUID(keys.org), True)]
    # the urgency and the threshold of the task's current urgency, the one that decides the release; the row keeps the
    # urgency it was held at, and a task that is `urgent` now names no hold (and reads no figure)
    for urgency, threshold in (("low", 10.0), ("high", 3.0), ("urgent", None)):
        keys.execute("UPDATE hub.task SET urgency = %s WHERE id = %s", urgency, task)
        with keys.hub.pool.connection() as connection:
            shown = store.task_hold(connection, task, at, state)
        if threshold is None:
            assert shown is None
        else:
            assert shown is not None
            assert (shown["urgency"], shown["threshold"]) == (urgency, threshold)
            assert shown["held_since"] == format_time(held.now)
    assert len(asked) == 4
    assert [row[:2] for row in holds(keys, session)] == [("normal", 6.0)]
    keys.execute("UPDATE hub.task SET urgency = 'normal' WHERE id = %s", task)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, at, state) is None


def test_the_holds_of_my_subscriptions(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[UUID] = []

    def org_figures(_connection: Any, org: UUID, _now: Any, _platform: Any) -> tuple[OrgFigure | None, None]:
        asked.append(org)
        return figure_at(5.5, now(keys)), None

    monkeypatch.setattr(rule, "org_figures", org_figures)
    writer = keys.bill.scene.writer.id
    with keys.hub.pool.connection() as connection:
        empty = store.summary_holds(connection, writer, now(keys), None)
    # an organization that holds no task is left out, and no figure of it is read
    assert empty == {"thresholds": {"low": 10.0, "normal": 6.0, "high": 3.0}, "orgs": []}
    assert asked == []
    _hold_of(keys)
    with keys.hub.pool.connection() as connection:
        one = store.summary_holds(connection, writer, now(keys), None)
    assert one["orgs"] == [{"org_id": keys.org, "held": 1, "general": 5.5, "fable": None}]
    assert asked == [UUID(keys.org)]
    task, first = _hold_of(keys)
    # a second held session of the same task counts the task once
    second = str(uuid7())
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'working', created_at FROM hub.session"
        " WHERE id = %s",
        second,
        first,
    )
    recorded(keys, subject(keys, second, task), 4.0)
    _ended_task, ended = _hold_of(keys)
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", ended)
    with keys.hub.pool.connection() as connection:
        assert store.summary_holds(connection, writer, now(keys), None)["orgs"][0]["held"] == 2
        # a user of no organization
        assert store.summary_holds(connection, uuid7(), now(keys), None)["orgs"] == []


def test_my_subscriptions_name_the_most_held_organizations_first(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only organizations that hold a task, the most held first, then by ID (the line of "My subscriptions" is
    bounded, section 7 point 3)."""
    monkeypatch.setattr(rule, "org_figures", lambda *_args: (None, None))
    scene = UUID(keys.org)
    # three more organizations of the user: two hold one task each (ordered by ID), one holds none
    first, second, idle = sorted((UUID(uuid7()), UUID(uuid7()), UUID(uuid7())), key=str)
    monkeypatch.setattr(
        store,
        "member_orgs",
        lambda _connection, _user: [SimpleNamespace(id=org) for org in (second, idle, scene, first)],
    )
    writer = keys.bill.scene.writer.id
    # each further organization has a workgroup the writer reads, as a member, and its held tasks are there
    readable: dict[UUID, str | None] = {scene: None}
    for org in (first, second, idle):
        readable[org] = str(uuid7())
        keys.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " SELECT %s, private, %s, created_by, created_at, 0, 'h' FROM hub.org WHERE id = %s",
            org,
            readable[org],
            keys.org,
        )
        keys.execute(
            "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", readable[org], org
        )
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user',"
            " 'member', 0)",
            org,
            writer,
        )
        keys.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)",
            readable[org],
            writer,
        )
    for org, count in ((scene, 2), (second, 1), (first, 1)):
        for _ in range(count):
            task, session = started(keys)
            if readable[org] is not None:
                keys.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", readable[org], task)
            assert recorded(keys, subject(keys, session, task, org=org), 5.0).hold
    with keys.hub.pool.connection() as connection:
        orgs = store.summary_holds(connection, writer, now(keys), None)["orgs"]
    assert [(entry["org_id"], entry["held"]) for entry in orgs] == [
        (str(scene), 2),
        (str(first), 1),
        (str(second), 1),
    ]


def test_the_reads_through_the_real_figure(keys: Keys) -> None:
    """Without a stand-in: the task page and "My subscriptions" name the organization's figure of the summary."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    task, session = _hold_of(keys)
    with keys.hub.pool.connection() as connection:
        found = store.task_hold(connection, task, now(keys), None)
        mine = store.summary_holds(connection, keys.bill.scene.writer.id, now(keys), None)
    assert found is not None
    assert found["session_id"] == session
    assert found["figure"]["free_percent"] == pytest.approx(5.0)
    [org] = mine["orgs"]
    assert (org["org_id"], org["held"]) == (keys.org, 1)
    assert org["general"] == org["fable"] == pytest.approx(5.0)


def test_a_hold_is_written_under_the_task_lock_in_the_callers_transaction(keys: Keys) -> None:
    """`record` writes in the caller's transaction: rolled back, nothing is kept."""
    task, session = started(keys)
    found = subject(keys, session, task)
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        locked = lock_task(connection, task)
        assert locked is not None
        verdict = rule.judge(connection, found, on=True, platform=no_platform, figure=Figures(1.0, found.now))
        store.record(connection, locked, found, verdict)
        assert store.open_hold(connection, session) is not None
    assert holds(keys, session) == []
