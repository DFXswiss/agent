"""U-HUB-models (ADR-1148 section 4): the decision of a session's access lays the hold by urgency over the walk.

A held order keeps the walk's access with the wait of the hub's next look and the reason `urgency_hold`, never the
choice of DFX access; its `until` stands while it lies ahead; the hold is written with the order (no second row, no
second audit for an unchanged hold); a release restores the walk's order; a real quota wait wins; a raise of the urgency
through the task route releases at once; the periodic review releases a recovered figure; switched off, every order is
the walk's."""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from importlib.resources import files
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.features import MODEL_ACCESS_ORDER
from agent_hub.features import OPEN_PULL_GUARD, Switches
from agent_hub.models import access, occasions
from agent_hub.models.access import SHARED, Order
from agent_hub.notifications import signals as notifications
from agent_hub.profiles.model import BUILTIN, ORCHESTRATOR
from agent_hub.scheduler import settings
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task
from agent_hub.urgency import jobs, rule, store
from agent_hub.urgency import signals as urgency_signals
from tests.platform.hub import person_waits
from tests.platform.hub.models.candidate_support import PROGRAM, pin
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    FABLE,
    OPUS,
    _child,
    _current,
    _file,
    _files,
    _further,
    _read,
    _session,
    _settings,
    _task,
    org_further,
)
from tests.platform.hub.models.test_choice import _record as _own_record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.urgency.support import kept_as_computed
from tests.platform.hub.urgency.test_task_fields import _put
from tests.platform.hub.usage.support import window

NEXT = rule.HOLD_NEXT
GENERAL, OPENAI = PROGRAMS = ("general", "openai")
"""The variant of the figure a session of the first and of the second agent program draws on: one rule for both."""
SPREAD = access.SPREAD
"""The real bound of the offset (read at import, before `waits_at_the_release` sets it to 0 for each test)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture(autouse=True)
def kept_now(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass of the job `urgency.sweep` right before each decision (`kept_as_computed`)."""
    kept_as_computed(keys, monkeypatch)


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _later(keys: Keys, minutes: float) -> datetime:
    keys.hub.clock.advance(minutes * 60)
    return _now(keys)


def _used(keys: Keys, record: str, used: float) -> None:
    """A new reading of the subscription `record`: its five-hour window `used` percent full."""
    resets = format_time(_now(keys) + timedelta(hours=3))
    [(owner,)] = keys.rows("SELECT owner_id::text FROM hub.credential WHERE id = %s", record)
    _read(keys, record, owner, [window("five_hour", used, resets)], _now(keys))


def _low(keys: Keys, used: float = 95.0, program: str = GENERAL) -> str:
    """The organization's only subscription, `used` percent of its five hours used: the figure is 5 % by default, below
    the threshold of `normal` (6 %). `program`: of the first agent program, released by a member, or of the second one
    (`OPENAI`), which the organization holds."""
    if program == OPENAI:
        record = org_further(keys, keys.bill.scene.admin, None, PROGRAM, primary=True)
    else:
        record = _further(keys, keys.bill.scene.writer.id)
    _used(keys, record, used)
    return record


def _obeying(keys: Keys, device: Actor | None = None, **columns: Any) -> str:
    """A main session of a new task on `device` (default: the scene's) whose runner carries out the access orders."""
    session = _session(keys, device, **columns)
    keys.execute(
        "UPDATE hub.device SET features = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        [MODEL_ACCESS_ORDER],
        session,
    )
    return session


def _running(keys: Keys, program: str) -> str:
    """`_obeying` of a task of either agent program (`PROGRAMS`)."""
    session = _obeying(keys)
    if program == OPENAI:
        pin(keys, session)
    return session


def _placed(keys: Keys, session: str, *, after_answer: bool = True) -> Order | None:
    """The placement's decision (`decide_placed`, as `agent_hub.sessions.lifecycle.place`), under the task row the
    caller of a placement holds; by default as a decision after the answer, which begins and ends holds (a request
    leaves that to the worker: `test_a_request_leaves_the_beginning_of_a_hold_to_the_worker`)."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        task = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]
        assert lock_task(connection, task) is not None
        return access.decide_placed(connection, session, _now(keys), trigger=access.START, after_answer=after_answer)


def _again(keys: Keys, session: str, trigger: str = access.TIMER, *, after_answer: bool = True) -> Effects:
    """A decision made again for the session; by default as one after the answer (`_placed`)."""
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(
            connection,
            [session],  # type: ignore[list-item]
            _now(keys),
            trigger=trigger,
            effects=effects,
            after_answer=after_answer,
        )
    return effects


def _holds(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(urgency, released_at, release_cause)` of every hold of the session, oldest first."""
    return keys.rows(
        "SELECT urgency, released_at, release_cause FROM hub.urgency_hold WHERE session_id = %s ORDER BY held_at, id",
        session,
    )


