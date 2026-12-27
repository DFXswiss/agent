"""U-HUB-loki-claims (ADR-775 section 3, LOKI-02): `POST /v1/device/loki/claim` - a device claims a start or resume
of its session outside the permitted model access before it makes it; the hub refuses the claim for a task that read
production logs and holds the log query of a task while a claim of it is not answered by a report - across devices -,
and sends `outside_claims` in the desired state only while that can matter."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.device.state import OMIT
from agent_hub.loki import device_state, service
from tests.platform.hub.loki.support import Logs, LogStore
from tests.platform.hub.orgs.support import Actor, new_id

CLAIM = "/v1/device/loki/claim"


def failed(code: str, message: str) -> dict[str, Any]:
    return {"outcome": "failed", "code": code, "message": message, "retryable": False}


def child(logs: Logs, parent: str, device: Actor, *, state: str = "suspended") -> str:
    """A child of `parent` placed on `device` (ADR-631), on the permitted access; its ID."""
    found = new_id()
    logs.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " model_access, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, %s, id, 1, %s, model_access,"
        " created_at FROM hub.session WHERE id = %s",
        found,
        device.id,
        state,
        parent,
    )
    return found


def claim(logs: Logs, session: str, device: Actor, position: int = 0) -> Any:
    logs.ops.hub.clock.advance(0.3)
    return logs.ops.fleet.client(device).post(CLAIM, json={"session_id": session, "position": position})


def claimed(logs: Logs, session: str) -> tuple[Any, Any]:
    """`outside_claimed_at` and `outside_claim_position` of the session."""
    [(at, position)] = logs.desk.rows(
        "SELECT outside_claimed_at, outside_claim_position FROM hub.session WHERE id = %s", session
    )
    return at, position


def report(logs: Logs, device: Actor, origin_seq: int, session: str, state: str, **extra: Any) -> None:
    """A transition of the session as the device's outbox item at `origin_seq` (applied in the device's order)."""
    outbox = logs.ops.outbox
    assert outbox.statuses(outbox.transition(origin_seq, session, state, **extra), device=device)[0][1] == "ok"


def test_a_granted_claim_holds_the_log_queries_of_the_task_until_a_later_report_answers_it(
    logs: Logs, store: LogStore
) -> None:
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")  # a child on another device, which has heard of no query
    response = claim(logs, remote, other, position=2)  # two items of the device are written, not yet pushed
    assert (response.status_code, response.json()) == (200, {"granted": True})
    at, position = claimed(logs, remote)
    assert at is not None
    assert position == 2
    operation = logs.accepted(session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert store.requests == []
    # reports the device wrote before its claim arrive late: the hub still shows the old access, the claim holds
    report(logs, other, 1, remote, "idle")
    report(logs, other, 2, remote, "working")
    assert claimed(logs, remote)[1] == 2
    assert logs.answer(logs.accepted(session), session)["code"] == "rights_denied"
    report(logs, other, 3, remote, "idle", model_access="subscription")  # written after the claim: it answers it
    assert claimed(logs, remote) == (at, None)
    assert logs.answer(logs.accepted(session), session)["outcome"] == "ok"
    assert len(store.requests) == 1


def test_a_replaced_or_answered_claim_is_kept(logs: Logs, store: LogStore) -> None:
    """KONZEPT E-66 (20261210092540_row_history): a new claim replaces the session's claim and a later report clears
    its position; `hub.row_history` keeps every value replaced or cleared, selected by the session, while the readers
    see only the newest claim."""
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    assert claim(logs, remote, other, position=0).json() == {"granted": True}
    first_at = claimed(logs, remote)[0]
    report(logs, other, 1, remote, "idle", model_access="subscription")  # answers the first claim
    assert claim(logs, remote, other, position=1).json() == {"granted": True}
    report(logs, other, 2, remote, "working", model_access="subscription")  # answers the second
    at, position = claimed(logs, remote)
    assert (position, at > first_at) == (None, True)
    kept = logs.desk.rows(
        "SELECT old_values ->> 'outside_claim_position', old_values ->> 'outside_claimed_at', sel_kind, sel_id::text"
        " FROM hub.row_history WHERE table_name = 'session' AND op = 'update' AND row_key ->> 'id' = %s"
        " AND old_values ? 'outside_claim_position' ORDER BY changed_at, id",
        remote,
    )
    assert [(row[0], row[1] is None, row[2], row[3]) for row in kept] == [
        (None, True, "session", remote),  # the first claim replaced nothing
        ("0", True, "session", remote),  # the first report cleared its position, its time stays on the row
        (None, False, "session", remote),  # the second claim replaced the time of the first
        ("1", True, "session", remote),  # the second report cleared its position
    ]


def test_a_resuming_report_does_not_answer_a_claim(logs: Logs, store: LogStore) -> None:
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other)  # suspended
    assert claim(logs, remote, other).json() == {"granted": True}
    report(logs, other, 1, remote, "resuming")  # written after the claim, but the start is still under way
    assert claimed(logs, remote)[1] == 0
    assert logs.answer(logs.accepted(session), session)["code"] == "rights_denied"
    report(logs, other, 2, remote, "failed", reason="sandbox_failed")  # the start ended: the session no longer counts
    assert claimed(logs, remote)[1] is None
    assert logs.answer(logs.accepted(session), session)["outcome"] == "ok"


def test_a_report_of_the_same_state_does_not_answer_a_claim(logs: Logs, store: LogStore) -> None:
    """A resync report after a refused transition names the current state again: the hub stores no model access for
    it (`transitions._rewait`), so it does not close the claim either - only a report that changed the state does."""
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    assert claim(logs, remote, other).json() == {"granted": True}
    report(logs, other, 1, remote, "working", model_access="platform", resync=True)
    assert claimed(logs, remote)[1] == 0
    assert logs.answer(logs.accepted(session), session)["code"] == "rights_denied"
    report(logs, other, 2, remote, "idle", model_access="platform")
    assert claimed(logs, remote)[1] is None
    assert logs.answer(logs.accepted(session), session) == failed("rights_denied", service.NOT_PERMITTED)


def test_a_claim_answered_by_a_report_outside_counts_by_that_report(logs: Logs, store: LogStore) -> None:
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    assert claim(logs, remote, other).json() == {"granted": True}
    report(logs, other, 1, remote, "idle", model_access="platform")
    assert claimed(logs, remote)[1] is None
    assert logs.answer(logs.accepted(session), session) == failed("rights_denied", service.NOT_PERMITTED)
    logs.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", remote)
    assert logs.answer(logs.accepted(session), session)["outcome"] == "ok"  # an ended session does not count


@pytest.mark.parametrize("finished", [True, False])
def test_the_claim_of_a_task_that_read_production_logs_is_refused(logs: Logs, store: LogStore, finished: bool) -> None:
    task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other)
    logs.earlier(owner=logs.scene.writer.id, task=task, count=1, finished=finished)  # answered, or still open
    response = claim(logs, remote, other)
    assert (response.status_code, response.json()) == (200, {"granted": False})
    assert claimed(logs, remote) == (None, None)


def test_a_failed_query_does_not_refuse_a_claim(logs: Logs, store: LogStore) -> None:
    task, session = logs.session()
    logs.desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, 'x', now() - interval '1 hour', now(), 1, 'backward', 'timeout', 0,"
        " now(), now())",
        new_id(),
        logs.scene.org,
        logs.scene.wg,
        task,
        session,
        logs.scene.writer.id,
        logs.ops.device.id,
    )
    assert claim(logs, session, logs.ops.device).json() == {"granted": True}


def test_a_session_that_is_not_the_devices_unknown_or_ended_is_not_found(logs: Logs) -> None:
    _task, session = logs.session()
    other = logs.scene.other_device
    assert claim(logs, session, other).status_code == 404  # the session of another device
    assert claim(logs, new_id(), logs.ops.device).status_code == 404
    logs.desk.execute("UPDATE hub.session SET state = 'stopped', ended_at = now() WHERE id = %s", session)
    assert claim(logs, session, logs.ops.device).status_code == 404


@pytest.mark.parametrize(
    ("login", "moves", "sent"), [(True, True, True), (False, True, False), (True, False, False), (False, False, False)]
)
def test_the_desired_state_asks_for_claims_only_with_a_login_and_a_runner_of_moves(
    login: bool, moves: bool, sent: bool
) -> None:
    """The hub places sessions of one task on several devices (ADR-631, no gate since ADR-1284): the claims are asked
    for whenever the hub holds a login at the log store and the device's runner announced `capacity.move` (ADR-1284
    decision 6: an older runner does not claim, and no task of it is moved or has a child elsewhere). The feature comes
    from the request's one read of the device's row (`StateRequest.announced`)."""
    seen: list[str] = []

    def announced(feature: str) -> bool:
        seen.append(feature)
        return moves

    config = SimpleNamespace(loki=object() if login else None)
    request = SimpleNamespace(config=config, announced=announced)
    found = device_state.provide(request)  # type: ignore[arg-type]
    assert found["outside_claims"] == ({"api": device_state.API} if sent else OMIT)
    assert seen == (["capacity.move"] if login else [])


WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND NOT granted"
    " AND %s = ANY(pg_catalog.pg_blocking_pids(pid))"
)
"""The advisory locks not granted to a backend that waits for the given backend (the test's writer): only the claim
can wait for it, so no unrelated waiter of the database counts, and a wait for a row lock does not count either."""


def test_a_claim_never_waits_for_a_session_row_under_the_audit_lock(logs: Logs, store: LogStore) -> None:
    """The production cycle of 2026-12-24, step by step (`claims`, "Locks"): a transition of the session holds its task
    and session rows (`transitions.apply`); the claim of the same session arrives; the transition then appends its
    audit row. Before, the transition took the audit lock only there, while the claim held it and waited for the
    session row, and PostgreSQL broke the cycle (`DeadlockDetected`, the claim answered `500`). Now every writer of a
    task takes the audit lock right before its task row (`taskstate.lock_task`, the one lock order of
    `agent_hub.sessions.taskstate`, #2562): the claim waits for the audit lock holding no row, as every writer of the
    hub does, the transition's audit row takes the lock it holds already, and the claim is granted after the
    transition's commit. The test holds the transition until the claim waits for an advisory lock the transition holds
    (`pg_locks`, `locktype = 'advisory'`, not granted) and fails when it does not within 10 s - a claim that answered
    without that wait, or waits for the session row instead, is a regression. A session row held by a writer outside
    that order answers `busy` (the next test)."""
    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415
    from agent_hub.sessions import taskstate  # noqa: PLC0415

    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    [(task,)] = logs.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", remote)
    with ThreadPoolExecutor(max_workers=1) as worker, logs.ops.hub.pool.connection() as writer:
        with writer.transaction():
            writer.execute("SET LOCAL lock_timeout = '5s'")  # a regression fails here, it never hangs
            assert taskstate.lock_task(writer, task) is not None
            writer.execute(f"SELECT id FROM hub.session WHERE id = %s {taskstate.ROW_LOCK}", (remote,))
            claiming = worker.submit(claim, logs, remote, other, 1)
            deadline = time.monotonic() + 10
            held = writer.info.backend_pid
            while not claiming.done() and logs.desk.rows(WAITING, held) == [(0,)] and time.monotonic() < deadline:
                time.sleep(0.02)
            # the claim waits for the audit lock the transition holds, holding no row
            assert logs.desk.rows(WAITING, held) == [(1,)], "the claim did not wait for the audit lock"
            assert not claiming.done()
            # the transition's audit row: the lock its transaction holds already (`lock_task`)
            writer.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        answer = claiming.result(timeout=20)
    assert (answer.status_code, answer.json()) == (200, {"granted": True}), answer.text
    assert claimed(logs, remote)[1] == 1


def test_a_claim_answers_busy_while_a_writer_outside_the_lock_order_holds_the_session_row(
    logs: Logs, store: LogStore
) -> None:
    """`claims`, "Locks": a session row held all the same - by a writer that took it without the audit lock, outside the
    one order of `agent_hub.sessions.taskstate` - is never waited for under the audit lock: the claim takes it `SKIP
    LOCKED` and answers `agent_hub.errors.busy` at once (`503`, `Retry-After: 1`), nothing changed, and the same claim
    is granted once the row is free (the runner tries again, `agent_runner.loki.claims`, `UNANSWERED`)."""
    from agent_hub.sessions import taskstate  # noqa: PLC0415

    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    with logs.ops.hub.pool.connection() as writer, writer.transaction():
        writer.execute(f"SELECT id FROM hub.session WHERE id = %s {taskstate.ROW_LOCK}", (remote,))
        answer = claim(logs, remote, other, position=1)  # in this thread: a claim that waited would hang the test
        assert answer.status_code == 503, answer.text
        assert answer.headers["Retry-After"] == "1"
        assert claimed(logs, remote) == (None, None)  # nothing changed
    again = claim(logs, remote, other, position=1)
    assert (again.status_code, again.json()) == (200, {"granted": True})
    assert claimed(logs, remote)[1] == 1


def test_a_claim_and_an_admission_take_the_two_locks_in_one_order(
    logs: Logs, store: LogStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882: every holder of the log-query lock (`service.LOCK`) - a production-log claim and an admission - holds
    the global audit lock already when it takes it, the one order of the two locks, so a claim and an admission never
    deadlock. The lock statement here fails (division by zero) in a transaction that does not hold the audit lock."""
    from agent_hub.audit.chain import AUDIT_LOCK  # noqa: PLC0415

    monkeypatch.setattr(
        service,
        "LOCK",
        "SELECT pg_advisory_xact_lock(hashtext('hub.loki.query')), 1 / (SELECT count(*)::int FROM pg_locks"
        " WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND granted AND classid = 0"
        f" AND objid = {AUDIT_LOCK})",
    )
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other, state="working")
    response = claim(logs, remote, other, position=1)
    assert (response.status_code, response.json()) == (200, {"granted": True})
    operation = logs.accepted(session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_PERMITTED)
    assert store.requests == []
