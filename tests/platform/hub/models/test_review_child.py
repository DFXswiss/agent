"""ADR-1882 through the real hub: the Review 2 of a normal first-program task on the accepted second program.

Only the facts this change does not own are simulated: the release's acceptance (`acceptance.accepted`, which reads the
generated artifact), the owner's own record of the family (a row of `hub.credential`) and a device that announces the
program's runtime (`hub.device.features`). Everything else is the hub's own code against PostgreSQL: the registration
of `subagent.request` (H4b), the child's placement, its own combination, its access order, the device state, the hub's
record of the child's model that the review record is checked against (`GET /v1/device/tasks/{task}`), and the
decision both merge gates take - the hub's (auto-merge facts) and the device's (`review_rule` with the decision of the
device state)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy as hub_policy
from agent_hub.automerge.rules import review as hub_review
from agent_runner.github import a38_models, approval_policy, review2_decision, review_rule
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _desk, _obeying, _order, _pinned, _pooled, _record
from tests.platform.hub.orgs.support import new_id

ASTRA, FABLE, CODEX = "gpt-6.3-astra", "claude-fable-5-2", "codex-app-server"
HEAD = "a" * 40


def _accepted(monkeypatch: pytest.MonkeyPatch, *, accepted: bool) -> None:
    """The release's acceptance artifact names the second program accepted (or not): the one simulated release fact."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: accepted and program == CODEX)


def _main(keys: Keys) -> tuple[str, str, Any]:
    """A normal first-program task whose main session works on the scene's device; its task, session and operations."""
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, "agent.codex-app-server")
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    return task, session, keys.bill.meter.ops


def _review(ops: Any, session: str, model: str, profile: str | None = "review") -> tuple[str, Any]:
    body = {**ops.request(session, "subagent.request"), "child_model": model}
    if profile is not None:
        body["child_profile"] = profile
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), response.json()


def _second(*models: str) -> dict[str, Any]:
    names = models if len(models) == 2 else models * 2
    lanes = [
        {"id": lane, "result": "pass", "model_number": model}
        for lane, model in zip(("conformity-b", "logic-b"), names, strict=True)
    ]
    block = json.dumps({"schema": "a38-review/v2", "defects": 0, "head": HEAD, "lanes": lanes})
    return {"body": f"<!-- A38-REVIEW:v1 -->\n```json\n{block}\n```\n<!-- /A38-REVIEW:v1 -->"}


def _record_of(model: str) -> str:
    found = a38_models.expected(model)
    assert found is not None
    lanes = [
        {"id": lane, "result": "pass", "status": "complete", **found, "prompt": "x"}
        for lane in ("conformity-b", "logic-b")
    ]
    payload = {
        "schema": "a38-review/v2",
        "head": HEAD,
        "passes": 1,
        "defects": 0,
        "blocks_merge": False,
        "lanes": lanes,
    }
    return f"<!-- A38-REVIEW:v1 -->\n```json\n{json.dumps(payload)}\n```\n<!-- /A38-REVIEW:v1 -->"


def _gates(state: dict[str, Any], model: str) -> None:
    """Both merge gates require exactly `model` for Review 2 into `develop` of DFXswiss/agent: the hub's own decision
    (auto-merge facts) and the device's, taken from the device state; the other model and mixed lanes do not count."""
    other = FABLE if model == ASTRA else ASTRA
    assert state["review2_models"] == {"develop": model}
    assert hub_policy.load().review2_model("DFXswiss/agent", "develop") == model
    review2_decision.take(state)
    try:
        base = approval_policy.load().rule.base("develop")
        assert base is not None
        device_model = review2_decision.model("develop", base)
        assert device_model == model
        for judge in (review_rule.review2_of, hub_review.review2_of):
            assert judge("clear", _second(model), model, head=HEAD) == "clean"
            assert judge("clear", _second(other), model, head=HEAD) == "model"
            assert judge("clear", _second(model, other), model, head=HEAD) == "model"
    finally:
        review2_decision.forget()


def test_an_accepted_program_runs_the_review_2_of_a_first_program_task_with_its_own_combination(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    # the child's own combination; the task keeps its pin for every other session (ADR-1027 section 6)
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", session) == []
    # its access: the owner's own record of the family, of the pinned kind - never a Claude record
    assert _order(keys, child)[:2] == ("subscription", "own")
    # the device state names the program and the model of the child, the first program for its parent
    state = keys.state(keys.device)
    entries = {item["session_id"]: item for item in state["sessions"]}
    assert entries[child]["agent_program"] == CODEX
    assert entries[child]["program"]["model_id"] == ASTRA
    assert entries[child]["model_required"] is True
    assert entries[session]["agent_program"] == "claude-code"
    # the runner reports the start on the model; the hub records it, and the review record is checked against it
    desk = _desk(keys)
    desk.walk(child, "vm_assigning", "prompt_delivering")
    desk.transition(child, "working", model_access="subscription", model_id=ASTRA)
    response = ops.fleet.client(ops.device).get(f"/v1/device/tasks/{task}")
    assert response.status_code == 200, response.text
    ran = {item["session_id"]: item["model_id"] for item in response.json()["sessions"] if item["depth"] > 0}
    assert ran[child] == ASTRA
    reasons, permitted = a38_models.verdict(_record_of(ASTRA), list(ran.values()))
    assert reasons == []
    assert permitted == sorted(["OpenAI", "GPT-6.3 Astra", ASTRA])
    # a Fable record is no evidence of this task's reviewer, an Astra record of another task's reviewer neither
    assert a38_models.verdict(_record_of(FABLE), list(ran.values()))[0] != []
    # both merge gates require the accepted model
    _gates(state, ASTRA)


def test_while_the_program_is_pending_review_2_runs_the_base_model_and_the_preferred_one_is_refused(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=False)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("rejected", "params_invalid")  # the task's pin holds
    operation, answer = _review(ops, session, FABLE)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", child) == []
    state = keys.state(keys.device)
    entries = {item["session_id"]: item for item in state["sessions"]}
    assert entries[child].get("agent_program") == "claude-code"
    _gates(state, FABLE)


def test_an_accepted_program_never_serves_a_task_that_read_production_logs(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3: the task's sessions stay with Anthropic, also a reviewer; refused, never another model."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("rejected", "combination_unavailable")
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]


def test_an_accepted_program_without_the_owners_record_is_refused_and_nothing_stands_in(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")  # a Claude record never stands in
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("rejected", "combination_unavailable")
    # the API key serves when it is the owner's only record of the family
    _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT access_kind FROM hub.session_combination WHERE session_id = %s", child) == [("api_key",)]


@pytest.mark.parametrize("profile", [None, "development"])
def test_only_a_review_subagent_gets_the_exception(keys: Keys, monkeypatch: pytest.MonkeyPatch, profile: Any) -> None:
    """No general cross-provider path: another profile asking for the same model takes the ordinary path."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    operation, _answer = _review(ops, session, ASTRA, profile)
    assert ops.operation(operation)[:2] == ("rejected", "params_invalid")
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]


def test_a_review_child_goes_only_to_a_device_that_runs_the_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    _obeying(keys)  # the device no longer announces the program's runtime, and no other device does
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[0] == "denied"
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
