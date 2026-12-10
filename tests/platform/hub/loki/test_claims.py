"""U-HUB-loki-claims (ADR-775 section 3, LOKI-02): `POST /v1/device/loki/claim` - a device claims a start or resume
of its session outside the permitted model access before it makes it; the hub refuses the claim for a task that read
production logs and holds the log query of a task while a claim of it is not answered by a report - across devices -,
and sends `outside_claims` in the desired state only while that can matter."""

from __future__ import annotations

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


def claim(logs: Logs, session: str, device: Actor) -> Any:
    logs.ops.hub.clock.advance(0.3)
    return logs.ops.fleet.client(device).post(CLAIM, json={"session_id": session})


def claimed_at(logs: Logs, session: str) -> Any:
    [(found,)] = logs.desk.rows("SELECT outside_claimed_at FROM hub.session WHERE id = %s", session)
    return found


def report(logs: Logs, session: str, state: str, seq: int) -> None:
    """A transition of the session the hub received now (the device's report after its start)."""
    logs.ops.hub.clock.advance(0.3)
    now = logs.ops.hub.clock()
    logs.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, %s, %s, %s, %s)",
        session,
        seq,
        state,
        now,
        now,
    )


def test_a_granted_claim_holds_the_log_queries_of_the_task_until_a_report_answers_it(
    logs: Logs, store: LogStore
) -> None:
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other)  # a child on another device, which has not heard of any query
    response = claim(logs, remote, other)
    assert (response.status_code, response.json()) == (200, {"granted": True})
    assert claimed_at(logs, remote) is not None
    operation = logs.accepted(session)
    assert logs.answer(operation, session) == failed("rights_denied", service.NOT_ANTHROPIC)
    assert store.requests == []
    report(logs, remote, "resuming", 1)  # its resume is under way: still held
    assert logs.answer(logs.accepted(session), session)["code"] == "rights_denied"
    report(logs, remote, "working", 2)  # reported back on the permitted access: the claim is answered
    assert logs.answer(logs.accepted(session), session)["outcome"] == "ok"
    assert len(store.requests) == 1


def test_a_claim_answered_by_a_report_outside_counts_by_that_report(logs: Logs, store: LogStore) -> None:
    logs.released()
    _task, session = logs.session()
    other = logs.scene.other_device
    remote = child(logs, session, other)
    assert claim(logs, remote, other).json() == {"granted": True}
    logs.desk.execute("UPDATE hub.session SET state = 'working', model_access = 'platform' WHERE id = %s", remote)
    report(logs, remote, "working", 1)
    assert logs.answer(logs.accepted(session), session) == failed("rights_denied", service.NOT_ANTHROPIC)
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
    assert claimed_at(logs, remote) is None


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
    ("capacity_move", "login", "sent"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_the_desired_state_asks_for_claims_only_with_moves_and_a_login(
    capacity_move: bool, login: bool, sent: bool
) -> None:
    config = SimpleNamespace(capacity_move=capacity_move, loki=object() if login else None)
    found = device_state.provide(SimpleNamespace(config=config))  # type: ignore[arg-type]
    assert found["outside_claims"] == ({"api": device_state.API} if sent else OMIT)
