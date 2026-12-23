"""DFXswiss/intern#787 item 2 through the real hub: a refused reviewer of the second program names its reason.

The scene is `test_review_child`'s: a first-program task whose base prefers the second program's model for Review 2.
The registration keeps the error code `combination_unavailable` and writes the reason into the operation's row
(`hub.operation.refusal_reason`); a device whose runner announced `refusal.review2` reads it as `review2_refused`,
also on a repetition, an older one gets the answer it parsed before (`agent_hub.agents.review_refusal`)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import review_child, review_refusal
from agent_hub.device.features import CAPACITY_MOVE, MODEL_ACCESS_ORDER, REVIEW2_REFUSAL, TASK_MODEL
from agent_hub.operations import placement
from agent_hub.sessions.taskstate import lock_task
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _record
from tests.platform.hub.models.test_review_child import ASTRA, CODEX_RUNTIME, _accepted, _features, _main
from tests.platform.hub.orgs.support import new_id

SUBAGENT = "subagent.request"
OPUS = "claude-opus-4-8"
"""A model of the task's program its owner may choose for the task (as `test_child_model.OPUS`)."""


def _announcing(keys: Keys) -> None:
    """The parent's device announces `refusal.review2` beside what `_main` gave it."""
    _features(keys, keys.device, MODEL_ACCESS_ORDER, CAPACITY_MOVE, CODEX_RUNTIME, REVIEW2_REFUSAL)


def _registered(ops: Any, session: str) -> tuple[dict[str, Any], dict[str, Any]]:
    body = {**ops.request(session, SUBAGENT), "child_model": ASTRA, "child_profile": "review"}
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, response.json()


def _reason(keys: Keys, operation: object) -> list[tuple[Any, ...]]:
    return keys.rows("SELECT state, error_code, refusal_reason FROM hub.operation WHERE id = %s", operation)


def _logs_read(keys: Keys, task: str, session: str) -> None:
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip


def test_a_task_that_read_production_logs_is_told_logs_read_also_on_a_repetition(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _logs_read(keys, task, session)
    _announcing(keys)
    body, answer = _registered(ops, session)
    assert answer == {
        "state": "rejected",
        "error_code": "combination_unavailable",
        "review2_refused": {"reason": "logs_read"},
    }
    assert _reason(keys, body["operation_id"]) == [("rejected", "combination_unavailable", "logs_read")]
    again = ops.register(body)
    assert again.status_code == 200, again.text
    assert again.json() == {**answer, "replayed": True}


def test_a_runner_without_the_feature_gets_the_answer_it_parsed_before(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parser of an older runner refuses an unknown field of the answer: it gets the code alone, the row keeps the
    reason (the task's attention reads it), also on a repetition."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")  # a Claude record never stands in
    body, answer = _registered(ops, session)
    assert answer == {"state": "rejected", "error_code": "combination_unavailable"}
    assert _reason(keys, body["operation_id"]) == [("rejected", "combination_unavailable", "credential_missing")]
    again = ops.register(body)
    assert again.json() == {**answer, "replayed": True}


def test_without_any_record_of_the_family_the_reason_is_credential_missing(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _announcing(keys)
    _body, answer = _registered(ops, session)
    assert answer["review2_refused"] == {"reason": "credential_missing"}


def test_a_reviewer_without_a_device_is_told_no_device(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """No device but the parent's runs the second program: `no_device`, not `model_not_allowed` - the model is the
    base's own decision, only the device is missing."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)  # the other device runs no second program
    _announcing(keys)
    body, answer = _registered(ops, session)
    assert answer == {
        "state": "rejected",
        "error_code": "combination_unavailable",
        "review2_refused": {"reason": "no_device"},
    }
    assert _reason(keys, body["operation_id"]) == [("rejected", "combination_unavailable", "no_device")]
    assert keys.rows("SELECT count(*) FROM hub.session WHERE parent_session_id IS NOT NULL") == [(0,)]


def test_a_parent_device_that_cannot_have_the_child_stays_model_not_allowed(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the parent's own device cannot have a child (the task's model is chosen and it has not announced
    `task.model`, ADR-641 section 2), the refusal stays `denied` `model_not_allowed` without a reason: updating that
    device settles it, no other device is missing. The real condition, as `test_child_model._parent_on_old` makes it:
    the task's model chosen by its owner, and the parent's device announces no `task.model`."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _announcing(keys)  # every feature of the scene but `task.model`
    assert TASK_MODEL not in keys.rows("SELECT features FROM hub.device WHERE id = %s", keys.device.id)[0][0]
    chosen = keys.bill.scene.writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": OPUS})
    assert chosen.status_code == 200, chosen.text
    with keys.hub.pool.connection() as connection:
        found = lock_task(connection, UUID(task))
        assert found is not None
        assert placement.outdated_parent(connection, found, UUID(keys.device.id))
    body, answer = _registered(ops, session)
    assert answer == {"state": "denied", "error_code": "model_not_allowed"}
    assert _reason(keys, body["operation_id"]) == [("denied", "model_not_allowed", None)]


def test_an_accepted_reviewer_and_an_ordinary_refusal_name_no_reason(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _announcing(keys)
    body, answer = _registered(ops, session)
    assert answer["state"] == "accepted"
    assert "review2_refused" not in answer
    assert _reason(keys, body["operation_id"]) == [("accepted", None, None)]
    # another profile asking for the model takes the ordinary path, refused without a reason
    plain = {**ops.request(session, SUBAGENT), "child_model": ASTRA, "child_profile": "development"}
    response = ops.register(plain)
    assert response.json() == {"state": "rejected", "error_code": "params_invalid"}
    assert _reason(keys, plain["operation_id"]) == [("rejected", "params_invalid", None)]


def test_the_reasons_of_the_decision_and_the_answer() -> None:
    """`review_refusal.of` maps each detail of `review_child.decide`, an unknown one to the credential (the other
    case of the refusal); `answer` names the field only with a reason and the feature."""
    assert review_refusal.of(review_child.Refused(review_child.LOGS)) == "logs_read"
    assert review_refusal.of(review_child.Refused(review_child.CREDENTIAL)) == "credential_missing"
    assert review_refusal.of(review_child.Refused("unknown")) == "credential_missing"
    assert review_refusal.answer("no_device", announced=True) == {"review2_refused": {"reason": "no_device"}}
    assert review_refusal.answer("no_device", announced=False) == {}
    assert review_refusal.answer(None, announced=True) == {}
    assert review_refusal.REASONS == ("logs_read", "credential_missing", "no_device")
    assert review_refusal.FEATURE == REVIEW2_REFUSAL == "refusal.review2"
