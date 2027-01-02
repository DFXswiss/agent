"""U-HUB-urgency (ADR-1148 sections 6 to 8): `hub.urgency_hold` keeps one row per hold - at most one open row per
session, never deleted - with the audit `session.urgency_held` / `session.urgency_released` (actor hub) and the log
lines `urgency.held` / `urgency.released`; the sweep ends the holds of ended sessions; the reads of the task page, "My
subscriptions" and the metrics."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.details import detail_violation
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.sessions.taskstate import HUB, audit, lock_task
from agent_hub.urgency import rule, store
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _further
from tests.platform.hub.urgency.support import (
    PROGRAMS,
    Figures,
    audits,
    figures_of,
    holds,
    now,
    recorded,
    started,
    subject,
)


@pytest.mark.parametrize("variant", rule.VARIANTS)
def test_a_hold_is_written_audited_and_logged_once(keys: Keys, caplog: pytest.LogCaptureFixture, variant: str) -> None:
    task, session = started(keys)
    found = subject(keys, session, task, urgency="high", **PROGRAMS[variant])
    with caplog.at_level(logging.INFO, logger="agent_hub.scheduler"):
        verdict = recorded(keys, found, 2.979)
    assert verdict.hold
    [row] = holds(keys, session)
    assert row[:3] == ("high", 3.0, variant)
    assert row[3] == pytest.approx(2.979)
    assert row[4:] == (found.now, None, None, None)
    assert audits(keys, session) == [
        (
            "session.urgency_held",
            "hub",
            task,
            session,
            {"urgency": "high", "threshold": 3, "variant": variant, "free_percent": "2.97"},
        )
    ]
    line = f"urgency.held session={session} task={task} urgency=high threshold=3 variant={variant} free=2.97"
    assert line in caplog.text
    # judged again while it holds: nothing new
    assert recorded(keys, found, 1.0).hold
    assert len(holds(keys, session)) == 1
    assert len(audits(keys, session)) == 1
    with keys.hub.pool.connection() as connection:
        opened = store.open_hold(connection, session)
    assert opened is not None
    assert (opened.session_id, opened.task_id, opened.org_id) == (UUID(session), UUID(task), UUID(keys.org))
    assert (opened.urgency, opened.variant) == ("high", variant)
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
    for variant in rule.VARIANTS:
        assert detail_violation("session.urgency_held", {**held, "variant": variant}) is None
    assert detail_violation("session.urgency_held", {**held, "variant": "other"}) == "variant"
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
    with keys.hub.pool.connection() as connection:
        assert store.end_ended(connection, at) == 2
    for session, task in ((stopped, stopped_task), (failed, failed_task)):
        assert holds(keys, session)[0][5:] == (at, "ended", None)
        assert audits(keys, session)[-1][2:] == (
            task,
            session,
            {"cause": "ended", "free_percent": None, "held_seconds": 30},
        )
    assert holds(keys, live)[0][5] is None
    with keys.hub.pool.connection() as connection:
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
    with keys.hub.pool.connection() as connection:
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
    with keys.hub.pool.connection() as connection:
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
    with keys.hub.pool.connection() as connection:
        assert store.end_ended(connection, now(keys)) == 2


def test_the_sweep_ends_the_holds_of_each_task_in_a_transaction_of_its_own(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3: the sweep holds a task row and the lock of the audit chain only for the holds of one task at
    a time - a second connection sees the hold of the first task ended (committed) while the sweep locks the next task,
    and a task that fails is logged and stops no other."""
    found = sorted(_hold_of(keys) for _ in range(3))  # by task, the order of the sweep
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s)", [session for _task, session in found])
    failing = found[1][0]
    seen: list[list[str]] = []

    def lock_seeing(connection: Any, task_id: Any) -> Any:
        ended = keys.rows("SELECT session_id::text FROM hub.urgency_hold WHERE released_at IS NOT NULL ORDER BY 1")
        seen.append([row[0] for row in ended])
        if str(task_id) == failing:
            raise RuntimeError("down")
        return lock_task(connection, task_id)

    monkeypatch.setattr(store, "lock_task", lock_seeing)
    with keys.hub.pool.connection() as connection:
        assert store.end_ended(connection, now(keys)) == 2
    first = found[0][1]
    assert seen == [[], [first], [first]]
    assert [holds(keys, session)[0][6] for _task, session in found] == ["ended", None, "ended"]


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