def _audits(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    return keys.rows(
        "SELECT action, detail FROM hub.audit WHERE session_id = %s AND action LIKE 'session.urgency_%%' ORDER BY seq",
        session,
    )


def _decisions(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(trigger, reason, wait)` of every logged decision of the session."""
    return keys.rows(
        "SELECT trigger, reason, wait FROM hub.access_decision WHERE session_id = %s ORDER BY seq", session
    )


def _waits(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(wait_until, dfx_choice)` of the session's row."""
    return tuple(keys.rows("SELECT wait_until, dfx_choice FROM hub.session WHERE id = %s", session)[0])


def _off(keys: Keys) -> None:
    config: HubConfig = keys.hub.config
    settings.bind(replace(config, features=Switches("stg")))


@pytest.mark.parametrize("program", PROGRAMS)
def test_a_placement_is_held_from_its_start_on_the_walks_access(keys: Keys, program: str) -> None:
    """The held order keeps the walk's access (kind, source, key), waits until the hub's next look, offers no DFX
    access and names the reason; the hold, its audit and the session's wait are written with the order."""
    record = _low(keys, program=program)
    session = _running(keys, program)
    now = _now(keys)
    order = _placed(keys, session)
    assert order == Order("subscription", SHARED, record, now + NEXT, False, rule.REASON)
    current = _current(keys, session)
    assert current[:5] == (1, "subscription", SHARED, record, {"until": format_time(now + NEXT), "dfx_choice": False})
    assert current[5] == {"trigger": access.START, "reason": rule.REASON}
    assert current[6] is True  # a placement that counts: the session is on the subscription, waiting
    assert _decisions(keys, session) == [
        (access.START, rule.REASON, {"until": format_time(now + NEXT), "dfx_choice": False})
    ]
    assert _holds(keys, session) == [("normal", None, None)]
    assert [action for action, _detail in _audits(keys, session)] == ["session.urgency_held"]
    assert _waits(keys, session) == (now + NEXT, False)
    # the order on the wire, as the runner reads it
    with keys.hub.pool.connection() as connection:
        wire = access.orders(connection, [session])[session]
    assert (wire["kind"], wire["source"], wire["subscription_id"], wire["wait"]) == (
        "subscription",
        SHARED,
        record,
        {"until": format_time(now + NEXT), "dfx_choice": False},
    )
    assert wire["cause"]["reason"] == rule.REASON


@pytest.mark.parametrize("program", PROGRAMS)
def test_an_unchanged_hold_records_nothing_and_its_until_stands(keys: Keys, program: str) -> None:
    record = _low(keys, program=program)
    session = _running(keys, program)
    held_at = _now(keys)
    _placed(keys, session)
    # the review within the time of the next look: the same order, nothing recorded, nothing announced
    _later(keys, 5)
    with keys.hub.pool.connection() as connection:
        assert not access.changes(connection, session, _now(keys))
    effects = _again(keys, session)
    assert effects.frames == []
    assert _current(keys, session)[0] == 1
    assert len(_decisions(keys, session)) == 1
    # the next look is due: a new time of the next look, the same hold (no second row, no second audit)
    due = _later(keys, 11)
    _again(keys, session)
    assert _current(keys, session)[:5] == (
        2,
        "subscription",
        SHARED,
        record,
        {"until": format_time(due + NEXT), "dfx_choice": False},
    )
    assert _holds(keys, session) == [("normal", None, None)]
    assert len(_audits(keys, session)) == 1
    assert _waits(keys, session) == (due + NEXT, False)
    assert held_at < due


@pytest.mark.parametrize("program", PROGRAMS)
def test_a_release_restores_the_walks_order(keys: Keys, program: str) -> None:
    record = _low(keys, program=program)
    session = _running(keys, program)
    _placed(keys, session)
    # the figure is back, but the hold has not lasted 15 minutes: it stands
    _used(keys, record, 50.0)
    _later(keys, 5)
    _again(keys, session)
    assert _current(keys, session)[4] is not None
    # then the periodic review releases it: the walk's order without a wait, the session's wait cleared
    released_at = _later(keys, 10)
    assert occasions.review(keys.hub) >= 1
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _current(keys, session)[5]["reason"] is None
    assert _holds(keys, session) == [("normal", released_at, "figure")]
    assert _audits(keys, session)[-1] == (
        "session.urgency_released",
        {"cause": "figure", "free_percent": "50.00", "held_seconds": 900},
    )
    assert _waits(keys, session) == (None, False)
    # nothing further: the next review keeps the order
    assert occasions.review(keys.hub) >= 1
    assert len(_holds(keys, session)) == 1


def test_a_hold_leaves_a_crossed_session_its_record(keys: Keys) -> None:
    """`access.CROSSED_AT`: a session of the second program that ran on the organization's record before the crossing
    rules applied to it keeps that record while the hold by urgency pauses it - at its beginning, at every further look
    and after its release -, although its owner's own record is free and allows no crossing. The mark is no licence
    beyond the hold: used up, the session takes the own record."""
    record = _low(keys, 50.0, OPENAI)
    session = _running(keys, OPENAI)
    _placed(keys, session)
    _own_record(keys, keys.bill.scene.writer.id, PROGRAM)
    keys.execute("UPDATE hub.session_access SET crossed = true WHERE session_id = %s", session)
    crossed = "SELECT crossed FROM hub.session_access WHERE session_id = %s"
    _used(keys, record, 95.0)
    for minutes in (1, 5, 11):
        _later(keys, minutes)
        _again(keys, session)
        held = _current(keys, session)
        assert held[1:4] == ("subscription", SHARED, record)
        assert held[5]["reason"] == rule.REASON
        assert keys.rows(crossed, session) == [(True,)]
    _used(keys, record, 50.0)
    _later(keys, 15)
    _again(keys, session)
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _holds(keys, session)[0][2] == "figure"
    assert keys.rows(crossed, session) == [(True,)]
    _used(keys, record, 100.0)
    _later(keys, 1)
    _again(keys, session)
    assert _current(keys, session)[1:4] == ("subscription", "own", None)
    assert keys.rows(crossed, session) == [(False,)]


def _backfilled(owner: psycopg.Connection[Any], stem: str) -> None:
    """The backfill of the migration `stem` once more, over the rows of this test."""
    text = files("agent_hub.db").joinpath("migrations", f"{stem}.sql").read_text(encoding="utf-8")
    owner.execute(text[text.index("UPDATE hub.session_access") :])


def test_a_session_held_at_the_one_walk_keeps_its_record_through_the_release(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    """The migration `20261228100237_session_access_crossed_held`, run as it is: of the sessions of the second program
    on the organization's record when the one walk was applied it marks the one the hold by urgency paused, which the
    first backfill left out. Its owner holds a free own record and allows no crossing; the session still keeps the
    organization's record at every look and after its release. No mark for a session that waits for the used-up record,
    nor for one held later, which walks anew."""
    record = _low(keys, 100.0, OPENAI)
    waiting = _running(keys, OPENAI)
    _placed(keys, waiting)
    assert _current(keys, waiting)[4] is not None
    assert _current(keys, waiting)[5]["reason"] != rule.REASON
    _later(keys, 1)
    _used(keys, record, 95.0)
    held = _running(keys, OPENAI)
    _placed(keys, held)
    applied_at = _later(keys, 1)
    owner.execute("UPDATE hub.schema_version SET applied_at = %s WHERE version = 20261227164741", (applied_at,))
    _later(keys, 1)
    after = _running(keys, OPENAI)
    _placed(keys, after)
    for session in (held, after):
        assert _current(keys, session)[1:4] == ("subscription", SHARED, record)
        assert _current(keys, session)[5]["reason"] == rule.REASON
    _own_record(keys, keys.bill.scene.writer.id, PROGRAM)
    marked = "SELECT session_id::text FROM hub.session_access WHERE crossed"
    _backfilled(owner, "20261227164741_session_access_crossed")
    assert keys.rows(marked) == []
    _backfilled(owner, "20261228100237_session_access_crossed_held")
    assert keys.rows(marked) == [(held,)]
    for minutes in (5, 11):
        _later(keys, minutes)
        _again(keys, held)
        assert _current(keys, held)[1:4] == ("subscription", SHARED, record)
        assert _current(keys, held)[5]["reason"] == rule.REASON
    _used(keys, record, 50.0)
    _later(keys, 15)
    _again(keys, held)
    assert _current(keys, held)[1:5] == ("subscription", SHARED, record, None)
    assert _holds(keys, held)[0][2] == "figure"
    assert keys.rows(marked) == [(held,)]
    _again(keys, after)
    assert _current(keys, after)[1:4] == ("subscription", "own", None)


@pytest.mark.parametrize("program", PROGRAMS)
def test_the_task_derived_with_the_order_sees_the_hold(keys: Keys, program: str) -> None:
    """The hold is written before the wait of the session: the derivation of the task that a decision made again runs
    with its order (`_written`) reads the hold as it is now - held, then released (ADR-1148 section 7 point 1)."""
    record = _low(keys, 50.0, program)
    session = _running(keys, program)
    _placed(keys, session)
    task = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]

    def attention() -> tuple[Any, ...]:
        return tuple(keys.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)[0])

    _used(keys, record, 95.0)
    _later(keys, 1)
    assert occasions.review(keys.hub) >= 1
    assert attention() == ("blocked", "urgency_hold")
    _used(keys, record, 50.0)
    _later(keys, 15)
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, session)[0][2] == "figure"
    assert attention()[1] != "urgency_hold"


