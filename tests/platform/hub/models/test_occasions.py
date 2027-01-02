"""U-HUB-models (KONZEPT E-73, ADR-818 section 6, step 4): the hub decides the moves, waits and pauses of a session
centrally. With a new order it writes the audit row `session.model_switched`, the notification of the task's owner
and the wait of the session (`hub.session.wait_until`, `dfx_choice`, `wait_at`); the order's `cause.former` names
what the session ran on and why it leaves it, for the runner's continuation sentence. A running session keeps the
access it runs on while it may use it. The occasions besides the runner's reports: the owner's settings, the task's
consent and model, a credential record that changed, a release that changed, and the periodic job."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs.runner import Job
from agent_hub.models import access, candidate_rows, choice, jobs, limits, moves, occasions, pending, quotas
from agent_hub.models.access import SHARED, Order
from agent_hub.notifications.rules import Notification
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.events.support import Json
from tests.platform.hub.held_lock import brief, held, passes_until, queued
from tests.platform.hub.models import programs
from tests.platform.hub.models.pending_support import left
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import (
    DEEPSEEK,
    FABLE,
    OPUS,
    _candidates,
    _child,
    _current,
    _decide,
    _further,
    _limit,
    _log,
    _obeys,
    _session,
    _settings,
)
from tests.platform.hub.models.test_choice import _quota, _record
from tests.platform.hub.models.test_reported import HELD
from tests.platform.hub.orgs.support import Actor, new_id

OWN = limits.own_key
SUBSCRIPTION = "claude_subscription"


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The configuration of the decisions, bound - and unbound again, so each occasion binds it itself."""
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _now(keys: Keys) -> datetime:
    found: datetime = keys.hub.clock()
    return found


def _wait(keys: Keys, seconds: float) -> datetime:
    keys.hub.clock.advance(seconds)
    return _now(keys)


def _placed(keys: Keys, device: Actor | None = None, **columns: Any) -> tuple[str, Order]:
    """A session that runs `OPUS` on `device` whose order a runner carries out, decided now."""
    session = _session(keys, device, model_id=OPUS, **columns)
    order = _decide(keys, session, _now(keys), applied=True)
    assert order is not None
    return session, order


def _again(keys: Keys, session: str, trigger: str = access.TIMER) -> tuple[Effects, list[Notification]]:
    """Decide again for one session; the effects and the notification rows of the decision."""
    effects, notices = Effects(), list[Notification]()
    with keys.hub.pool.connection() as connection, connection.transaction():
        access.decide_again(connection, [session], _now(keys), trigger=trigger, effects=effects, notices=notices)  # type: ignore[list-item]
    return effects, notices


def _switches(keys: Keys, session: str) -> list[Json]:
    """The details of the audit rows `session.model_switched` of a session, written by the hub itself, in order."""
    rows = keys.rows(
        "SELECT actor_kind, device_id::text, target_kind, target_id, detail FROM hub.audit WHERE action = %s"
        " AND session_id = %s ORDER BY seq",
        moves.ACTION,
        session,
    )
    device = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", session)[0][0]
    assert all(row[:4] == ("hub", device, "session", session) for row in rows)
    return [row[4] for row in rows]


def _notified(keys: Keys, session: str) -> list[tuple[Any, ...]]:
    """`(recipient, ref)` of the notifications `model.switched` of the session's task, oldest first."""
    return keys.rows(
        "SELECT n.recipient_id::text, n.ref FROM hub.notification n JOIN hub.session s ON s.task_id = n.task_id"
        " WHERE s.id = %s AND n.kind = 'model.switched' ORDER BY n.created_at, n.id",
        session,
    )


def _on_file(keys: Keys, device: Actor, applied: bool = True) -> str:
    """A session of `device` whose current order is one of before 2026-12-27 on a token file (`access.FILE`)."""
    session = _session(keys, device, model_id=OPUS)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, key, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'file', 'operator:max-01', '{}', %s, %s)",
        session,
        applied,
        _now(keys),
    )
    return session


def test_the_periodic_job_gives_a_session_on_a_token_file_a_new_order(keys: Keys) -> None:
    """ADR-538 as amended on 2026-12-27: a token file is no access any more. A session whose order still names one gets
    a new order by the normal walk within one pass of the periodic job - the subscription KONZEPT E-73 names, or no
    access where nothing else serves it -, its device reconciles, and the next pass changes nothing more. A leftover
    snapshot that reads the file free keeps no session on it."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _settings(keys, "subscription")
    keys.execute(
        "INSERT INTO hub.operator_quota (device_id, at, snapshot, received_at) VALUES (%s, %s, %s, %s)",
        device.id,
        _now(keys),
        '[{"name": "max-01", "state": "usable", "readable": true, "windows": [], "limited_at": null, "until": null,'
        ' "fetched_at": null}]',
        _now(keys),
    )
    # nothing else serves it: no access, and a session of a runner that carries out no order is not touched
    alone, idle = _on_file(keys, device), _on_file(keys, device, applied=False)
    assert occasions.review(keys.hub) == 1
    assert _current(keys, alone)[:4] == (2, None, None, None)
    assert _current(keys, idle)[:4] == (1, "subscription", "file", "operator:max-01")
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = ANY(%s)", [alone, idle])
    # a subscription of the organization serves it: a new order on that one, once
    record = _further(keys, writer, 20)
    session = _on_file(keys, device)
    assert occasions.review(keys.hub) == 1
    assert _current(keys, session)[:5] == (2, "subscription", SHARED, record, None)
    [row] = _log(keys, session)
    assert row[:5] == (2, "timer", "subscription", SHARED, record)
    occasions.review(keys.hub)
    assert _current(keys, session)[0] == 2


def _waits(keys: Keys, session: str) -> tuple[Any, ...]:
    """`(wait_until, dfx_choice, wait_at)` of the session."""
    return keys.rows("SELECT wait_until, dfx_choice, wait_at FROM hub.session WHERE id = %s", session)[0]


def _attention(keys: Keys, session: str) -> tuple[Any, ...]:
    return keys.rows(
        "SELECT a.category, a.reason, a.wait_until FROM hub.task_attention a"
        " JOIN hub.session s ON s.task_id = a.task_id WHERE s.id = %s",
        session,
    )[0]


def _hinted(effects: Effects) -> list[str]:
    """The devices an `Effects` tells to reconcile."""
    return [str(audience.id) for audience, frame, _data, _wg in effects.frames if frame == access.RECONCILE_HINT]


def _former(why_: str, access_: str = "subscription", until: datetime | None = None) -> Json:
    return {"access": access_, "why": why_, "until": None if until is None else format_time(until)}


def _mark(keys: Keys, key: str, kind: str, session: str, **columns: Any) -> None:
    """A limit the hub keeps for an access, made a second before the hub's time."""
    _limit(keys, key, kind, session, **{"at": _now(keys) - timedelta(seconds=1), **columns})


def _fresh(keys: Keys, owner: str) -> None:
    """A reading of the owner's own subscription with nothing used: 100 %, the highest figure (`access.product`)."""
    for name in ("five_hour", "seven_day"):
        _quota(keys, owner, name, 0, _now(keys) + timedelta(hours=5))


def _end_limits(keys: Keys, key: str) -> None:
    keys.execute("UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s", _now(keys), key)


# --- what the hub writes with a new order ---