def _computing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any computation of a figure: the reads only read the stored one (ADR-1191 section 4)."""

    def computed(*_args: Any) -> None:
        raise AssertionError("a read computes the figure")

    monkeypatch.setattr(rule, "org_figures", computed)


def _keep(keys: Keys, at: Any, **free: float | None) -> None:
    """A pass of the job that kept the organization's figures by variant, measured and computed at `at`
    (`store.keep_figures`; a variant not named: no figure)."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        store.keep_figures(connection, [(UUID(keys.org), figures_of(at, **free))], at)


@pytest.mark.parametrize(("variant", "other"), [("fable", "general"), ("openai", "general"), ("general", "openai")])
def test_the_hold_of_a_task(keys: Keys, monkeypatch: pytest.MonkeyPatch, variant: str, other: str) -> None:
    task, session = started(keys)
    _computing(monkeypatch)
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, now(keys)) is None
    held = subject(keys, session, task, **PROGRAMS[variant])
    recorded(keys, held, 5.0)
    with keys.hub.pool.connection() as connection:
        found = store.task_hold(connection, task, now(keys))
    # the decision stores no figure: none is shown until the job's next pass stores one
    assert found == {
        "session_id": session,
        "urgency": "normal",
        "threshold": 6.0,
        "variant": variant,
        "held_since": format_time(held.now),
        "figure": None,
    }
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure") == [(0,)]
    _keep(keys, held.now, **{variant: 5.0})
    with keys.hub.pool.connection() as connection:
        shown = store.task_hold(connection, task, now(keys))
    assert shown is not None
    assert shown["figure"] == {"free_percent": 5.0, "measured_at": format_time(held.now)}
    later = held.now + timedelta(minutes=1)
    # the other variant's figure is not the hold's; a newer computation without a figure shows none
    _keep(keys, later, **{other: 1.0})
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, now(keys))["figure"] is None  # type: ignore[index]
    # an older computation changes nothing, a newer one replaces the stored figure
    _keep(keys, held.now, general=9.0, fable=9.0, openai=9.0)
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, now(keys))["figure"] is None  # type: ignore[index]
    _keep(keys, later, **{other: 1.0, variant: 4.5})
    with keys.hub.pool.connection() as connection:
        again = store.task_hold(connection, task, now(keys))
    assert again is not None
    assert again["figure"] == {"free_percent": 4.5, "measured_at": format_time(later)}
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure") == [(3,)]
    # the urgency and the threshold of the task's current urgency, the one that decides the release; the row keeps the
    # urgency it was held at, and a task that is `urgent` now names no hold
    for urgency, threshold in (("low", 10.0), ("high", 3.0), ("urgent", None)):
        keys.execute("UPDATE hub.task SET urgency = %s WHERE id = %s", urgency, task)
        with keys.hub.pool.connection() as connection:
            shown = store.task_hold(connection, task, now(keys))
        if threshold is None:
            assert shown is None
        else:
            assert shown is not None
            assert (shown["urgency"], shown["threshold"]) == (urgency, threshold)
            assert shown["held_since"] == format_time(held.now)
    assert [row[:2] for row in holds(keys, session)] == [("normal", 6.0)]
    keys.execute("UPDATE hub.task SET urgency = 'normal' WHERE id = %s", task)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    with keys.hub.pool.connection() as connection:
        assert store.task_hold(connection, task, now(keys)) is None