@pytest.mark.parametrize("program", PROGRAMS)
def test_a_real_quota_wait_wins(keys: Keys, program: str) -> None:
    """The subscription is used up: the walk's own wait for its release takes over, the hold ends (`quota_wait`)."""
    record = _low(keys, program=program)
    session = _running(keys, program)
    _placed(keys, session)
    _used(keys, record, 100.0)
    _later(keys, 1)
    _again(keys, session)
    current = _current(keys, session)
    assert current[1:4] == ("subscription", SHARED, record)
    assert current[4] is not None
    assert current[4]["until"] != format_time(_now(keys) + NEXT)  # the release of the subscription, not the next look
    assert current[5]["reason"] is None
    assert _holds(keys, session)[0][2] == "quota_wait"


def test_a_held_order_never_asks_for_an_outage(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1148 section 4 point 1: an order held by the rule waits with the walk's access, so its organization is in no
    outage - neither the placement nor a decision made again for it asks for the organization's state
    (`access.org_outage`); a real quota wait of the same session still does."""
    record = _low(keys)
    session = _obeying(keys)
    asked: list[UUID] = []
    real = access.org_outage

    def counted(connection: Any, org: UUID, now: datetime, platform: Any) -> Any:
        asked.append(org)
        return real(connection, org, now, platform)

    monkeypatch.setattr(access, "org_outage", counted)
    placed = _placed(keys, session)
    assert placed is not None
    assert placed.reason == rule.REASON
    _later(keys, 16)  # the next look is due: the held order is decided and recorded again
    _again(keys, session)
    assert _current(keys, session)[0] == 2
    assert _holds(keys, session) == [("normal", None, None)]
    assert asked == []
    _used(keys, record, 100.0)
    _later(keys, 1)
    _again(keys, session)
    assert _holds(keys, session)[0][2] == "quota_wait"
    assert [str(org) for org in asked] == [keys.org]


def _record(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(category, reason, wait_until)` of the attention record of the session's task."""
    return tuple(
        keys.rows(
            "SELECT a.category, a.reason, a.wait_until FROM hub.task_attention a"
            " JOIN hub.session s ON s.task_id = a.task_id WHERE s.id = %s",
            session,
        )[0]
    )


def _derived(keys: Keys, session: str) -> None:
    """Derive the task and its attention record as the placement's caller does after the decision: a held turn is a
    wait of the task (ADR-4759), so its state is derived with the record."""
    with keys.hub.pool.connection() as connection, connection.transaction():
        task = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0]
        row = lock_task(connection, task)
        assert row is not None
        refresh_task(connection, row, _now(keys), HUB, Effects())


def _frames(effects: Effects) -> list[str]:
    """The names of the browser frames a decision recorded, in order."""
    return [frame for audience, frame, _data, _wg in effects.frames if audience.kind == "org"]


def _quota_wait(keys: Keys) -> tuple[str, str, str]:
    """A session that waits for the release of its used-up further subscription, ten minutes ahead, with its task's
    record derived (`blocked/quota_wait`); `(record, session, resets)`."""
    record = _further(keys, keys.bill.scene.writer.id)
    resets = format_time(_now(keys) + timedelta(minutes=10))
    _read(keys, record, keys.bill.scene.writer.id, [window("five_hour", 100.0, resets)], _now(keys))
    session = _obeying(keys)
    waited = _placed(keys, session)
    assert waited is not None
    assert (waited.wait_until, waited.reason) == (_now(keys) + timedelta(minutes=10), None)
    _derived(keys, session)
    assert _record(keys, session) == ("blocked", "quota_wait", _now(keys) + timedelta(minutes=10))
    return record, session, resets


def test_a_hold_that_takes_over_the_time_of_a_quota_wait_is_recorded(keys: Keys) -> None:
    """The session waits for the release of its used-up subscription, ten minutes ahead. A new reading frees it, but
    the figure stays below the threshold: the hold begins, and its time of the next look is the time the order waits
    for already (`recheck`). The order compares equal - kind, source, key, wait - and the hold alone records it. The
    wait of the session does not change, yet the decision derives the task again and announces it: the record is
    `blocked/urgency_hold` without `wait_until` at once, not after the next look (ADR-1148 section 6 point 4)."""
    record, session, resets = _quota_wait(keys)
    _later(keys, 1)
    _read(keys, record, keys.bill.scene.writer.id, [window("five_hour", 95.0, resets)], _now(keys))
    effects = _again(keys, session)
    assert _current(keys, session)[0] == 2
    assert _current(keys, session)[4] == {"until": resets, "dfx_choice": False}
    assert _current(keys, session)[5]["reason"] == rule.REASON
    assert _holds(keys, session) == [("normal", None, None)]
    assert [action for action, _detail in _audits(keys, session)] == ["session.urgency_held"]
    assert _record(keys, session) == ("blocked", "urgency_hold", None)
    # the session frame once, and the task's frames with its new record
    frames = _frames(effects)
    assert frames.count("session") == 1
    assert "attention" in frames