def test_a_move_writes_the_audit_row_the_notification_and_what_the_session_ran_on(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    _fresh(keys, writer)
    _settings(keys, "auto", OPUS, own_to_dfx=True)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    session, order = _placed(keys)
    assert order == Order("subscription", "own")  # 100 % against 80 %: the higher figure
    assert (_switches(keys, session), _waits(keys, session)) == ([], (None, False, None))
    # the own subscription is used up: the hub moves the session to a subscription of the organization
    until = _now(keys) + timedelta(hours=2)
    _mark(keys, OWN(writer), "exhausted", session, until=until)
    effects, notices = _again(keys, session, access.OBSERVATION)
    cause = {"trigger": "observation", "reason": None, "former": _former("exhausted", until=until)}
    assert _current(keys, session)[:6] == (2, "subscription", SHARED, pooled, None, cause)
    switched = {
        "from_access": "subscription",
        "to_access": "operator",
        "from_model": OPUS,
        "to_model": OPUS,
        "cause": "exhausted",
        "until": format_time(until),
    }
    assert _switches(keys, session) == [switched]
    # the owner of the task is told, as for the runner's row before (the row is published by the caller)
    ref = f"subscription:operator:{format_time(until)}"
    assert _notified(keys, session) == [(writer, ref)]
    assert [(row.recipient_id, row.ref) for row in notices] == [(UUID(keys.bill.scene.writer.id), ref)]
    assert _hinted(effects) == [keys.device.id]
    # no flapping: the own subscription is free again, and the running session stays where it is
    _end_limits(keys, OWN(writer))
    effects, notices = _again(keys, session)
    assert (_current(keys, session)[0], _hinted(effects), notices) == (2, [], [])
    assert _decide(keys, _session(keys), _now(keys)) == Order("subscription", "own")  # a new session takes it
    # the subscription of the organization is used up as well, and DFX access follows: each move has its row
    _mark(keys, pooled, "exhausted", session, until=until)
    _again(keys, session, access.READING)
    former = _former("exhausted", "operator", until)
    assert _current(keys, session)[:6] == (
        3,
        "subscription",
        "own",
        None,
        None,
        {**cause, "former": former} | {"trigger": "reading"},
    )
    assert _switches(keys, session)[-1] == {**switched, "from_access": "operator", "to_access": "subscription"}
    assert len(_notified(keys, session)) == 2


def test_the_reasons_a_session_leaves_its_access_for(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _record(keys, writer, SUBSCRIPTION)
    _fresh(keys, writer)
    _record(keys, writer, "anthropic_api_key")
    _settings(keys, "auto", own_to_dfx=True)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    session, order = _placed(keys, device)
    assert order == Order("subscription", "own")  # 100 % against 80 %: the higher figure

    def moved(trigger: str = access.TIMER) -> tuple[Any, ...]:
        _again(keys, session, trigger)
        current = _current(keys, session)
        return current[0], current[1], current[5].get("former"), _switches(keys, session)[-1]["cause"]

    # the record is gone: removed
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s AND kind = %s", writer, SUBSCRIPTION)
    assert moved(access.STORED) == (2, "api_key", _former("removed"), "unusable")
    # the runner of the device refused the access (it does not open there): unusable
    _mark(keys, limits.own_api_key(writer), "runner_refused", session, until=_now(keys) + timedelta(seconds=300))
    # - the session moves inside its provider family, to a subscription of the organization: DFX access, which the
    # device has and the owner's setting allows, never takes a session bound to the Claude family (ADR-791)
    assert moved(access.REFUSAL) == (3, "subscription", _former("unusable", "api_key"), "unusable")
    # the owner's preference no longer names the access the session runs on: the walk decides, the access was free
    _end_limits(keys, limits.own_api_key(writer))
    _settings(keys, "api_key")
    assert moved(access.SETTING) == (4, "api_key", _former("released", "operator"), "released")
    # the task's model is no reason: a session never changes its model, so a model only DFX access runs leaves the
    # session where it is (ADR-791: it applies to the task's next session)
    _settings(keys, "auto", own_to_dfx=True)
    keys.execute(
        "UPDATE hub.task SET model_id = %s WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        DEEPSEEK,
        session,
    )
    _again(keys, session, access.MODEL)
    assert _current(keys, session)[:2] == (4, "api_key")
    # an order without an access names what the session ran on as well, and writes no row of a switch
    _settings(keys, "subscription")
    _mark(keys, pooled, "blocked", session)
    rows = len(_switches(keys, session))
    _again(keys, session, access.SETTING)
    current = _current(keys, session)
    assert (current[1], current[5]["former"]) == (None, _former("released", "api_key"))
    assert len(_switches(keys, session)) == rows


def test_the_wait_of_a_session_is_written_and_cleared_by_the_hub(keys: Keys, published: MemoryPublisher) -> None:
    writer = keys.bill.scene.writer
    _record(keys, writer.id, SUBSCRIPTION)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    until = _now(keys) + timedelta(hours=2)
    probe = _session(keys)
    _mark(keys, OWN(writer.id), "exhausted", probe, until=until)
    # a main session that starts on the used-up access waits: the placement writes its wait
    session, order = _placed(keys)
    assert order == Order("subscription", "own", None, until, True)
    assert _waits(keys, session) == (until, True, _now(keys))
    # an order for a runner that chooses itself writes nothing: that runner reports its own wait
    assert _waits(keys, probe) == (None, False, None)
    assert _decide(keys, probe, _now(keys), applied=False) == order
    assert _waits(keys, probe) == (None, False, None)
    _obeys(keys, session)
    # the release moves: the wait follows, with the frame of the session and the task derived again
    later = until + timedelta(hours=1)
    _end_limits(keys, OWN(writer.id))
    _mark(keys, OWN(writer.id), "exhausted", session, until=later)
    _wait(keys, 5)
    published.clear()
    effects, _notices = _again(keys, session, access.READING)
    assert _waits(keys, session) == (later, True, _now(keys))
    assert [frame for _audience, frame, _data, _wg in effects.frames] == ["session", "task", "attention", "reconcile"]
    assert _attention(keys, session) == ("needs_decision", "quota_choice", later)
    # the same order again changes nothing
    stamp = _waits(keys, session)
    _wait(keys, 5)
    assert _again(keys, session)[0].frames == []
    assert _waits(keys, session) == stamp
    # a child session never waits: its order names no access, and no wait is written for it
    child = _child(keys, session, model_id=OPUS)
    assert _decide(keys, child, _now(keys), trigger=access.CHILD) == Order(
        wait_until=later, dfx_choice=True, reason=access.QUOTA
    )
    assert _waits(keys, child) == (None, False, None)
    # the consent of the task: the session moves to the organization's subscription and its wait ends
    assert writer.browser.post(f"/v1/tasks/{_task_of(keys, session)}/model-consent", json={}).status_code == 200
    cause = {"trigger": "consent", "reason": None, "former": _former("exhausted", until=later)}
    assert _current(keys, session)[1:6] == ("subscription", SHARED, pooled, None, cause)
    assert _waits(keys, session)[:2] == (None, False)
    assert _switches(keys, session)[-1]["cause"] == "exhausted"
    assert _attention(keys, session)[1] != "quota_choice"
    assert keys.device.id in [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"]
    # a second consent changes nothing and decides nothing
    decisions = len(_log(keys, session))
    assert writer.browser.post(f"/v1/tasks/{_task_of(keys, session)}/model-consent", json={}).status_code == 200
    assert len(_log(keys, session)) == decisions


def _task_of(keys: Keys, session: str) -> str:
    return str(keys.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0])


def test_a_subscription_that_does_not_cover_the_model_of_a_session(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    first, second = _further(keys, writer, 20), _further(keys, writer, 25)
    _settings(keys, "subscription", FABLE)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    # another subscription of the organization takes the session: the task's quiet line, nobody is notified
    refused = _now(keys) + timedelta(hours=6)
    _mark(keys, first, "refused_model", session, model=FABLE, until=refused)
    _again(keys, session, access.OBSERVATION)
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    quiet = {
        "from_access": "operator",
        "to_access": "operator",
        "from_model": OPUS,
        "to_model": OPUS,
        "cause": "renewed",
        "until": None,
    }
    assert (_switches(keys, session), _notified(keys, session)) == ([quiet], [])
    # no subscription covers the model: the session keeps its model and waits until the earliest refusal has passed
    later = refused + timedelta(hours=1)
    _mark(keys, second, "refused_model", session, model=FABLE, until=later)
    _mark(keys, second, "refused_model", session, model=OPUS, until=later + timedelta(hours=9))
    _again(keys, session, access.OBSERVATION)
    cause = {"trigger": "observation", "reason": None, "former": _former("model", "operator")}
    assert _current(keys, session)[:6] == (
        3,
        "subscription",
        SHARED,
        first,
        {"until": format_time(refused), "dfx_choice": False},
        cause,
    )
    assert _waits(keys, session)[:2] == (refused, False)
    assert _switches(keys, session)[-1] == {**quiet, "cause": "model_unavailable"}
    assert _notified(keys, session) == [(writer, "operator:operator:")]
    # the refusal's time has passed: the subscription serves the session again, and nothing else is written
    _wait(keys, (refused - _now(keys)).total_seconds())
    _again(keys, session)
    assert _current(keys, session)[:5] == (4, "subscription", SHARED, first, None)
    assert (len(_switches(keys, session)), _waits(keys, session)[:2]) == (2, (None, False))
    with keys.hub.pool.connection() as connection:
        now = _now(keys)
        assert limits.refusals(connection, [first, second], now, model=FABLE) == {second: later}
        assert limits.refusals(connection, [first], now, model=FABLE) == {}
        assert limits.refusals(connection, [], now, model=FABLE) == {}


# --- the own subscription its provider refused ---


def _stored(keys: Keys, owner: str, kind: str = SUBSCRIPTION, **options: Any) -> list[str]:
    """The occasion of a stored (or removed) record of the owner, as the credential routes leave it, decided as the
    worker decides it after the answer; the sessions decided. The write of a further subscription's record of a model
    access also names the stored model lists (`pending_support.left`)."""
    return left(
        keys,
        lambda connection, effects: pending.credential(connection, effects, UUID(owner), kind, _now(keys), **options),
        lists=options.get("record") is not None and kind in occasions.KINDS,
    )


@programs.both
def test_a_refused_own_subscription_keeps_its_session_until_the_record_is_renewed(
    keys: Keys, program: programs.Program
) -> None:
    writer = keys.bill.scene.writer
    program.own(keys)
    session = program.pinned(keys, _session(keys, model_id=program.model))
    order = _decide(keys, session, _now(keys), applied=True)
    assert order == Order("subscription", "own")
    # a `401` within a minute of the record's write may still be the token its renewal revoked: no fact about it
    _wait(keys, 120)
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s AND is_primary", _now(keys), writer.id)
    _wait(keys, 30)
    assert _observe(keys, session, "401") == "none"
    # later it blocks the record, and the session keeps its order: nothing else is allowed, and taking its access
    # away would fail it - its runner continues it on the renewed record
    _wait(keys, 120)
    assert _observe(keys, session, "403") == "blocked"
    assert _current(keys, session)[0] == 1
    assert (_switches(keys, session), _waits(keys, session)[:2]) == ([], (None, False))
    with keys.hub.pool.connection() as connection:
        held = limits.of(connection, program.key(writer.id), _now(keys))
    assert held is not None
    assert (held.kind, held.until) == ("blocked", None)
    # a new session of the owner is not placed on the refused record (ADR-818 amendment 2026-12-16): with nothing
    # else allowed it gets no access, instead of a start that fails with `401`
    assert _decide(keys, program.session(keys), _now(keys)) == program.nothing()
    # the renewed record ends the block: the session gets the quiet line `renewed`, and nobody is notified
    _wait(keys, 60)
    keys.execute(
        "UPDATE hub.credential SET version = 2, updated_at = %s WHERE owner_id = %s AND is_primary",
        _now(keys),
        writer.id,
    )
    settings.unbind()  # the occasion binds the configuration itself
    assert session in _stored(keys, writer.id, program.kind)
    ended = keys.rows("SELECT kind, ended_at FROM hub.access_limit WHERE access_key = %s", program.key(writer.id))
    assert ended == [("blocked", _now(keys))]
    renewed = {
        "from_access": "subscription",
        "to_access": "subscription",
        "from_model": program.model,
        "to_model": program.model,
        "cause": "renewed",
        "until": None,
    }
    assert (_switches(keys, session), _notified(keys, session)) == ([renewed], [])
    assert _current(keys, session)[0] == 1
    assert _decide(keys, program.session(keys), _now(keys)) == Order("subscription", "own")
    # with another access allowed the hub moves the session of a refused record like any other
    _settings(keys, "auto", own_to_dfx=True)
    pooled = program.shared(keys, 20, 0)
    _wait(keys, 120)
    assert _observe(keys, session, "401") == "blocked"
    cause = {"trigger": "observation", "reason": None, "former": _former("unusable")}
    assert _current(keys, session)[:6] == (2, "subscription", SHARED, pooled, None, cause)
    assert _switches(keys, session)[-1]["cause"] == "unusable"
    # the record is removed: its block is left as it is (a later record ends it), and no row `renewed` is written
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s", writer.id, program.kind)
    _stored(keys, writer.id, program.kind, removed=True)
    assert keys.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND ended_at IS NULL", program.key(writer.id)
    ) == [(1,)]
    assert [row["cause"] for row in _switches(keys, session)] == ["renewed", "unusable"]


REFUSED_OWN = {
    "key": "own",
    "source": "own",
    "eligible": False,
    "reason": "blocked",
    "free": None,
    "measured_at": None,
    "placements": 0,
    "rank": None,
    "until": None,
}
"""The owner's own subscription in the decision log while its provider refuses it (`access.Reader.logged`)."""


def test_no_start_and_no_review_child_is_placed_on_a_refused_own_subscription(keys: Keys) -> None:
    """The incident of 2026-12-16 (ADR-818 amendment): the own subscription expired, a `401` blocked it, the main
    session moved away, and three review children started minutes later were all placed on the refused record and
    failed with `401`. Now no start, no child and no decision made again is placed on it; each takes the next access
    the rules allow, the decision log names why the own one was skipped, the model picker offers it as no access, and
    the session still on it is not interrupted. A renewal restores it."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)
    _record(keys, writer, SUBSCRIPTION)
    _record(keys, writer, "anthropic_api_key")
    _settings(keys, "auto", own_to_dfx=True)
    session, order = _placed(keys, device)
    kept, _order = _placed(keys, device)
    assert order == Order("subscription", "own")
    _mark(keys, OWN(writer), "blocked", session)
    # the session on the refused record leaves it: another access of its provider family is allowed (ADR-791)
    _again(keys, session, access.OBSERVATION)
    assert _current(keys, session)[:2] == (2, "api_key")
    # a new session and three review children of the same parent, in parallel: none on the refused record
    assert _decide(keys, _session(keys, device), _now(keys)) == Order("api_key", "own")
    children = [_child(keys, session, device, model_id=OPUS) for _ in range(3)]
    for child in children:
        assert _decide(keys, child, _now(keys), trigger=access.CHILD) == Order("api_key", "own")
        assert _candidates(keys, child)["own"] == REFUSED_OWN
    # the session that left it is not moved back
    _again(keys, session)
    assert _current(keys, session)[:2] == (2, "api_key")
    # the model picker offers it as no access, as a start gets it ("My subscriptions" shows the block)
    with keys.hub.pool.connection() as connection:
        at = _now(keys)
        assert choice._own_refused(connection, UUID(writer), at) is True
        found = choice.org_models(
            connection,
            UUID(keys.org),
            UUID(writer),
            now=at,
            window=keys.hub.config.device_online_seconds,
            platform=None,
            catalog=keys.hub.config.model_catalog,
        )
        [entry] = [item for item in found["models"] if item["model_id"] == OPUS]
        offered = next(item for item in entry["access"] if item["kind"] == "subscription")
        assert (offered["available"], offered["reason"]) == (False, choice.NO_ACCESS)
        assert quotas.own_release(connection, UUID(writer), [], at) == at
        assert quotas.own_release(connection, UUID(writer), [], at, blocked=False) is None
    # without the API key a child takes the organization's subscription the crossing rule allows
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = 'anthropic_api_key'", writer)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    child = _child(keys, session, device, model_id=OPUS)
    assert _decide(keys, child, _now(keys), trigger=access.CHILD) == Order("subscription", SHARED, pooled)
    assert _candidates(keys, child)["own"] == REFUSED_OWN
    # without the crossing setting as well: the expired login bars nothing while a subscription is free (the owner's
    # order of 2026-12-16, "nimm die abos die frei sind") - neither a start nor a wait on the record
    _mark(keys, OWN(writer), "exhausted", session, until=_now(keys) + timedelta(hours=2))
    _settings(keys, "subscription")
    fresh = _session(keys, device)
    assert _decide(keys, fresh, _now(keys), applied=True) == Order("subscription", SHARED, pooled)
    # the session that still ran on the refused record falls over to the free one at its next decision
    _again(keys, kept, access.SETTING)
    assert _current(keys, kept)[1:4] == ("subscription", SHARED, pooled)
    assert _switches(keys, kept)[-1]["cause"] == "unusable"
    # nothing free at all: no access, and the session that runs on the record keeps its order until the renewal
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", pooled)
    assert _decide(keys, _session(keys, device), _now(keys), applied=True) == Order(reason=access.UNAVAILABLE)
    # a renewal stores the next version: the block ends, and a start takes the own subscription again
    keys.execute(
        "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND kind = 'exhausted'",
        _now(keys),
        OWN(writer),
    )
    _wait(keys, 60)
    keys.execute(
        "UPDATE hub.credential SET version = 2, updated_at = %s WHERE owner_id = %s AND kind = %s",
        _now(keys),
        writer,
        SUBSCRIPTION,
    )
    settings.unbind()  # the occasion binds the configuration itself
    _stored(keys, writer)
    assert _decide(keys, _session(keys, device), _now(keys)) == Order("subscription", "own")


def _observe(keys: Keys, session: str, status: str) -> str:
    """Push one observation of the session's current order; the effect the hub made of it."""
    seq = _current(keys, session)[0]
    at = _wait(keys, 0.7) + timedelta(seconds=0.3)
    body = {"session_id": session, "seq": seq, "status": status, "at": format_time(at)}
    assert keys.status("access_observation", body, keys.device) == ("ok", None)
    rows = keys.rows(
        "SELECT effect FROM hub.access_observation WHERE session_id = %s ORDER BY received_at DESC, id DESC LIMIT 1",
        session,
    )
    return str(rows[0][0])


def test_a_session_that_stopped_gets_no_renewed_row(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    kept, _order = _placed(keys)
    ended, _order = _placed(keys)
    # one session of the owner runs on DFX access, bound to that provider family (ADR-791): the subscription never
    # serves it (a session of the Claude family would be tried on the subscription again - the block counts for the
    # session on it alone)
    moved = _session(keys, model_id=DEEPSEEK, bound_family="openrouter", bound_model_id=DEEPSEEK)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, cause, applied, decided_at)"
        " VALUES (%s, 1, 'platform', '{}', true, %s)",
        moved,
        _now(keys),
    )
    for session in (kept, ended, moved):
        _mark(keys, OWN(writer), "blocked", session)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", ended)
    # a stored API key ends no block of the subscription, and any other kind of record is no model access
    assert sorted(_stored(keys, writer, "anthropic_api_key")) == sorted([kept, moved])
    assert _stored(keys, writer, "github") == []
    assert [len(_switches(keys, session)) for session in (kept, ended, moved)] == [0, 0, 0]
    # the stored subscription: only the live session that still runs on it gets the row
    assert sorted(_stored(keys, writer)) == sorted([kept, moved])
    assert [len(_switches(keys, session)) for session in (kept, ended)] == [1, 0]
    assert "renewed" not in [row["cause"] for row in _switches(keys, moved)]


def test_a_renewed_record_locks_every_task_row_after_the_audit_lock_before_its_first_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions of one owner in two tasks kept their order through the block of the own subscription. The row
    `renewed` of the first is written under the lock of the audit chain, which every writer of a task takes right
    before its task rows (`taskstate.lock_tasks_sent`): the occasion holds both task rows before it writes the first
    row - one call takes the audit chain's lock and then both rows in the order of their IDs. The locks are read from
    `pg_locks`, as `test_reported` reads them."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    one, _order = _placed(keys)
    other, _order = _placed(keys)
    for session in (one, other):
        _mark(keys, OWN(writer), "blocked", session)
    locked: list[tuple[str, bool]] = []
    known: set[tuple[str, str]] = set()
    lock, lock_all = taskstate.lock_task, taskstate.lock_tasks

    def note(connection: Any, tasks: list[Any]) -> None:
        audit, transaction = connection.execute(HELD, (AUDIT_LOCK,)).fetchone()
        for task in sorted(str(task_id) for task_id in tasks):
            # a row this transaction holds already is only read again: nobody can be waited for
            if (transaction, task) not in known:
                known.add((transaction, task))
                locked.append((task, bool(audit)))

    def lock_task(connection: Any, task_id: Any) -> Any:
        note(connection, [task_id])
        return lock(connection, task_id)

    def lock_rows(connection: Any, tasks: list[Any]) -> Any:
        assert _switches(keys, one) == _switches(keys, other) == []  # no row `renewed` before the locks
        note(connection, tasks)
        return lock_all(connection, tasks)

    monkeypatch.setattr(access, "lock_task", lock_task)
    monkeypatch.setattr(access, "lock_rows", lock_rows)
    monkeypatch.setattr(occasions, "lock_task", lock_task)
    assert sorted(_stored(keys, writer)) == sorted([one, other])
    tasks = sorted([_task_of(keys, one), _task_of(keys, other)])
    # both task rows before the rows `renewed`; each session is then looked at without a lock, and its order stays
    assert locked == [(tasks[0], False), (tasks[1], False)]
    assert [[row["cause"] for row in _switches(keys, session)] for session in (one, other)] == [["renewed"]] * 2


# --- a running child session ---


def test_a_running_child_is_never_ordered_onto_another_upstream(keys: Keys) -> None:
    """Nothing suspends and resumes a child session for its access, so its runner can only provision an access of
    the upstream its gateway reaches in place (`access.GATEWAY`: the own subscription, the own API key and the
    organization's subscriptions go to one upstream, DFX access to another). A running child whose subscription is
    used up is therefore not ordered onto DFX access, though that is free and a main session moves there: it waits
    for the release, and its runner aligns its continuation with that wait. On the same upstream it is moved like any
    session, and it fails only with nothing at all and no release."""
    writer = keys.bill.scene.writer.id
    device = keys.bill.platform(keys.device)  # DFX access is free on a platform device
    pooled = _further(keys, writer, 20)
    parent, order = _placed(keys, device)
    assert order == Order("subscription", SHARED, pooled)
    child = _child(keys, parent, device, model_id=OPUS)
    unstarted = _child(keys, parent, device, model_id=OPUS)
    for session in (child, unstarted):
        assert _decide(keys, session, _now(keys), applied=True, trigger=access.CHILD) == order
    # the runner reported the access kind of the child's gateway with its start
    keys.execute("UPDATE hub.session SET model_access = 'subscription' WHERE id = %s", child)
    until = _now(keys) + timedelta(hours=2)
    _mark(keys, pooled, "exhausted", child, until=until)
    for session in (parent, child, unstarted):
        _again(keys, session, access.READING)
    # nobody crosses to DFX access (ADR-791: every one of them is bound to the Claude family with its first order):
    # the main session waits on the subscription, and a child that has not started gets no access for now
    wait = {"until": format_time(until), "dfx_choice": False}
    assert _current(keys, parent)[:5] == (2, "subscription", SHARED, pooled, wait)
    assert _current(keys, unstarted)[:5] == (2, None, None, None, wait)
    # the running child waits for the release of the subscription its gateway holds
    cause = {"trigger": "reading", "reason": access.QUOTA, "former": _former("exhausted", "operator", until)}
    waiting = _current(keys, child)
    cause[access.SINCE] = format_time(waiting[7])  # the wait without an access began with this order (ADR-4686)
    assert waiting[:6] == (2, None, None, None, wait, cause)
    # the wait keeps what its gateway holds: the next look does not order DFX access either
    _again(keys, child)
    assert _current(keys, child)[0] == 2
    # an access of the same upstream is free: the child is moved in place, as any session is
    _record(keys, writer, "anthropic_api_key")
    _again(keys, child, access.STORED)
    assert _current(keys, child)[:3] == (3, "api_key", "own")
    keys.execute("UPDATE hub.session SET model_access = 'api_key' WHERE id = %s", child)
    # nothing free on its upstream and the subscription blocked for a time nobody knows: the child waits until the
    # time of the next try (2026-12-14: a child is never failed for a held subscription) - DFX access is still not
    # ordered
    keys.execute("DELETE FROM hub.credential WHERE owner_id = %s AND kind = 'anthropic_api_key'", writer)
    _end_limits(keys, pooled)
    _mark(keys, pooled, "blocked", child)
    _again(keys, child, access.STORED)
    current = _current(keys, child)
    retry = {"until": format_time(current[7] + limits.PROBE), "dfx_choice": False}
    assert (current[:5], current[5]["reason"]) == ((4, None, None, None, retry), access.QUOTA)
    # a child that runs on DFX access stays on its upstream as well: a free subscription does not take it
    _end_limits(keys, pooled)
    on_dfx = _child(keys, parent, device, model_id=DEEPSEEK, bound_family="openrouter", bound_model_id=DEEPSEEK)
    assert _decide(keys, on_dfx, _now(keys), applied=True, trigger=access.CHILD) == Order("platform")
    keys.execute("UPDATE hub.session SET model_access = 'platform' WHERE id = %s", on_dfx)
    _again(keys, on_dfx)
    assert _current(keys, on_dfx)[:3] == (1, "platform", None)


# --- the occasions ---


def test_the_settings_of_the_owner_are_an_occasion(keys: Keys, published: MemoryPublisher) -> None:
    writer = keys.bill.scene.writer
    _record(keys, writer.id, SUBSCRIPTION)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    until = _now(keys) + timedelta(hours=2)
    waiting, _order = _placed(keys)
    _mark(keys, OWN(writer.id), "exhausted", waiting, until=until)
    _again(keys, waiting, access.OBSERVATION)
    assert _current(keys, waiting)[4] == {"until": format_time(until), "dfx_choice": True}
    settings.unbind()  # the occasion binds the configuration itself
    published.clear()

    def put(**fields: Any) -> None:
        body = {"model_access": "auto", "model_id": None, "locale": "en", **fields}
        assert writer.browser.put("/v1/me/settings", json=body).status_code == 200

    # the same settings again are no occasion
    put()
    assert len(_log(keys, waiting)) == 2
    # "use DFX access when my own access is used up": the session that waits moves at once
    put(fallback={"own_to_dfx": True, "operator_to_platform": True})
    cause = {"trigger": "setting", "reason": None, "former": _former("exhausted", until=until)}
    assert _current(keys, waiting)[:6] == (3, "subscription", SHARED, pooled, None, cause)
    assert _waits(keys, waiting)[:2] == (None, False)
    assert _notified(keys, waiting) == [(writer.id, f"subscription:operator:{format_time(until)}")]
    assert keys.device.id in [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"]
    # a preference for the other provider family changes nothing for a bound session (ADR-791): it stays in its own
    put(model_access="platform")
    assert len(_log(keys, waiting)) == 3
    # a preference inside its family is an occasion as well: the owner has no own API key
    put(model_access="api_key")
    assert _current(keys, waiting)[:2] == (4, None)
    assert _current(keys, waiting)[5]["reason"] == access.UNAVAILABLE
    # and so is the preferred model; a decision that gives the same order records nothing
    put(model_access="api_key", model_id=OPUS)
    assert len(_log(keys, waiting)) == 4


def test_the_model_of_the_task_is_an_occasion(keys: Keys) -> None:
    writer = keys.bill.scene.writer
    keys.bill.platform(keys.device)
    pooled = _further(keys, writer.id, 20)
    # a session whose order no runner carried out is bound to nothing yet (ADR-791, ADR-818 section 11)
    session = _session(keys, keys.device, model_id=OPUS)
    assert _decide(keys, session, _now(keys), applied=False) == Order("subscription", SHARED, pooled)
    bound, order = _placed(keys, keys.device)
    assert order == Order("subscription", SHARED, pooled)
    settings.unbind()
    # every device of the organization knows a task's model (ADR-641), next to what it announced before
    keys.execute("UPDATE hub.device SET features = array_append(features, 'task.model')")

    def model(of: str, model_id: str | None) -> None:
        response = writer.browser.put(f"/v1/tasks/{_task_of(keys, of)}/model", json={"model_id": model_id})
        assert response.status_code == 200, response.text

    # a model only DFX access serves: the session that is not bound yet is decided for it
    model(session, DEEPSEEK)
    assert _current(keys, session)[:3] == (2, "platform", None)
    assert _current(keys, session)[5]["trigger"] == "model"
    # the same model again is no occasion
    model(session, DEEPSEEK)
    assert len(_log(keys, session)) == 2
    # a bound session never changes its model: the task's model applies to the task's next session
    model(bound, DEEPSEEK)
    assert len(_log(keys, bound)) == 1
    assert _switches(keys, bound) == []


def test_only_the_sessions_a_record_can_serve_are_asked_when_it_changes(keys: Keys) -> None:
    """A stored record is no occasion for every session that waits: the owner's own record serves the owner's
    sessions only, and a further subscription the waiting sessions of the organizations the one rule releases it
    for. Any other waiting session is left to the periodic job."""
    writer, reader = keys.bill.scene.writer.id, keys.bill.scene.reader.id
    _settings(keys, "subscription")
    mine, _order = _placed(keys)
    theirs = _session(keys, model_id=OPUS)
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", reader, theirs)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'own', %s, '{}', true, %s)",
        theirs,
        '{"until": "2026-12-31T00:00:00.000Z", "dfx_choice": false}',
        _now(keys),
    )
    settings.unbind()
    # the writer's own record: nobody else's session can run on it
    assert _stored(keys, writer) == [mine]
    # a further subscription released for another organization only: the session that waits here is not asked
    elsewhere = _further(keys, writer, 5, orgs=[new_id()])
    assert _stored(keys, writer, record=UUID(elsewhere)) == [mine]
    assert len(_log(keys, theirs)) == 0
    # one released for this organization: the session that waits in it is asked, and gets it
    here = _further(keys, writer, 20)
    assert sorted(_stored(keys, writer, record=UUID(here))) == sorted([mine, theirs])
    assert _current(keys, theirs)[1:5] == ("subscription", SHARED, here, None)


def test_a_further_subscription_that_changes_is_an_occasion(keys: Keys) -> None:
    writer = keys.bill.scene.writer.id
    # nothing is released: the session gets no access
    _settings(keys, "subscription")
    session, order = _placed(keys)
    assert order == Order(reason=access.UNAVAILABLE)
    waiting = _session(keys, model_id=OPUS)
    keys.execute(
        "INSERT INTO hub.session_access (session_id, seq, kind, source, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, 'subscription', 'own', %s, '{}', true, %s)",
        waiting,
        '{"until": "2026-12-31T00:00:00.000Z", "dfx_choice": false}',
        _now(keys),
    )
    settings.unbind()  # the occasion binds the configuration itself
    # a subscription released for the organization: the owner's sessions and those that wait are decided again
    first = _further(keys, writer, 20)
    assert sorted(_stored(keys, writer, record=UUID(first))) == sorted([session, waiting])
    assert _current(keys, session)[:6] == (
        2,
        "subscription",
        SHARED,
        first,
        None,
        {"trigger": "release", "reason": None},
    )
    assert _current(keys, waiting)[1:5] == ("subscription", SHARED, first, None)
    # the release of the record ends (its use is sealed in the record and mirrored with it): the sessions on it are
    # moved at once - also the session of another owner
    second = _further(keys, writer, 80)  # less than a third of the first one's 80, on which two sessions run
    other = _session(keys, model_id=OPUS)
    keys.execute("UPDATE hub.session SET owner_id = %s WHERE id = %s", keys.bill.scene.reader.id, other)
    assert _decide(keys, other, _now(keys), applied=True) == Order("subscription", SHARED, first)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    assert other in _stored(keys, writer, record=UUID(first))
    cause = {"trigger": "release", "reason": None, "former": _former("unusable", "operator")}
    assert _current(keys, session)[:6] == (3, "subscription", SHARED, second, None, cause)
    assert _current(keys, other)[3] == second
    assert _switches(keys, session) == []  # another subscription of the organization is no switch of the access
    # the record a session runs on is removed
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", second)
    _stored(keys, writer, record=UUID(second), removed=True)
    assert _current(keys, session)[:2] == (4, None)


def test_the_periodic_job_decides_when_a_release_time_has_passed(
    keys: Keys, published: MemoryPublisher, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = keys.bill.scene.writer.id
    hub = keys.hub
    _record(keys, writer, SUBSCRIPTION)
    until = _now(keys) + timedelta(minutes=10)
    waiting, _order = _placed(keys)
    _mark(keys, OWN(writer), "exhausted", waiting, until=until)
    _again(keys, waiting, access.OBSERVATION)
    assert _waits(keys, waiting)[:2] == (until, False)  # no DFX access would serve: there is no choice to offer
    settings.unbind()  # the job binds the configuration itself
    # before the release time nothing is looked at
    assert occasions.review(hub) == 0
    # at the release time the session is decided again: its wait ends, its device is told, without any event
    _wait(keys, 600)
    published.clear()
    assert occasions.review(hub) == 1
    cause = {"trigger": "timer", "reason": None, "former": _former("released")}
    assert _current(keys, waiting)[:6] == (3, "subscription", "own", None, None, cause)
    assert _waits(keys, waiting)[:2] == (None, False)
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [keys.device.id]
    assert occasions.review(hub) == 0
    # a session on a subscription of the organization is looked at every time: a release ends without a write the
    # hub could hook (a membership, the platform log, a device's key eligibility)
    _settings(keys, "subscription")
    keys.execute("UPDATE hub.credential SET is_primary = false WHERE owner_id = %s", writer)
    pooled = _further(keys, keys.bill.scene.reader.id, 20)
    other = _further(keys, keys.bill.scene.reader.id, 30)
    on_pool, order = _placed(keys)
    assert order == Order("subscription", SHARED, pooled)
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", waiting)
    assert occasions.review(hub) == 1
    assert _current(keys, on_pool)[0] == 1
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", pooled)
    assert occasions.review(hub) == 1
    assert _current(keys, on_pool)[:4] == (2, "subscription", SHARED, other)
    assert _switches(keys, on_pool) == []  # another subscription of the organization: no switch of the access
    # a session whose decision fails is logged and does not stop the others
    second, _order = _placed(keys)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", other)
    decide_again = access.decide_again

    def failing(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        if [str(session) for session in sessions] == [min(on_pool, second)]:
            raise RuntimeError("the decision failed")
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(access, "decide_again", failing)
    with caplog.at_level(logging.WARNING, logger="agent_hub.scheduler"):
        assert occasions.review(hub) == 2
    assert f"access.review_failed session={min(on_pool, second)} error=RuntimeError" in caplog.text
    assert _current(keys, max(on_pool, second))[1] is None
    assert _current(keys, min(on_pool, second))[1] == "subscription"
    # the job of the area
    [job] = [job for job in jobs.JOBS if job.name == "models.access_review"]
    assert isinstance(job, Job)
    assert (job.interval_seconds, job.run) == (60.0, occasions.review)


def test_a_pass_takes_a_share_of_the_resting_subagents_and_every_other_session(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Most live sessions are subagents whose turn ended: they use no subscription until they work again, and a pass
    that judged all of them took a large part of the hub's interpreter. Each is looked at once in `RESTING_SECONDS`;
    what works, a main session, and one whose look failed is looked at in every pass."""
    _settings(keys, "subscription")
    _further(keys, keys.bill.scene.reader.id, 20)
    parent, _order = _placed(keys)
    children = [_placed(keys)[0] for _ in range(30)]
    below = (
        "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1', state = %s"
        " WHERE id = ANY(%s::uuid[])"
    )
    keys.execute(below, parent, "suspended", children[:15])
    keys.execute(below, parent, "idle", children[15:])
    looked: list[str] = []
    changes = access.changes

    def counted(connection: Any, session: Any, *args: Any) -> bool:
        looked.append(str(session))
        if str(session) in failing:
            raise RuntimeError("the look failed")
        return changes(connection, session, *args)

    failing: list[str] = []
    monkeypatch.setattr(access, "changes", counted)
    monkeypatch.setattr(occasions, "RESTING", occasions.Resting())

    def passed() -> list[str]:
        """The subagents one pass looked at; the main session is looked at in each."""
        looked.clear()
        assert occasions.review(keys.hub) == len(looked)
        assert looked.count(parent) == 1
        _wait(keys, occasions.REVIEW_SECONDS)
        return [session for session in looked if session != parent]

    # a round of 15 minutes: two in every pass, each of them once
    rounds = [passed() for _ in range(15)]
    assert [len(found) for found in rounds] == [2] * 15
    assert sorted(session for found in rounds for session in found) == sorted(children)
    # the next round goes in the same order, and a failed look leaves its subagent due
    failing.append(rounds[0][0])
    assert sorted(passed()) == sorted(rounds[0])
    # until it succeeds it is looked at in every pass, and takes the place of no other
    for found in rounds[1:4]:
        assert sorted(passed()) == sorted([*found, *failing])
    again = failing.pop()
    assert sorted(passed()) == sorted([*rounds[4], again])
    assert sorted(passed()) == sorted(rounds[5])
    # one that works again is looked at in every pass
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", rounds[9][0])
    assert rounds[9][0] in passed()
    assert rounds[9][0] in passed()


def test_an_access_that_ends_without_an_event_moves_every_resting_subagent_in_the_next_pass(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release also ends without a write that names a session. A subagent that rests may be given its next
    instruction at any time, so such an end is found as soon as for a session that works: each pass looks at one of
    the subagents whose access ends together, and at all of them when its order would change."""
    reader = keys.bill.scene.reader.id
    _settings(keys, "subscription")
    first, second = _further(keys, reader, 20), _further(keys, reader, 30)
    sessions = [_placed(keys)[0] for _ in range(9)]
    parent, *children = sessions
    keys.execute(
        "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1', state = 'idle'"
        " WHERE id = ANY(%s::uuid[])",
        parent,
        children,
    )
    used = {session: _current(keys, session)[3] for session in children}
    groups = {record: {session for session in children if used[session] == record} for record in (first, second)}
    assert min(len(members) for members in groups.values()) >= 2
    monkeypatch.setattr(occasions, "RESTING", occasions.Resting())
    # one of each group and the main session
    assert occasions.review(keys.hub) == 3
    _wait(keys, occasions.REVIEW_SECONDS)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    # the whole group of the ended release, and one of the other
    assert occasions.review(keys.hub) == 2 + len(groups[first])
    assert {_current(keys, session)[3] for session in children} == {second}
    assert {session for session in children if _current(keys, session)[0] == 2} == groups[first]


def test_a_stored_further_subscription_asks_no_subagent_that_rests_on_another_one(keys: Keys) -> None:
    """A renewal of a login stores the record. It asked every live session of the owner, most of them subagents whose
    turn ended; now of these only the ones on the record."""
    writer = keys.bill.scene.writer.id
    _settings(keys, "subscription")
    first, second = _further(keys, writer, 20), _further(keys, writer, 30)
    sessions = [_placed(keys)[0] for _ in range(6)]
    on = {session: _current(keys, session)[3] for session in sessions}
    assert set(on.values()) == {first, second}
    parent = sessions[0]
    stored = second if on[parent] == first else first
    children = [session for session in sessions if session != parent]
    keys.execute(
        "UPDATE hub.session SET depth = 1, parent_session_id = %s, agent_path = '1', state = 'idle'"
        " WHERE id = ANY(%s::uuid[])",
        parent,
        children,
    )

    def asked(kind: str, record: str | None) -> set[str]:
        now = _now(keys)
        with keys.hub.pool.connection() as connection, connection.transaction():
            found = occasions.credential_sessions(
                connection,
                UUID(str(writer)),
                kind,
                now,
                config=keys.hub.config,
                record=None if record is None else UUID(record),
                stored=now,
            )
        return {str(session) for session in found}

    resting = [session for session in children if on[session] != stored]
    assert resting
    assert asked(SUBSCRIPTION, stored) == set(sessions) - set(resting)
    # one that works again is asked, and an own record asks every session of its owner
    keys.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", resting[0])
    assert asked(SUBSCRIPTION, stored) == set(sessions) - set(resting[1:])
    assert asked(occasions.API_KEY, None) == set(sessions)


def test_the_looks_of_a_pass_read_an_organizations_subscriptions_once(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job looks at every live session on a subscription of the organization. Their looks share the organization's
    prepared subscriptions (`occasions.Looks`); a decision reads them again under its locks."""
    scene, hub = keys.bill.scene, keys.hub
    _settings(keys, "subscription")
    first, second = _further(keys, scene.reader.id, 20), _further(keys, scene.reader.id, 30)
    sessions = [_placed(keys)[0] for _ in range(3)]
    used = {session: _current(keys, session)[3] for session in sessions}
    assert set(used.values()) <= {first, second}
    reads: list[str] = []
    read, decide_again = candidate_rows.read, access.decide_again

    def counted(*args: Any, **options: Any) -> Any:
        reads.append("read")
        return read(*args, **options)

    def decided(connection: Any, asked: Any, now: Any, **options: Any) -> Any:
        assert options["verified"].shared is None  # nothing of a look reaches a decision
        reads.append("decide")
        return decide_again(connection, asked, now, **options)

    monkeypatch.setattr(candidate_rows, "read", counted)
    monkeypatch.setattr(access, "decide_again", decided)
    # three looks, one read
    assert occasions.review(hub) == 3
    assert reads == ["read"]
    # the next pass reads again and sees what ended since: each session of the ended release is decided again, with a
    # read of its own under the locks, and the others keep their order
    reads.clear()
    gone = used[sessions[0]]
    kept = second if gone == first else first
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", gone)
    moved = [session for session in sessions if used[session] == gone]
    assert occasions.review(hub) == 3
    assert reads.count("decide") == len(moved)
    assert reads.count("read") == 1 + len(moved)
    assert {_current(keys, session)[3] for session in sessions} == {kept}
    assert {session for session in sessions if _current(keys, session)[0] == 2} == set(moved)


def test_the_periodic_job_asks_for_a_session_whose_access_got_a_limit_after_its_order(
    keys: Keys, published: MemoryPublisher
) -> None:
    """The decision that follows a reported observation or refusal is made after its push and may fail
    (`agent_hub.models.pending`). For a session on an own subscription, an own API key or DFX access no other occasion
    would make it: the job finds the session by the limit that was kept (`limits.undecided`)."""
    writer, hub = keys.bill.scene.writer.id, keys.hub
    device = keys.bill.platform(keys.device)
    _record(keys, writer, SUBSCRIPTION)
    _record(keys, writer, "anthropic_api_key")
    _settings(keys, "auto", own_to_dfx=True)
    session, order = _placed(keys, device)
    assert order == Order("subscription", "own")
    later = _now(keys) + timedelta(seconds=300)

    def undecided() -> list[str]:
        with hub.pool.connection() as connection:
            return [str(found) for found in limits.undecided(connection, _now(keys))]

    def refused(key: str, **columns: Any) -> None:
        _limit(keys, key, "runner_refused", session, **{"at": _now(keys), "until": later, **columns})

    assert (undecided(), occasions.review(hub)) == ([], 0)
    # a limit older than the order: the order was decided with it
    _mark(keys, OWN(writer), "refused_model", session, until=later, model=FABLE)
    # a deferral moves no session, and the refusal of another device's runner is not this session's
    _limit(keys, OWN(writer), "deferred", session, at=_now(keys), until=later)
    refused(OWN(writer), device_id=keys.issuer.id)
    assert (undecided(), occasions.review(hub)) == ([], 0)
    # a limit made since the order asks for the session - until its time has passed
    _limit(keys, OWN(writer), "exhausted", session, at=_now(keys), until=_now(keys) + timedelta(seconds=30))
    assert undecided() == [session]
    _wait(keys, 30)
    assert undecided() == []
    # the refusal of the session's own runner asks for it - while it holds, and while the session lives
    refused(OWN(writer))
    assert undecided() == [session]
    state = keys.rows("SELECT state FROM hub.session WHERE id = %s", session)[0][0]
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert undecided() == []
    keys.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    _end_limits(keys, OWN(writer))
    assert undecided() == []
    # the job makes the decision nobody made: the session leaves the refused subscription, and its device is told
    refused(OWN(writer))
    published.clear()
    assert occasions.review(hub) == 1
    assert _current(keys, session)[:2] == (2, "api_key")
    assert _current(keys, session)[5] == {"trigger": "timer", "reason": None, "former": _former("unusable")}
    assert [str(entry.audience.id) for entry in published.items() if entry.frame == "reconcile"] == [device.id]
    # the limit is not one of the access the session is on now
    assert (undecided(), occasions.review(hub)) == ([], 0)
    # an access that cannot run out keeps the refusal under a key of its own: an own API key, and DFX access
    refused(limits.own_api_key(writer))
    assert (undecided(), occasions.review(hub)) == ([session], 1)
    # no access of its provider family is left (ADR-791: DFX access never takes it): an order without one is no
    # placement, so no limit asks for the session any more - the job looks at every live session without an access
    # itself, and its order stays while nothing serves it
    assert _current(keys, session)[:2] == (3, None)
    # a new session of the owner is bound to nothing yet and runs on DFX access while the own records are refused
    session, order = _placed(keys, device)
    assert order == Order("platform")
    refused(limits.platform_key(device.id))
    # (the job looks at the first session as well: it has no access)
    assert (undecided(), occasions.review(hub)) == ([session], 2)
    assert _current(keys, session)[:2] == (2, None)
    assert (undecided(), occasions.review(hub)) == ([], 2)
    assert _current(keys, session)[:2] == (2, None)


def test_the_review_looks_without_a_lock_and_decides_only_what_changes(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REVIEW.md "Blocking work in the wrong place": the pass that runs every minute over every session on a
    subscription of the organization takes no global lock for a session whose order stays."""
    writer, hub = keys.bill.scene.writer.id, keys.hub
    _settings(keys, "subscription")
    first = _further(keys, keys.bill.scene.reader.id, 20)
    second = _further(keys, keys.bill.scene.reader.id, 30)
    session, order = _placed(keys)
    assert order == Order("subscription", SHARED, first)
    decided: list[list[str]] = []
    decide_again = access.decide_again

    def counting(connection: Any, sessions: Any, *args: Any, **options: Any) -> Any:
        decided.append([str(item) for item in sessions])
        return decide_again(connection, sessions, *args, **options)

    monkeypatch.setattr(access, "decide_again", counting)
    # while another transaction holds the lock of the audit chain, the lock of the placements and the task row, the
    # pass still looks at the session - and, its order staying, asks for none of them
    with hub.pool.connection() as other, other.transaction():
        for lock in (AUDIT_LOCK, access.ACCESS_LOCK):
            other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (lock,))
        other.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (_task_of(keys, session),))
        looked: list[int] = []
        pass_ = threading.Thread(target=lambda: looked.append(occasions.review(hub)), daemon=True)
        pass_.start()
        pass_.join(timeout=30)
        assert not pass_.is_alive(), "the review waits for a lock although no order changes"
    assert (looked, decided) == ([1], [])
    assert _current(keys, session)[0] == 1
    with hub.pool.connection() as connection, connection.transaction():
        assert not access.changes(connection, session, _now(keys))
        assert not access.changes(connection, new_id(), _now(keys))  # no such session
    # the order would change: only now the pass decides, under the locks, and the session is moved
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    with hub.pool.connection() as connection, connection.transaction():
        assert access.changes(connection, session, _now(keys))
        assert _current(keys, session)[0] == 1  # a look records nothing
    assert occasions.review(hub) == 1
    assert decided == [[session]]
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert writer != keys.bill.scene.reader.id
    # before the configuration is bound a look answers nothing
    settings.unbind()
    with hub.pool.connection() as connection, connection.transaction():
        assert not access.changes(connection, session, _now(keys))


def test_a_held_audit_lock_neither_holds_the_review_nor_loses_a_decision(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-4716 section 7: the session whose order would change, and the organization whose admins are to be told, are
    left over within a moment and come first in the next pass."""
    hub = keys.hub
    _settings(keys, "subscription")
    first = _further(keys, keys.bill.scene.reader.id, 20)
    second = _further(keys, keys.bill.scene.reader.id, 30)
    session, _order = _placed(keys)
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)
    with held(hub.pool):
        assert brief(lambda: occasions.review(hub)) == 1
    assert _current(keys, session)[0] == 1
    assert [str(key) for key in occasions.REVIEWED.left()] == [session]
    org = keys.rows("SELECT org_id FROM hub.session WHERE id = %s", session)[0][0]
    told: list[Any] = []

    def once_held(_connection: Any, asked: Any, *_rest: Any) -> list[Notification]:
        told.append(asked)
        if len(told) == 1:
            raise psycopg.errors.LockNotAvailable
        return []

    monkeypatch.setattr(occasions, "waiting_orgs", lambda _connection: [org])
    monkeypatch.setattr(occasions, "outage", once_held)
    assert occasions.review(hub) == 1
    assert _current(keys, session)[:4] == (2, "subscription", SHARED, second)
    assert (occasions.REVIEWED.left(), occasions.TOLD.left()) == ({}, {org: 1})
    occasions.review(hub)
    assert (told, occasions.TOLD.left()) == ([org, org], {})


def test_the_review_decides_every_session_while_writers_queue_for_the_audit_lock(keys: Keys) -> None:
    """ADR-4716 section 7: the audit lock is never free and several writers wait for it; every session whose order
    changes is decided all the same, each once."""
    hub = keys.hub
    _settings(keys, "subscription")
    first = _further(keys, keys.bill.scene.reader.id, 20)
    # so much used that the choice (KONZEPT E-73) gives the first one to the third session too: 80 % / 3 is above 25 %
    second = _further(keys, keys.bill.scene.reader.id, 75)
    sessions = [_placed(keys)[0] for _ in range(3)]
    assert {_current(keys, session)[:4] for session in sessions} == {(1, "subscription", SHARED, first)}
    keys.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", first)

    def decided() -> bool:
        return all(_current(keys, session)[0] > 1 for session in sessions)

    with queued(hub.config.database):
        passes_until(decided, lambda: occasions.review(hub))
    occasions.review(hub)
    assert {_current(keys, session)[:4] for session in sessions} == {(2, "subscription", SHARED, second)}
    assert occasions.REVIEWED.left() == {}


def test_the_platform_log_is_verified_once_per_pass(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    verifications: list[bytes] = []

    def counting(connection: Any, root_key: bytes) -> Any:
        verifications.append(root_key)
        return platform_state(connection, root_key)

    monkeypatch.setattr(access, "platform_state", counting)
    root_key = keys.hub.config.platform_root_key
    verified = access.platform_once(root_key)
    session = _session(keys, keys.issuer_ready(), model_id=OPUS)
    with keys.hub.pool.connection() as connection, connection.transaction():
        assert verified(connection) == verified(connection) == platform_state(connection, root_key)
        assert verifications == [root_key]
        # the facts of a session on a platform device take the state of the pass; without one they verify themselves
        found = access.facts_of(connection, session, _now(keys), root_key, verified)
        assert found is not None
        assert found.platform_device
        assert found.platform == verified(connection)
        assert verifications == [root_key]
        again = access.facts_of(connection, session, _now(keys), root_key)
        assert again is not None
        assert again.platform == found.platform
        assert verifications == [root_key, root_key]


def test_the_model_a_session_runs_on_a_subscription_is_judged_once(keys: Keys) -> None:
    """The owner's own subscription and the organization's ask the same model (`Reader.model`): a model the
    subscription catalog does not allow is not what the session runs there - it runs the subscription's default -, so
    a refusal of that model does not hold the session off its own subscription."""
    writer = keys.bill.scene.writer.id
    _record(keys, writer, SUBSCRIPTION)
    _settings(keys, "subscription", DEEPSEEK)  # preferred, not required, and no model of a subscription
    session = _session(keys, model_id=OPUS)
    later = _now(keys) + timedelta(hours=6)
    _mark(keys, OWN(writer), "refused_model", session, model=DEEPSEEK, until=later)
    assert _decide(keys, session, _now(keys), applied=True) == Order("subscription", "own")
    # the model a session does run there: refused, so a session that starts on it waits for the refusal to pass
    _settings(keys, "subscription", FABLE)
    other = _session(keys, model_id=OPUS)
    _mark(keys, OWN(writer), "refused_model", other, model=FABLE, until=later)
    assert _decide(keys, other, _now(keys), applied=True) == Order("subscription", "own", None, later, False)
    # the first session is bound to the subscription's default model (ADR-791): the refusal is not of its model
    _again(keys, session, access.OBSERVATION)
    assert _current(keys, session)[:2] == (1, "subscription")
    assert _current(keys, session)[4] is None