def test_the_holds_of_my_subscriptions(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    _computing(monkeypatch)
    writer = keys.bill.scene.writer.id
    with keys.hub.pool.connection() as connection:
        empty = store.summary_holds(connection, writer, now(keys))
    # an organization that holds no task is left out
    assert empty == {"thresholds": {"low": 10.0, "normal": 6.0, "high": 3.0}, "orgs": []}
    _hold_of(keys)
    with keys.hub.pool.connection() as connection:
        one = store.summary_holds(connection, writer, now(keys))
    # no figure stored yet (the job stores it), then each variant as stored
    assert one["orgs"] == [{"org_id": keys.org, "held": 1, "general": None, "fable": None, "openai": None}]
    _keep(keys, now(keys), general=5.0, fable=5.5, openai=2.5)
    with keys.hub.pool.connection() as connection:
        both = store.summary_holds(connection, writer, now(keys))
    assert both["orgs"] == [{"org_id": keys.org, "held": 1, "general": 5.0, "fable": 5.5, "openai": 2.5}]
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
        assert store.summary_holds(connection, writer, now(keys))["orgs"][0]["held"] == 2
        # a user of no organization
        assert store.summary_holds(connection, uuid7(), now(keys))["orgs"] == []


def test_my_subscriptions_name_the_most_held_organizations_first(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only organizations that hold a task, the most held first, then by ID (the line of "My subscriptions" is
    bounded, section 7 point 3); the workgroups are read only for an organization with an open hold."""
    _computing(monkeypatch)
    read_for: list[UUID] = []
    from agent_hub.attention import read  # noqa: PLC0415 - the function the store imports at its call

    readable_workgroups = read.readable_workgroups

    def counted(connection: Any, org: UUID, user: UUID) -> list[UUID]:
        read_for.append(org)
        return readable_workgroups(connection, org, user)

    monkeypatch.setattr(read, "readable_workgroups", counted)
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
        orgs = store.summary_holds(connection, writer, now(keys))["orgs"]
    assert [(entry["org_id"], entry["held"]) for entry in orgs] == [
        (str(scene), 2),
        (str(first), 1),
        (str(second), 1),
    ]
    assert sorted(read_for, key=str) == sorted([scene, first, second], key=str)


def test_the_figures_are_computed_for_the_organizations_with_an_open_hold(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`live_figures` and `keep_figures` (the sweep): every variant of every organization with a live main session on
    its subscriptions or an open hold of a live session, with the one computation of the summary; the reads then name
    them."""
    _further(keys, keys.bill.scene.writer.id, 95.0)
    assert _sweep(keys, now(keys)) == 0
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure") == [(0,)]
    task, session = _hold_of(keys)
    keys.execute("UPDATE hub.urgency_figure SET free_percent = 1, measured_at = %s", now(keys))
    later = now(keys) + timedelta(seconds=60)
    assert _sweep(keys, later) == 1
    assert keys.rows("SELECT variant, computed_at FROM hub.urgency_figure ORDER BY variant") == [
        ("fable", later),
        ("general", later),
        ("openai", later),
    ]
    with keys.hub.pool.connection() as connection:
        found = store.task_hold(connection, task, now(keys))
        mine = store.summary_holds(connection, keys.bill.scene.writer.id, now(keys))
    assert found is not None
    assert found["session_id"] == session
    assert found["figure"]["free_percent"] == pytest.approx(5.0)
    [org] = mine["orgs"]
    assert (org["org_id"], org["held"]) == (keys.org, 1)
    assert org["general"] == org["fable"] == pytest.approx(5.0)
    assert org["openai"] is None
    # each variant keeps its own figure
    monkeypatch.setattr(rule, "org_figures", lambda *_args: figures_of(later, general=5.0, fable=7.0, openai=2.0))
    assert _sweep(keys, later) == 1
    assert keys.rows("SELECT variant, free_percent FROM hub.urgency_figure ORDER BY variant") == [
        ("fable", 7.0),
        ("general", 5.0),
        ("openai", 2.0),
    ]
    monkeypatch.undo()
    # an organization without any subscription figure: every variant stored as none
    keys.execute("UPDATE hub.urgency_hold SET org_id = %s", uuid7())
    assert _sweep(keys, later) == 1
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure WHERE free_percent IS NULL AND measured_at IS NULL") == [
        (3,)
    ]
    # the hold of a session that ended counts no more
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert _sweep(keys, later) == 0
    # a live main session whose current order is on the organization's subscriptions counts without any hold; one on
    # the owner's own subscription, a subagent and a session that ended do not
    _task, live = started(keys)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'own', '{}', true, %s)",
        live,
        now(keys),
    )
    assert _sweep(keys, later) == 0
    for source in ("shared", "file"):
        keys.execute("UPDATE hub.session_access SET source = %s WHERE session_id = %s", source, live)
        assert _sweep(keys, later) == 1
    keys.execute(
        "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1' WHERE id = %s", session, live
    )
    assert _sweep(keys, later) == 0
    keys.execute("UPDATE hub.session SET depth = 0, parent_session_id = NULL, agent_path = NULL WHERE id = %s", live)
    assert _sweep(keys, later) == 1
    keys.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", live)
    assert _sweep(keys, later) == 0