def test_a_release_that_keeps_the_time_of_a_quota_wait_is_recorded(keys: Keys) -> None:
    """The mirror case: a hold over a quota wait still ahead ends because the subscription is used up again - the
    quota wait takes over with the same time and no choice of DFX access, so the wait of the session stays as it is.
    The decision derives the task again all the same: the record is the quota wait with its time again."""
    record, session, resets = _quota_wait(keys)
    _later(keys, 1)
    _read(keys, record, keys.bill.scene.writer.id, [window("five_hour", 95.0, resets)], _now(keys))
    _again(keys, session)
    assert _record(keys, session) == ("blocked", "urgency_hold", None)
    waits = _waits(keys, session)
    _later(keys, 1)
    _read(keys, record, keys.bill.scene.writer.id, [window("five_hour", 100.0, resets)], _now(keys))
    effects = _again(keys, session)
    assert _holds(keys, session)[0][2] == "quota_wait"
    assert _current(keys, session)[4] == {"until": resets, "dfx_choice": False}
    assert _waits(keys, session) == waits  # the wait of the session did not change
    assert _record(keys, session) == ("blocked", "quota_wait", waits[0])
    assert _frames(effects).count("session") == 1


def test_a_decision_without_a_change_of_the_hold_derives_nothing_more(keys: Keys) -> None:
    """A decision made again whose order and hold stay as they are records nothing and sends no frame."""
    record, session, resets = _quota_wait(keys)
    _later(keys, 1)
    _read(keys, record, keys.bill.scene.writer.id, [window("five_hour", 95.0, resets)], _now(keys))
    _again(keys, session)
    _later(keys, 1)
    assert _frames(_again(keys, session)) == []
    assert _holds(keys, session) == [("normal", None, None)]


def test_a_raised_urgency_releases_at_once_through_the_task_route(keys: Keys) -> None:
    record = _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    _later(keys, 1)
    _urgency(keys, session, "high")
    # 5 % reaches the threshold of `high` (3 %): released at once, by the trigger of the urgency
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _decisions(keys, session)[-1][:2] == (rule.TRIGGER, None)
    assert _holds(keys, session)[0][2] == "urgency"
    assert _waits(keys, session) == (None, False)
    # lowered again: held at once by the same trigger
    _urgency(keys, session, "low")
    cause = _current(keys, session)[5]
    assert (cause["trigger"], cause["reason"]) == (rule.TRIGGER, rule.REASON)
    # what it ran on: the same subscription, released - the hold moves it nowhere
    assert cause["former"] == {"access": "operator", "why": "released", "until": None}
    assert [row[0] for row in _holds(keys, session)] == ["normal", "low"]


def _urgency(keys: Keys, session: str, urgency: str) -> None:
    """`PUT /v1/tasks/{task}/fields` with the urgency, for the task of the session, and the decision it leaves for after
    its answer (`agent_hub.urgency.signals`) run to its end."""
    task = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
    _put(keys, task, urgency=urgency)


def test_a_raise_below_its_threshold_then_a_rising_figure_keeps_the_minimum_hold(keys: Keys) -> None:
    """Held at `normal` at 2 %, raised to `high` (3 %): the hold stands. The figure reaches 3.1 % a minute later: the
    periodic review keeps the hold until it lasted 15 minutes - nobody changed the urgency then -, then the figure ends
    it (cause `figure`, section 3 point 4)."""
    record = _low(keys, 98.0)
    session = _obeying(keys)
    held_at = _now(keys)
    _placed(keys, session)
    _later(keys, 1)
    _urgency(keys, session, "high")
    assert _holds(keys, session) == [("normal", None, None)]
    _used(keys, record, 96.9)
    _later(keys, 1)
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, session) == [("normal", None, None)]
    assert _current(keys, session)[5]["reason"] == rule.REASON
    released_at = _later(keys, 13)
    assert released_at - held_at == rule.HOLD_MIN
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, session) == [("normal", released_at, "figure")]
    assert _audits(keys, session)[-1][1]["cause"] == "figure"
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)


def test_lowered_then_raised_back_releases_at_once_through_the_task_route(keys: Keys) -> None:
    """Held at `normal` at 5 %, the figure reaches 7 %, lowered to `low` (10 %): the hold stands. Raised back to
    `normal`, whose threshold (6 %) 7 % reaches: released at once, before the minimum hold, cause `urgency`."""
    record = _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    _used(keys, record, 93.0)
    _later(keys, 1)
    _urgency(keys, session, "low")
    assert _holds(keys, session) == [("normal", None, None)]
    released_at = _later(keys, 1)
    _urgency(keys, session, "normal")
    assert _holds(keys, session) == [("normal", released_at, "urgency")]
    assert _decisions(keys, session)[-1][:2] == (rule.TRIGGER, None)
    assert _audits(keys, session)[-1][1]["cause"] == "urgency"
    assert _waits(keys, session) == (None, False)


def test_a_raise_to_urgent_releases_at_once_through_the_task_route(keys: Keys) -> None:
    record = _low(keys, 99.0)
    session = _obeying(keys)
    _placed(keys, session)
    released_at = _later(keys, 1)
    _urgency(keys, session, "urgent")
    assert _holds(keys, session) == [("normal", released_at, "urgency")]
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)


def test_a_lowering_never_releases_through_the_task_route(keys: Keys) -> None:
    """Held at `normal`; the figure is back at 50 %, above every threshold. A lowering to `low` within the minimum hold
    releases nothing; the periodic review ends the hold once it lasted 15 minutes (cause `figure`)."""
    record = _low(keys)
    session = _obeying(keys)
    held_at = _now(keys)
    _placed(keys, session)
    _used(keys, record, 50.0)
    _later(keys, 2)
    _urgency(keys, session, "low")
    assert _holds(keys, session) == [("normal", None, None)]
    assert _current(keys, session)[5]["reason"] == rule.REASON
    released_at = _later(keys, 13)
    assert released_at - held_at == rule.HOLD_MIN
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, session) == [("normal", released_at, "figure")]


