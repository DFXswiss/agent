"""U-HUB-models (KONZEPT E-73, ADR-818 section 6): a fact a runner reports about a model access - an observation, a
refusal of its order, a reading of a subscription - makes the hub decide again for the sessions
concerned, but never inside the outbox push that reports it. The push holds the lock of the audit chain (its events
are stored first, an earlier item wrote an audit row), a decision made again locks the task rows of other sessions,
and every other writer of a session takes the task row first: the handler keeps the fact and one open row per session
(`agent_hub.models.pending`), which the notification worker decides right after the answer, one session per
transaction of its own (in a test at once after the call, `tests.platform.hub.conftest.inline_decisions`). Through the
real route
`POST /v1/device/outbox` and a real PostgreSQL; the locks are read from `pg_locks`."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits, occasions
from agent_hub.models import outbox as handlers
from agent_hub.models.access import SHARED, Order
from agent_hub.scheduler import settings
from agent_hub.sessions import taskstate
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Json
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    LATER,
    _candidates,
    _current,
    _decide,
    _file,
    _further,
    _log,
    _session,
)
from tests.platform.hub.models.test_choice import _record
from tests.platform.hub.models.test_quotas import _grant_operator_subscriptions
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.outbox.support import item
from tests.platform.hub.usage.support import window

HELD = (
    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted"
    " AND pid = pg_catalog.pg_backend_pid() AND objid = %s::bigint::oid),"
    " (SELECT virtualtransaction FROM pg_catalog.pg_locks WHERE locktype = 'virtualxid'"
    " AND pid = pg_catalog.pg_backend_pid())"
)
"""Whether the transaction of a connection holds the lock of the audit chain, and which transaction it is."""


@dataclass
class Watch:
    """What the locks looked like on the way of a reported fact."""

    pushed: list[bool] = field(default_factory=list)
    """For each handler that left a decision: its push held the lock of the audit chain then."""
    locked: list[tuple[str, bool]] = field(default_factory=list)
    """Each task row a decision locked for the first time in its transaction, and whether that transaction held the
    lock of the audit chain already."""
    known: set[tuple[str, str]] = field(default_factory=set)

    def late(self) -> list[str]:
        """The task rows locked after the lock of the audit chain."""
        return [task for task, audit in self.locked if audit]


@pytest.fixture(autouse=True)
def unbound() -> Iterator[None]:
    """No test binds the configuration: the decision after a push binds what it needs itself."""
    settings.unbind()
    yield
    settings.unbind()


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> Watch:
    seen = Watch()
    leave, lock, lock_all = handlers._again, taskstate.lock_task, taskstate.lock_tasks

    def again(pushed: Any, trigger: str, sessions: Sequence[UUID]) -> None:
        row = pushed.connection.execute(HELD, (AUDIT_LOCK,)).fetchone()
        seen.pushed.append(bool(row[0]))
        leave(pushed, trigger, sessions)

    def note(connection: Any, tasks: Sequence[Any]) -> None:
        audit, transaction = connection.execute(HELD, (AUDIT_LOCK,)).fetchone()
        for task in sorted(str(task_id) for task_id in tasks):
            # a row this transaction holds already is locked again for its content only: nobody can be waited for
            if (transaction, task) not in seen.known:
                seen.known.add((transaction, task))
                seen.locked.append((task, bool(audit)))

    def lock_task(connection: Any, task_id: Any) -> Any:
        note(connection, [task_id])
        return lock(connection, task_id)

    def lock_rows(connection: Any, tasks: Sequence[UUID]) -> Any:
        note(connection, tasks)
        return lock_all(connection, tasks)

    monkeypatch.setattr(handlers, "_again", again)
    monkeypatch.setattr(access, "lock_task", lock_task)
    monkeypatch.setattr(access, "lock_rows", lock_rows)
    return seen


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _placed(keys: Keys, device: Actor | None = None) -> tuple[str, Order]:
    """A session on `device` whose order a runner carries out, decided now."""
    session = _session(keys, device)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _two_on_one(keys: Keys) -> tuple[str, str, str, str]:
    """Two sessions of two tasks on one subscription, and a further free one: the sessions, the subscription they run
    on and the other one. The choice (KONZEPT E-73) gives the second session the first subscription too only while that
    has more free quota with one session counted than the other one with none."""
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 65)
    one, _order = _placed(keys)
    other, _order = _placed(keys)
    compared = _candidates(keys, other)
    figures = [(compared[key]["free"], compared[key]["placements"], compared[key]["rank"]) for key in (first, second)]
    assert figures == [(80, 1, 40), (35, 0, 35)]
    assert (_current(keys, one)[3], _current(keys, other)[3]) == (first, first)
    return one, other, first, second


def _task(keys: Keys, session: str) -> str:
    return str(keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0])


def _report(keys: Keys, sender: Actor, *facts: tuple[str, Json]) -> list[tuple[str, str | None]]:
    """One push of `sender`: an audit row first - the push holds the lock of the audit chain from then on, as it
    does after its events - and then the facts, in order; `(status, error)` of each fact."""
    meter = keys.bill.meter
    alert = meter.outbox.audit(
        meter.next_seq(sender), "runner.alert", {"alert": "vm_budget_exceeded", "value": 2}, target_kind="device"
    )
    items = [item(meter.next_seq(sender), kind, body) for kind, body in facts]
    response = meter.outbox.push(alert, *items, device=sender)
    assert response.status_code == 200, response.text
    first, *results = response.json()["results"]
    assert first["status"] == "ok"
    return [(result["status"], result.get("error")) for result in results]


def _observation(keys: Keys, session: str, status: str) -> tuple[str, Json]:
    keys.hub.clock.advance(61)  # past the grace after the order
    return "access_observation", {"session_id": session, "seq": 1, "status": status, "at": format_time(_now(keys))}


def _reconciled(published: MemoryPublisher) -> list[str]:
    """The devices that got the hint `reconcile`, in order."""
    return [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"]


def test_an_observation_and_a_refusal_decide_after_the_push_committed(
    keys: Keys, watch: Watch, published: MemoryPublisher
) -> None:
    writer = keys.bill.scene.writer.id
    first, second, third = _further(keys, writer, 20), _further(keys, writer, 25), _further(keys, writer, 30)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    published.clear()
    # the provider refused the subscription the session runs on: it is blocked in the push, the session moves after it
    assert _report(keys, keys.device, _observation(keys, session, "403")) == [("ok", None)]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert _log(keys, session)[-1][1] == "observation"
    assert watch.pushed == [True]  # the handler ran while its push held the lock of the audit chain
    assert watch.locked == [(_task(keys, session), False)]  # and the task row was locked in a transaction without it
    assert _reconciled(published) == [keys.device.id]
    # the runner's own check refuses the new order: kept in the push, decided again after it
    refusal = ("access_refused", {"session_id": session, "seq": 2, "reason": "sealed_use"})
    assert _report(keys, keys.device, refusal) == [("ok", None)]
    assert _current(keys, session)[:4] == (3, "subscription", SHARED, third)
    assert _log(keys, session)[-1][1] == "refusal"
    assert watch.pushed == [True, True]
    assert watch.late() == []
    assert _reconciled(published) == [keys.device.id] * 2
    # an order the hub never made is refused as before, and leaves nothing to decide
    unknown = ("access_refused", {"session_id": session, "seq": 9, "reason": "sealed_use"})
    assert _report(keys, keys.device, unknown) == [("rejected", "not_found")]
    assert len(watch.pushed) == 2
    assert len(_log(keys, session)) == 3


def test_two_facts_of_one_push_lock_their_task_rows_after_the_push(keys: Keys, watch: Watch) -> None:
    """Two sessions of two tasks on one subscription and two facts in the same push: inside the push the decisions
    of the first fact would hold the lock of the audit chain while the second fact waited for a task row. After the
    commit each session of a fact is decided in a transaction of its own (`agent_hub.models.pending.decide`), which
    takes the audit lock right before its task row (`taskstate.lock_tasks_sent`)."""
    one, other, _first, second = _two_on_one(keys)
    refusal = ("access_refused", {"session_id": other, "seq": 1, "reason": "sealed_use"})
    assert _report(keys, keys.device, _observation(keys, one, "403"), refusal) == [("ok", None)] * 2
    # both leave the blocked subscription with the observation; the refusal finds the new order and keeps it
    assert (_current(keys, one)[:4], _current(keys, other)[:4]) == ((2, "subscription", SHARED, second),) * 2
    assert [row[1] for row in _log(keys, other)] == ["start", "observation"]
    assert watch.pushed == [True, True]
    # the observation locked both task rows - each session's decision in a transaction of its own after the push
    # (`pending.decide`): its task lock finds the audit chain's lock free and takes it right before the row
    # (`taskstate.lock_tasks_sent`), so no task row is locked after the audit lock. The refusal changes no order any
    # more: its session is looked at without a lock
    tasks = sorted([_task(keys, one), _task(keys, other)])
    assert sorted(watch.locked) == [(tasks[0], False), (tasks[1], False)]
    assert watch.late() == []


def test_a_reading_decides_after_the_push_committed(keys: Keys, watch: Watch) -> None:
    meter, writer = keys.bill.meter, keys.bill.scene.writer.id
    meter.desk.online(meter.low)
    first, second = _further(keys, writer, 20, fetched=_now(keys)), _further(keys, writer, 25, fetched=_now(keys))
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    keys.hub.clock.advance(1)
    body = meter.quota_body(writer, window("five_hour", 100, format_time(LATER)), fetched=format_time(_now(keys)))
    assert _report(keys, meter.low, ("quota", {**body, "subscription_id": first})) == [("ok", None)]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert _log(keys, session)[-1][1] == "reading"
    assert (watch.pushed, watch.late()) == ([True], [])
    # a reading that concerns no session leaves nothing for after the push
    body = meter.quota_body(writer, window("five_hour", 30, format_time(LATER)), fetched=format_time(_now(keys)))
    assert _report(keys, meter.low, ("quota", {**body, "subscription_id": first})) == [("ok", None)]
    assert len(_log(keys, session)) == 2
    assert len(watch.locked) == 1


def test_a_snapshot_of_the_token_files_of_an_earlier_runner_decides_nothing(keys: Keys, watch: Watch) -> None:
    """The item `operator_quota` is accepted and dropped (ADR-538, amended 2026-12-27): it stores no reading, leaves no
    row to decide and moves no session, whatever it says of the files."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _grant_operator_subscriptions(keys)
    record = _further(keys, writer, 40, fetched=_now(keys))
    session, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, record)
    waiting = _session(keys, device)  # without an order: a session a new access could serve
    for used in (1, 100):
        keys.hub.clock.advance(1)
        taken = format_time(_now(keys))
        body = {"at": taken, "subscriptions": [_file("max-01", used, fetched_at=taken)]}
        assert _report(keys, device, ("operator_quota", body)) == [("ok", None)]
    assert keys.rows("SELECT count(*) FROM hub.access_pending") == [(0,)]
    assert keys.rows("SELECT count(*) FROM hub.operator_quota") == [(0,)]
    assert (len(_log(keys, session)), len(_log(keys, waiting))) == (1, 0)
    assert _current(keys, session)[:4] == (1, "subscription", SHARED, record)
    assert (watch.pushed, watch.locked) == ([], [])