def test_a_stale_figure_is_never_shown(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1148 section 7: the reads show no kept figure computed `rule.STALE` ago or earlier - the figure of a period
    of holds that ended days ago is never shown for a new one, and a figure the job no longer keeps disappears."""
    _computing(monkeypatch)
    writer = keys.bill.scene.writer.id
    task, session = _hold_of(keys)
    first = now(keys)
    # the job's pass in the first period of holds
    _keep(keys, first, general=1.0, fable=5.0)
    keys.hub.clock.advance(rule.HOLD_MIN.total_seconds())
    assert recorded(keys, replace(subject(keys, session, task), now=now(keys)), 9.0).cause == rule.FIGURE
    # days later a new period of holds begins: the rows of the earlier period are not shown
    keys.hub.clock.advance(3 * 24 * 3600)
    again, held = _hold_of(keys)
    with keys.hub.pool.connection() as connection:
        shown = store.task_hold(connection, again, now(keys))
        mine = store.summary_holds(connection, writer, now(keys))
    assert shown is not None
    assert (shown["session_id"], shown["figure"]) == (held, None)
    assert mine["orgs"] == [{"org_id": keys.org, "held": 1, "general": None, "fable": None, "openai": None}]
    # the job's pass of the new period counts
    _keep(keys, now(keys), general=1.0, fable=5.0)
    with keys.hub.pool.connection() as connection:
        shown = store.task_hold(connection, again, now(keys))
        mine = store.summary_holds(connection, writer, now(keys))
    assert shown is not None
    assert shown["figure"]["free_percent"] == pytest.approx(1.0)
    assert mine["orgs"][0]["general"] == pytest.approx(1.0)
    assert mine["orgs"][0]["fable"] == pytest.approx(5.0)
    # a figure just inside the bound is shown, in both reads, for every hold of the organization
    keys.hub.clock.advance(60)
    _later_task, later = _hold_of(keys)
    inside = now(keys) - rule.STALE + timedelta(seconds=1)
    keys.execute("UPDATE hub.urgency_figure SET computed_at = %s WHERE variant = 'general'", inside)
    with keys.hub.pool.connection() as connection:
        assert store.summary_holds(connection, writer, now(keys))["orgs"][0]["general"] == pytest.approx(1.0)
        assert store.task_hold(connection, _later_task, now(keys))["figure"]["free_percent"] == pytest.approx(1.0)  # type: ignore[index]
    # the second variant follows the same bound
    keys.execute("UPDATE hub.urgency_figure SET computed_at = %s WHERE variant = 'fable'", now(keys) - rule.STALE)
    with keys.hub.pool.connection() as connection:
        assert store.summary_holds(connection, writer, now(keys))["orgs"][0]["fable"] is None
    # one more second, and the first variant is stale too
    keys.hub.clock.advance(1)
    with keys.hub.pool.connection() as connection:
        assert store.summary_holds(connection, writer, now(keys))["orgs"][0]["general"] is None
        assert store.task_hold(connection, _later_task, now(keys))["figure"] is None  # type: ignore[index]
    assert later != held


def test_two_holds_of_one_organization_never_deadlock_with_the_audit_chain(keys: Keys) -> None:
    """ADR-1148 section 6 point 5, in the lock order of every writer today (`taskstate.lock_tasks_sent`: the lock of the
    audit chain, then the task rows): a transaction that audited first and then begins a hold, and another that begins
    a hold in the same organization meanwhile, both finish - the decision writes no row shared across tasks, so the
    second only waits for the audit chain until the first commits, and neither waits beyond a short `lock_timeout`."""
    first_task, first = started(keys)
    second_task, second = started(keys)
    audited = threading.Event()
    errors: list[BaseException] = []
    waiter: list[int] = []

    def waits() -> None:
        """Until the other transaction waits for a lock (`pg_locks`): the first commits then, not after a fixed sleep
        that made the waiting statement a hub statement over the budget (`tests/platform/hub/statement_budget.py`)."""
        deadline = time.monotonic() + 10
        with keys.hub.pool.connection() as probe:
            while (
                not waiter
                or probe.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", waiter).fetchone() is None
            ):
                assert time.monotonic() < deadline, "the other hold never waited for the audit chain"
                time.sleep(0.002)

    def begin(task: str, session: str, *, audit_first: bool) -> None:
        try:
            with keys.hub.pool.connection() as connection, connection.transaction():
                if not audit_first:
                    assert audited.wait(5)
                    waiter.append(connection.info.backend_pid)
                connection.execute("SET LOCAL lock_timeout = '5s'")
                locked = lock_task(connection, task)  # the lock of the audit chain, then the task row
                assert locked is not None
                found = subject(keys, session, task)
                if audit_first:
                    # an earlier write of the same transaction took the lock of the audit chain
                    detail = {"urgency": "normal", "threshold": 6, "variant": "general", "free_percent": "5.00"}
                    target = ("session", UUID(session))
                    audit(
                        connection,
                        HUB,
                        store.HELD,
                        locked,
                        found.now,
                        detail=detail,
                        session_id=UUID(session),
                        target=target,
                    )
                    audited.set()
                    waits()  # the other transaction begins its hold meanwhile and waits for the audit chain
                verdict = rule.judge(connection, found, on=True, figure=Figures(4.0, found.now))
                store.record(connection, locked, found, verdict)
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=begin, args=(first_task, first), kwargs={"audit_first": True}),
        threading.Thread(target=begin, args=(second_task, second), kwargs={"audit_first": False}),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert errors == []
    assert len(holds(keys, first)) == len(holds(keys, second)) == 1
    # the decision wrote no row shared across tasks
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure") == [(0,)]


def _sweep(keys: Keys, at: Any) -> int:
    """What a pass of the sweep stores: the figures computed first (`live_figures`), then kept (`keep_figures`)."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        return store.keep_figures(connection, store.live_figures(connection, at, None), at)


def test_a_hold_is_written_under_the_task_lock_in_the_callers_transaction(keys: Keys) -> None:
    """`record` writes in the caller's transaction: rolled back, nothing is kept."""
    task, session = started(keys)
    found = subject(keys, session, task)
    with keys.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        locked = lock_task(connection, task)
        assert locked is not None
        verdict = rule.judge(connection, found, on=True, figure=Figures(1.0, found.now))
        store.record(connection, locked, found, verdict)
        assert store.open_hold(connection, session) is not None
    assert holds(keys, session) == []