def test_switched_off_nothing_is_held_and_an_open_hold_ends(keys: Keys) -> None:
    record = _low(keys)
    held = _obeying(keys)
    _placed(keys, held)
    _off(keys)
    # a new session gets exactly the walk's order, as without the rule
    plain = _obeying(keys)
    assert _placed(keys, plain) == Order("subscription", SHARED, record)
    assert _holds(keys, plain) == []
    assert _audits(keys, plain) == []
    # the open hold ends at the next look, and the order is the walk's
    released_at = _later(keys, 1)
    _again(keys, held)
    assert _current(keys, held)[1:5] == ("subscription", SHARED, record, None)
    assert _holds(keys, held) == [("normal", released_at, "switch_off")]
    assert _audits(keys, held)[-1][1]["free_percent"] is None


def test_switched_off_a_decision_reads_nothing_of_the_rule(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1148 section 9 point 2 (ADR-1191 section 6): with the switch off a decision adds no work of the rule - no
    statement of `agent_hub.urgency` (no open hold, no kept figure, no verdict) and no read of the rights profile -,
    for a placement, a decision made again for several sessions and a look of the periodic review alike."""
    record = _low(keys)
    sessions = [_obeying(keys) for _ in range(2)]
    _off(keys)
    asked: list[str] = []

    def refused(name: str) -> Any:
        def call(*_args: Any, **_kwargs: Any) -> Any:
            asked.append(name)
            raise AssertionError(f"{name} while the switch is off")

        return call

    for owner, name in (
        (store, "open_hold"),
        (store, "open_holds"),
        (rule, "judge"),
        (rule, "kept_figure"),
        (access, "_orchestrator"),
    ):
        monkeypatch.setattr(owner, name, refused(name))
    monkeypatch.setattr(rule.Kept, "__call__", refused("Kept"))
    assert [_placed(keys, session) for session in sessions] == [Order("subscription", SHARED, record)] * 2
    _later(keys, 1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, sessions, _now(keys), trigger=access.TIMER, effects=Effects())  # type: ignore[arg-type]
        assert not access.changes(connection, sessions[0], _now(keys))
    assert asked == []
    assert all(_holds(keys, session) == [] for session in sessions)


def test_switched_off_the_job_ends_a_hold_and_releases_its_session(keys: Keys) -> None:
    """ADR-1148 section 9 point 2: a hold left from a time the switch was on is ended by the job `urgency.sweep` while
    the switch is off (cause `switch_off`, audited), and the job decides again for its session at once: the walk's
    order without a wait, the session's wait cleared. The next pass finds nothing to end."""
    record = _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    assert _holds(keys, session) == [("normal", None, None)]
    _off(keys)
    off = SimpleNamespace(
        config=replace(keys.hub.config, features=Switches("stg")), clock=keys.hub.clock, pool=keys.hub.pool
    )
    released_at = _later(keys, 1)
    assert jobs.sweep(off) == 1
    assert _holds(keys, session) == [("normal", released_at, "switch_off")]
    assert _audits(keys, session)[-1] == (
        "session.urgency_released",
        {"cause": "switch_off", "free_percent": None, "held_seconds": 60},
    )
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _current(keys, session)[5]["reason"] is None
    assert _waits(keys, session) == (None, False)
    assert jobs.sweep(off) == 0


def test_switched_off_the_job_ends_each_tasks_holds_in_a_transaction_of_its_own(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 3: with the switch off the job ends the holds of one task and decides again for its sessions in
    a short transaction of its own - a second connection sees the holds of the tasks before it ended (committed) and
    its own still open while the decision runs - and a task that fails is logged and stops no other."""
    _low(keys)
    sessions = [_obeying(keys) for _ in range(3)]
    for session in sessions:
        _placed(keys, session)
    _off(keys)
    off = SimpleNamespace(
        config=replace(keys.hub.config, features=Switches("stg")), clock=keys.hub.clock, pool=keys.hub.pool
    )
    tasks = {
        session: keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0] for session in sessions
    }
    ordered = sorted(sessions, key=lambda session: tasks[session])  # by task, the order of the job
    seen: list[tuple[str, int]] = []
    real = access.decide_again

    def deciding(connection: Any, asked: Any, now: datetime, **kwargs: Any) -> Any:
        [session] = [str(one) for one in asked]
        [(still,)] = keys.rows("SELECT count(*) FROM hub.urgency_hold WHERE released_at IS NULL")
        seen.append((session, int(still)))
        if session == ordered[1]:
            raise RuntimeError("down")
        return real(connection, asked, now, **kwargs)

    monkeypatch.setattr(access, "decide_again", deciding)
    _later(keys, 1)
    assert jobs.sweep(off) == 2
    assert seen == [(ordered[0], 3), (ordered[1], 2), (ordered[2], 2)]
    assert [_holds(keys, session)[0][2] for session in ordered] == ["switch_off", None, "switch_off"]
    assert _current(keys, ordered[0])[5]["reason"] is None
    assert _current(keys, ordered[1])[5]["reason"] == rule.REASON
    assert _current(keys, ordered[2])[5]["reason"] is None


def _task_of(keys: Keys, session: str) -> UUID:
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    return UUID(str(task))


def _after_answer(keys: Keys, session: str) -> None:
    """The decision the signal `urgency.changed` queues on the notification worker, run to its end here."""
    urgency_signals.on_changed_work(_task_of(keys, session), None)(keys.hub)


def test_a_request_leaves_the_beginning_of_a_hold_to_the_worker(keys: Keys) -> None:
    """ADR-1148 section 4 point 4 (rule E-87): a decision inside a request only reads the rule - where a hold would
    begin it leaves the walk's order, writes no hold, no audit and no frame of the rule, and records the signal of
    the task once; the decision after the answer begins the hold with its row and audit."""
    record = _low(keys)
    session = _obeying(keys)
    assert _placed(keys, session, after_answer=False) == Order("subscription", SHARED, record)
    effects = _again(keys, session, after_answer=False)
    assert effects.signals == [(urgency_signals.CHANGED, {"task_id": _task_of(keys, session), "raised_from": "none"})]
    assert _frames(effects) == []
    assert _current(keys, session)[0] == 1  # the walk's order of the placement, unchanged
    assert _holds(keys, session) == []
    assert _audits(keys, session) == []
    _after_answer(keys, session)
    assert _holds(keys, session) == [("normal", None, None)]
    assert [action for action, _detail in _audits(keys, session)] == ["session.urgency_held"]
    assert _current(keys, session)[5]["reason"] == rule.REASON


def test_a_request_records_the_signal_once_per_task(keys: Keys) -> None:
    """Two live main sessions of one task (a task continued on its device), both of which the rule would hold: one
    decision pass inside a request records `urgency.changed` of the task once, not once per session; the worker's
    pass then begins both holds. Each placement in reading mode carries no `effects`, so it records nothing."""
    _low(keys)
    first = _obeying(keys)
    second = str(uuid7())
    keys.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " SELECT %s, task_id, org_id, wg_id, owner_id, device_id, 0, 'idle', created_at FROM hub.session"
        " WHERE id = %s",
        second,
        first,
    )
    for session in (first, second):
        assert _placed(keys, session, after_answer=False) is not None
    effects = Effects()
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, [UUID(first), UUID(second)], _now(keys), trigger=access.TIMER, effects=effects)
    assert effects.signals == [(urgency_signals.CHANGED, {"task_id": _task_of(keys, first), "raised_from": "none"})]
    assert _holds(keys, first) == _holds(keys, second) == []
    _after_answer(keys, first)
    assert _holds(keys, first) == _holds(keys, second) == [("normal", None, None)]


def test_a_request_leaves_the_end_of_a_hold_to_the_worker(keys: Keys) -> None:
    """ADR-1148 section 4 point 4: where a hold would end, a decision inside a request keeps the held order as it is
    and writes nothing of the rule; the decision after the answer ends the hold (cause `figure`) and clears the
    session's wait."""
    record = _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    _used(keys, record, 50.0)
    _later(keys, 16)
    before = _current(keys, session)
    effects = _again(keys, session, after_answer=False)
    assert _current(keys, session) == before
    assert _holds(keys, session) == [("normal", None, None)]
    assert len(_audits(keys, session)) == 1
    assert effects.frames == []
    assert effects.signals == [(urgency_signals.CHANGED, {"task_id": _task_of(keys, session), "raised_from": "none"})]
    _after_answer(keys, session)
    assert _holds(keys, session)[0][2] == "figure"
    assert _current(keys, session)[4] is None
    assert _waits(keys, session) == (None, False)


def test_a_request_respects_an_open_hold_without_a_write(keys: Keys) -> None:
    """A hold that stands is kept by a decision inside a request as by every decision: the held order stays, nothing
    of the rule is written and no signal is recorded (the steady case)."""
    _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    before = _current(keys, session)
    _later(keys, 5)
    effects = _again(keys, session, after_answer=False)
    assert _current(keys, session) == before
    assert _holds(keys, session) == [("normal", None, None)]
    assert len(_audits(keys, session)) == 1
    assert (effects.frames, effects.signals) == ([], [])


def test_switched_off_a_request_records_nothing_and_reads_nothing(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1148 section 9 point 2: with the switch off a decision inside a request reads nothing of the rule, also for
    an order still held - it stays as it is, no signal is recorded, and the job `urgency.sweep` ends its hold."""
    _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    before = _current(keys, session)
    _off(keys)

    def refused(*_args: Any) -> Any:
        raise AssertionError("the rule is read while the switch is off")

    monkeypatch.setattr(store, "open_holds", refused)
    monkeypatch.setattr(rule, "judge", refused)
    _later(keys, 1)
    effects = _again(keys, session, after_answer=False)
    assert _current(keys, session) == before
    assert _holds(keys, session) == [("normal", None, None)]
    assert (effects.frames, effects.signals) == ([], [])


def test_a_pass_reads_the_open_holds_once_and_the_profile_only_below_a_threshold(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1148 section 4 point 1 (ADR-1191 section 6): with the switch on, a decision made again for several sessions
    reads the open holds of all of them in one statement, and the rights profile (whether a session is the hosted
    orchestrator after all) only for a session the rule holds - the figure (5 %) is below the threshold of `normal`
    (6 %), not below the one of `high` (3 %)."""
    record = _low(keys)
    below = [_obeying(keys) for _ in range(2)]
    above = _obeying(keys)
    _task(keys, above, urgency="high")
    sessions = [*below, above]
    for session in sessions:
        _placed(keys, session)
    statements: list[list[str]] = []
    profiles: list[str] = []
    real_holds, real_profile = store.open_holds, access._orchestrator

    def holds_counted(connection: Any, wanted: Any) -> Any:
        statements.append(sorted(str(session) for session in wanted))
        return real_holds(connection, wanted)

    def profile_counted(connection: Any, facts: access.Facts) -> bool:
        profiles.append(str(facts.session))
        return real_profile(connection, facts)

    monkeypatch.setattr(store, "open_holds", holds_counted)
    monkeypatch.setattr(access, "_orchestrator", profile_counted)
    _later(keys, 16)  # the next look of the held sessions is due: each is decided and recorded again
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, sessions, _now(keys), trigger=access.TIMER, effects=Effects())  # type: ignore[arg-type]
    assert statements == [sorted(sessions)]
    assert sorted(profiles) == sorted(below)
    assert all(_holds(keys, session) == [("normal", None, None)] for session in below)
    assert _holds(keys, above) == []
    assert _current(keys, above)[1:5] == ("subscription", SHARED, record, None)


def test_sessions_the_rule_never_holds(keys: Keys) -> None:
    """A subagent, the hosted orchestrator (also without an organization whose subscriptions serve it), a runner
    that does not obey and an `urgent` task: the walk's order."""
    record = _low(keys)
    parent = _obeying(keys)
    _placed(keys, parent)
    child = _child(keys, parent)
    assert _placed(keys, child) == Order("subscription", SHARED, record)
    orchestrator = _obeying(keys)
    _task(keys, orchestrator, agent_profile=json.dumps(BUILTIN[ORCHESTRATOR].as_json()))
    assert _placed(keys, orchestrator) == Order("subscription", SHARED, record)
    reviewer = _obeying(keys)
    _task(keys, reviewer, agent_profile=json.dumps({**BUILTIN[ORCHESTRATOR].as_json(), "name": "review"}))
    assert _placed(keys, reviewer) == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)
    urgent = _obeying(keys)
    _task(keys, urgent, urgency="urgent")
    assert _placed(keys, urgent) == Order("subscription", SHARED, record)
    other = _session(keys)
    keys.execute("UPDATE hub.device SET features = %s", [])
    assert _placed(keys, other) == Order("subscription", SHARED, record)
    for session in (child, orchestrator, urgent, other):
        assert _holds(keys, session) == []


def _open_pull(keys: Keys, session: str, *, waits: str | None = None) -> None:
    """An open pull request of a listed core repository that the session's task created (ADR-1137, ADR-1517)."""
    [(task, org)] = keys.rows("SELECT task_id::text, org_id::text FROM hub.session WHERE id = %s", session)
    repo = str(uuid7())
    keys.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        org,
        f"invented-org/core-{repo}",
    )
    keys.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, 41, 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(),"
        " 'draft', true, false, false, now(), 'reconcile')",
        str(uuid7()),
        org,
        repo,
        "c" * 40,
    )
    if waits is not None:
        person_waits.wait(keys, login=waits, repo_id=repo)
    keys.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, 41, %s, 'created', 'operation', %s, now())",
        str(uuid7()),
        org,
        repo,
        task,
        str(uuid7()),
    )