def test_a_decision_that_fails_after_the_push_keeps_the_fact_and_the_other_decisions(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The push is committed before the hub decides again: a decision that fails never turns the stored fact into an
    error of the push, and the decisions of the other sessions are still made."""
    writer = keys.bill.scene.writer.id
    one, other, first, second = _two_on_one(keys)
    real, fails = access.decide_again, ["the hub's own state"]

    def decide_again(connection: Any, sessions: Sequence[UUID], now: datetime, **options: Any) -> list[UUID]:
        if [str(session) for session in sessions] == [one] and fails:
            raise RuntimeError(fails.pop())
        return real(connection, sessions, now, **options)

    monkeypatch.setattr(access, "decide_again", decide_again)
    refusal = ("access_refused", {"session_id": other, "seq": 1, "reason": "sealed_use"})
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        assert _report(keys, keys.device, _observation(keys, one, "403"), refusal) == [("ok", None)] * 2
    failed = [record.getMessage() for record in caplog.records if "pending_failed" in record.getMessage()]
    assert failed == [f"access.pending_failed session={one} trigger=observation error=RuntimeError"]
    # the block is kept; the decision of the first session failed, so it has its order still, and the decisions of
    # the other session were made: it moved with the observation, and the refusal kept its new order
    with keys.hub.pool.connection() as connection:
        held = limits.of(connection, first, _now(keys))
    assert held is not None
    assert held.kind == limits.BLOCKED
    assert _current(keys, one)[:4] == (1, "subscription", SHARED, first)
    assert _current(keys, other)[:4] == (2, "subscription", SHARED, second)
    assert _log(keys, other)[-1][1] == "observation"
    # the next fact about the access decides again for the session that was left
    keys.hub.clock.advance(1)
    meter = keys.bill.meter
    meter.desk.online(meter.low)
    body = meter.quota_body(writer, window("five_hour", 100, format_time(LATER)), fetched=format_time(_now(keys)))
    assert _report(keys, meter.low, ("quota", {**body, "subscription_id": first})) == [("ok", None)]
    assert _current(keys, one)[:4] == (2, "subscription", SHARED, second)
    assert _log(keys, one)[-1][1] == "reading"


def test_the_periodic_job_decides_for_a_refused_own_subscription_whose_decision_failed(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, published: MemoryPublisher
) -> None:
    """A session on its owner's own subscription is on no access another fact or the review of the organization's
    subscriptions would decide for. When the decision after the push of its refusal fails, the periodic job makes it
    in its next pass: the refusal was kept as a limit made after the session's order."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, "claude_subscription")
    session, order = _placed(keys)
    assert order == Order("subscription", "own")
    keys.hub.clock.advance(1)

    def decide_again(*_args: Any, **_options: Any) -> list[UUID]:
        raise RuntimeError("the hub's own state")

    refusal = ("access_refused", {"session_id": session, "seq": 1, "reason": "unreadable"})
    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        patch.setattr(access, "decide_again", decide_again)
        assert _report(keys, keys.device, refusal) == [("ok", None)]
    failed = [record.getMessage() for record in caplog.records if "pending_failed" in record.getMessage()]
    assert failed == [f"access.pending_failed session={session} trigger=refusal error=RuntimeError"]
    # the refusal is kept, the session has the refused order still
    with keys.hub.pool.connection() as connection:
        assert limits.refused(connection, limits.own_key(writer), UUID(keys.device.id), _now(keys)) is not None
    assert _current(keys, session)[:3] == (1, "subscription", "own")
    published.clear()
    # the next pass of the job decides again: the session leaves the refused access, and its device is told
    assert occasions.review(keys.hub) == 1
    assert _current(keys, session)[:2] == (2, None)
    assert _log(keys, session)[-1][1] == "timer"
    assert _reconciled(published) == [keys.device.id]
    # a session without an access is looked at in every pass; its order stays while the refusal holds
    assert occasions.review(keys.hub) == 1
    assert _current(keys, session)[:2] == (2, None)
    assert _reconciled(published) == [keys.device.id]