def test_a_task_working_on_an_open_pull_request_is_never_held(keys: Keys) -> None:
    """ADR-1517 section 6, "Never paused" (the owner's order of 2026-12-19): while `open_pull_guard` is on, the main
    session of a task that works on an open pull request waiting for no person gets the walk's order below the
    threshold; a pull request that waits for a person gives no exemption."""
    record = _low(keys)
    working = _obeying(keys)
    _open_pull(keys, working)
    assert _placed(keys, working) == Order("subscription", SHARED, record)
    assert _holds(keys, working) == []
    waiting = _obeying(keys)
    _open_pull(keys, waiting, waits="owner-login")
    assert _placed(keys, waiting) == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)


def test_an_open_hold_ends_with_the_cause_open_pull(keys: Keys) -> None:
    """A held session whose task then works on an open pull request is released by the next decision with the cause
    `open_pull` (`hub.urgency_hold.release_cause`, audited `session.urgency_released` with the figure), its wait
    cleared."""
    record = _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    assert _holds(keys, session) == [("normal", None, None)]
    _open_pull(keys, session)
    released_at = _later(keys, 16)
    _again(keys, session)
    assert _holds(keys, session) == [("normal", released_at, "open_pull")]
    action, detail = _audits(keys, session)[-1]
    assert (action, detail["cause"], detail["held_seconds"]) == ("session.urgency_released", "open_pull", 960)
    assert detail["free_percent"] is not None
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _waits(keys, session) == (None, False)


def test_switched_off_the_guard_gives_no_exemption(keys: Keys) -> None:
    """With `open_pull_guard` off (the quota pause on) a task with an open pull request is held as any other."""
    config: HubConfig = keys.hub.config
    settings.bind(replace(config, features=replace(config.features, on=config.features.on - {OPEN_PULL_GUARD})))
    record = _low(keys)
    session = _obeying(keys)
    _open_pull(keys, session)
    assert _placed(keys, session) == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)
    assert _holds(keys, session) == [("normal", None, None)]


def test_the_variant_of_a_session_on_a_fable_model(keys: Keys) -> None:
    _low(keys)
    fable = _obeying(keys)
    _task(keys, fable, model_id=FABLE)
    assert _placed(keys, fable).wait_until is not None  # type: ignore[union-attr]
    opus = _obeying(keys)
    _task(keys, opus, model_id=OPUS)
    assert _placed(keys, opus).wait_until is not None  # type: ignore[union-attr]
    variants = keys.rows(
        "SELECT session_id::text, variant FROM hub.urgency_hold WHERE session_id = ANY(%s)", [fable, opus]
    )
    assert dict(variants) == {fable: "fable", opus: "general"}


def test_the_figure_counts_the_operators_pool_of_a_granted_organization(keys: Keys) -> None:
    """The verified platform state reaches the rule (`Facts.verified`): a session of a granted organization on a
    subscription of the operator's pool is held by that subscription's figure. A snapshot of a token file an earlier
    hub kept, nearly unused, changes nothing: it is no subscription."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys, writer)
    _settings(keys, "subscription")
    _files(keys, device, _file("max-01", 1, fetched_at=format_time(_now(keys))))
    record = _further(keys, writer, orgs=[], pool=True)
    _used(keys, record, 96)
    session = _obeying(keys, device)
    assert _placed(keys, session) == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)
    assert _holds(keys, session) == [("normal", None, None)]


def test_without_a_platform_reader_the_kept_figure_still_decides(keys: Keys) -> None:
    """`Facts.verified` absent: the rule still reads the kept figure, through a pass without a platform state."""
    record = _low(keys)
    session = _obeying(keys)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, session, _now(keys), keys.hub.config.platform_root_key)
        assert facts is not None
        assert facts.urgency == "normal"
        assert facts.verified is not None
        bare = replace(facts, verified=None)
        reader = access.Reader(connection, bare, keys.hub.config.model_catalog, bare.org)
        walked = Order("subscription", SHARED, record)
        subject = access._subject(connection, bare, reader, None, walked)
        order, verdict = access._over(connection, bare, subject, walked)
        # `_once`: the pass made for the bare facts carries no platform state and stays for every look
        made = bare.verified
        assert made is not None
        assert made(connection) is None
        assert access._once(bare) is made
    assert verdict is not None
    assert verdict.hold
    assert order == Order("subscription", SHARED, record, _now(keys) + NEXT, False, rule.REASON)


def test_a_batch_reads_each_organizations_kept_figure_once_and_computes_none(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1148 section 1 point 4 (ADR-1191 section 4): a decision computes no figure; a decision made again for
    several sessions of one organization reads its kept figure once, and so does a pass a caller brings
    (`platform_once`)."""
    _low(keys)
    sessions = [_obeying(keys) for _ in range(3)]
    for session in sessions:
        _placed(keys, session)
    monkeypatch.undo()  # the real `Kept`, reading the row the job keeps
    settings.bind(keys.hub.config)
    with keys.hub.pool.connection() as connection, connection.transaction():
        figures = rule.org_figures(connection, UUID(keys.org), _now(keys), None)
        store.keep_figures(connection, [(UUID(keys.org), figures)], _now(keys))

    def computed(*_args: Any) -> None:
        raise AssertionError("a decision computes the figure")

    read: list[Any] = []
    call = rule.Kept.__call__

    def counted(self: rule.Kept, connection: Any, org: Any, now: datetime, variant: str) -> Any:
        read.append((id(self), org))
        return call(self, connection, org, now, variant)

    monkeypatch.setattr(rule, "org_figures", computed)
    monkeypatch.setattr(rule.Kept, "__call__", counted)
    _later(keys, 1)
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, sessions, _now(keys), trigger=access.TIMER, effects=Effects())  # type: ignore[arg-type]
    assert len({pass_ for pass_, _org in read}) == 1  # one pass, one memo of the kept rows
    assert all(_holds(keys, session) == [("normal", None, None)] for session in sessions)
    once = access.platform_once(keys.hub.config.platform_root_key)
    read.clear()
    with keys.hub.pool.connection() as connection, connection.transaction():
        for session in sessions:
            access.decide_again(connection, [session], _now(keys), trigger=access.TIMER, effects=None, verified=once)  # type: ignore[list-item]
    assert {pass_ for pass_, _org in read} == {id(once.figures)}


def test_a_pass_is_kept_and_a_reader_is_wrapped_once(keys: Keys) -> None:
    """`_pass`: the caller's pass itself; a bare way to read the state becomes a pass that reads it once."""
    once = access.platform_once(keys.hub.config.platform_root_key)
    assert access._pass(once, b"") is once
    read: list[int] = []

    def reader(_connection: Any) -> None:
        read.append(1)

    wrapped = access._pass(reader, b"")
    assert isinstance(wrapped, access.Pass)
    with keys.hub.pool.connection() as connection:
        assert wrapped(connection) is None
        assert wrapped(connection) is None
    assert read == [1]


def test_a_lost_decision_of_an_urgency_change_takes_effect_through_the_review(keys: Keys) -> None:
    """ADR-1148 section 4 point 3: the decision a change of the urgency leaves for after the answer never runs (the
    notification worker has no context, as before the hub bound it, or the hub restarted). The periodic review judges
    the held sessions at their tasks' current urgency: a raise to `urgent` ends the hold at its next pass (cause
    `urgency`), a raise whose threshold the figure reaches ends it by the figure once the minimum hold passed."""
    notifications.bind(None)
    _low(keys)  # 5 percent: below `normal` (6), at `high` (3) or above
    urgent, other = _obeying(keys), _obeying(keys)
    held_at = _now(keys)
    _placed(keys, urgent)
    _placed(keys, other)
    _later(keys, 1)
    for session, urgency in ((urgent, "urgent"), (other, "high")):
        task = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
        response = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"urgency": urgency})
        assert response.status_code == 200, response.text
    notifications.wait()
    # the decision was lost: both holds stand
    assert _holds(keys, urgent) == _holds(keys, other) == [("normal", None, None)]
    released_at = _later(keys, 1)
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, urgent) == [("normal", released_at, "urgency")]
    assert _holds(keys, other) == [("normal", None, None)]
    released_at = _later(keys, 13)
    assert released_at - held_at == rule.HOLD_MIN
    assert occasions.review(keys.hub) >= 1
    assert _holds(keys, other) == [("normal", released_at, "figure")]


def _spread(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real bound of the offset past a release (the hub suites set it to 0, `waits_at_the_release`)."""
    monkeypatch.setattr(access, "SPREAD", SPREAD)


def _offset_session(keys: Keys) -> tuple[str, timedelta]:
    """A session of `_obeying` with its own offset (`access.offset`) of at least 4 seconds, so the looks inside it are
    apart: the offset is spread evenly over `SPREAD`, about one session in 30 has a shorter one and is left aside."""
    while True:
        session = _obeying(keys)
        own = access.offset(session)
        if own >= timedelta(seconds=4):
            return session, own


def test_with_the_real_offset_a_hold_stands_until_the_session_is_released(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1148 section 4 point 2 with the offset of ADR-818 section 6: the next look of a held order carries the
    session's own offset; a look before it records nothing; a release by the figure at the next look, while the session
    still waits for its offset, leaves it held - order, reason, open row, attention record and task answer - and the
    first look past the offset ends the hold (cause `figure`, counted to that moment)."""
    _spread(monkeypatch)
    record = _low(keys)
    session, own = _offset_session(keys)
    held_at = _now(keys)
    assert _placed(keys, session) == Order("subscription", SHARED, record, held_at + NEXT + own, False, rule.REASON)
    assert _waits(keys, session) == (held_at + NEXT + own, False)
    # a look before the next one records nothing
    _later(keys, 5)
    _again(keys, session)
    assert len(_decisions(keys, session)) == 1
    # the figure is back; the hub's next look comes while the session still waits for its offset: held
    _used(keys, record, 50.0)
    keys.hub.clock.advance((held_at + NEXT + own / 2 - _now(keys)).total_seconds())
    _again(keys, session)
    assert len(_decisions(keys, session)) == 1
    assert _holds(keys, session) == [("normal", None, None)]
    assert _current(keys, session)[4] == {"until": format_time(held_at + NEXT + own), "dfx_choice": False}
    _derived(keys, session)
    assert _record(keys, session)[:2] == ("blocked", "urgency_hold")
    task = keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
    assert keys.bill.scene.writer.browser.get(f"/v1/tasks/{task}").json()["urgency_hold"]["session_id"] == session
    # past the offset the hold ends, at that moment
    released_at = _later(keys, (own / 2 + timedelta(seconds=1)).total_seconds() / 60)
    _again(keys, session)
    assert _holds(keys, session) == [("normal", released_at, "figure")]
    assert _audits(keys, session)[-1][1]["held_seconds"] == int((released_at - held_at).total_seconds())
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _waits(keys, session) == (None, False)


def test_with_the_real_offset_a_raise_releases_at_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1148 section 3 point 3: a raise whose threshold the figure reaches ends the hold at once, also while the
    session waits for its own offset past the hub's next look - the offset never delays the release of a raise."""
    _spread(monkeypatch)
    record = _low(keys)
    session, own = _offset_session(keys)
    held_at = _now(keys)
    _placed(keys, session)
    keys.hub.clock.advance((held_at + NEXT + own / 2 - _now(keys)).total_seconds())
    _urgency(keys, session, "high")
    assert _holds(keys, session) == [("normal", _now(keys), "urgency")]
    assert _current(keys, session)[1:5] == ("subscription", SHARED, record, None)
    assert _waits(keys, session) == (None, False)


def test_a_decision_writes_no_stored_figure(keys: Keys) -> None:
    """ADR-1148 section 6 point 5: a decision that begins or ends a hold writes no row shared across tasks - the
    organization's stored figure is the job's alone."""
    _low(keys)
    session = _obeying(keys)
    _placed(keys, session)
    assert _holds(keys, session) == [("normal", None, None)]
    _later(keys, 1)
    _urgency(keys, session, "urgent")
    assert _holds(keys, session)[0][2] == "urgency"
    assert keys.rows("SELECT count(*) FROM hub.urgency_figure") == [(0,)]
