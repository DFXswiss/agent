"""ADR-1882 through the real hub: the Review 2 of a normal first-program task on the accepted second program.

Only the facts this change does not own are simulated: the release's acceptance (`acceptance.accepted`, which reads the
generated artifact) on a hub whose every device given gate work takes the decision (`policy.gates_take_decision`),
the owner's own record of the family (a row of `hub.credential`) and a device that announces the program's runtime
(`hub.device.features`). Everything else is the hub's own code against PostgreSQL: the registration
of `subagent.request` (H4b), the child's placement, its own combination, its access order, the device state, the hub's
record of the child's model that the review record is checked against (`GET /v1/device/tasks/{task}`), and the
decision both merge gates take - the hub's (auto-merge facts) and the device's (`review_rule` with the decision of the
device state)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy as hub_policy
from agent_hub.automerge.rules import review as hub_review
from agent_hub.coordinator import texts
from agent_hub.coordinator.machine import Order
from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import (
    CAPACITY_MOVE,
    CHILD_PROGRAM,
    MODEL_ACCESS_ORDER,
    SUBAGENT_BESIDE,
    SUBAGENT_RETRY,
)
from agent_hub.loki import service as loki_service
from agent_hub.models import access as access_module
from agent_hub.operations import placement
from agent_hub.scheduler import load
from agent_hub.sessions import child_retry
from agent_runner.github import a38_models, approval_policy, review2_decision, review_rule
from tests.platform.hub.device.support import CAPACITY
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import CODEX_LOGIN, _desk, _obeying, _order, _pinned, _pooled, _put, _record
from tests.platform.hub.operations.support import CHILD_NEED
from tests.platform.hub.orgs.support import new_id

ASTRA, FABLE, CODEX = "gpt-6.3-astra", "claude-fable-5-2", "codex-app-server"
CODEX_RUNTIME = "agent.codex-app-server"
"""The device feature of the second program's runtime (`agent_hub.agents.combinations.RUNTIME_FEATURES`)."""
HEAD = "a" * 40


def _accepted(monkeypatch: pytest.MonkeyPatch, *, accepted: bool) -> None:
    """The release's acceptance artifact names the second program accepted (or not), on a hub whose every device
    given gate work takes its Review 2 decision (`policy.gates_take_decision`, ADR-1932 section 2 as amended on
    2026-12-22): the simulated release facts."""
    monkeypatch.setattr(acceptance, "accepted", lambda program: accepted and program == CODEX)
    monkeypatch.setattr(hub_policy, "gates_take_decision", lambda: True)


ROOM = {**CAPACITY, "vm_memory_budget_mib": 65536, "memory_free_mib": 3 * CHILD_NEED}
"""The capacity of a device with room for a child (`placement.room`)."""


def _main(keys: Keys) -> tuple[str, str, Any]:
    """A normal first-program task whose main session works on the scene's device; its task, session and operations.
    Both devices run the second program and take remote children; the other one (`keys.issuer`) has room for a child.
    The parent's runner has not announced `child.program`, so a review child of the second program does not stay with
    its parent and goes there (ADR-1882, second amendment of 2026-12-29)."""
    desk = _desk(keys)
    _pooled(keys)
    _obeying(keys, CAPACITY_MOVE, CODEX_RUNTIME)
    task, session = desk.started()
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE, CODEX_RUNTIME)
    desk.online(keys.issuer, ROOM)
    desk.set_capacity(keys.issuer, ROOM)
    return task, session, keys.bill.meter.ops


def _review(ops: Any, session: str, model: str, profile: str | None = "review") -> tuple[str, Any]:
    body = {**ops.request(session, "subagent.request"), "child_model": model}
    if profile is not None:
        body["child_profile"] = profile
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), response.json()


STEP = re.compile(r'1\. Request subagent\.request with the model_id "([^"]+)" \(.*?\), the profile "([^"]+)"')


def _instructed(task_base: str = "develop") -> tuple[str, str]:
    """The model and the profile the coordinator's Review 2 job of a pull request into `task_base` names (the real
    generated text, `agent_hub.coordinator.texts`), which the session's `subagent.request` then carries."""
    order = Order(id=UUID(int=1), kind="review_2", head=HEAD, at=datetime(2026, 12, 21, tzinfo=UTC), run=2,
                  comments=(1,), base=task_base)  # fmt: skip
    found = STEP.search(texts.text(order, "DFXswiss/agent", 7))
    assert found is not None
    return found.group(1), found.group(2)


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
    # the coordinator's real Review 2 instruction names the accepted model and the profile `review`
    model, profile = _instructed()
    assert (model, profile) == (ASTRA, "review")
    with counts_the_occupancy():
        operation, answer = _review(ops, session, model, profile)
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
    # not on its parent's device, whose runner is an older one: the other device starts it from its device state, which
    # names the program and the model of the child (the first program for its parent)
    assert answer.get("child_elsewhere") is True
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.issuer.id,)]
    state = keys.state(keys.device)
    entries = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}
    assert entries[child]["agent_program"] == CODEX
    assert entries[child]["program"]["model_id"] == ASTRA
    assert entries[child]["model_required"] is True
    assert entries[child]["parent_elsewhere"] is True
    parents = {item["session_id"]: item for item in state["sessions"]}
    assert parents[session]["agent_program"] == "claude-code"
    assert child not in parents
    # the runner reports the start on the model; the hub records it, and the review record is checked against it
    desk = _desk(keys)
    desk.walk(child, "vm_assigning", "prompt_delivering", device=keys.issuer)
    desk.transition(child, "working", device=keys.issuer, model_access="subscription", model_id=ASTRA)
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
    model, profile = _instructed()  # the real instruction names the base model and the profile `review`
    assert (model, profile) == (FABLE, "review")
    operation, answer = _review(ops, session, model, profile)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", child) == []
    state = keys.state(keys.device)
    [(placed,)] = keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child)
    found = keys.state(keys.issuer if placed == keys.issuer.id else keys.device)  # an ordinary child, placed as any
    entries = {item["session_id"]: item for item in found["sessions"]}
    assert entries[child].get("agent_program") == "claude-code"
    _gates(state, FABLE)


def test_an_accepted_program_serves_a_task_that_read_production_logs_like_any_task(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23: the second program's family is a permitted provider family, so a task
    that read production logs gets its reviewer of the second program with its own combination and access, exactly as
    a task that read none - no fallback, and the reason `logs_read` is never decided."""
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
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(ASTRA,)]
    assert keys.rows("SELECT count(*) FROM hub.review2_fallback WHERE task_id = %s", task) == [(0,)]
    # its access after the read: the owner's own record of the family, as for any task (`access.walk`)
    assert _order(keys, child)[:2] == ("subscription", "own")


def test_an_accepted_program_without_the_owners_record_falls_back_and_no_other_record_stands_in(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a record of the family the reviewer runs the base's model (ADR-1882 amendment of 2026-12-23, reason
    `credential`); a Claude record never serves the second program."""
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "claude_subscription")  # a Claude record never stands in
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == [("credential",)]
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
    _obeying(keys, CAPACITY_MOVE)  # the device no longer announces the program's runtime, and no other device does
    _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)
    operation, answer = _review(ops, session, ASTRA)
    # never on a device without the program: the reviewer runs the base's model (ADR-1882 amendment of 2026-12-23)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", child) == [(FABLE,)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback") == [("no_device",)]


@pytest.mark.parametrize("reads", [False, True], ids=["older-runner", "child-program"])
@pytest.mark.parametrize("case", ["moves", "no_move", "bound"])
def test_a_review_child_stays_with_its_parent_only_where_the_runner_starts_its_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: str, reads: bool
) -> None:
    """ADR-1882, second amendment of 2026-12-29: while only the parent's device runs the second program, the reviewer
    starts there from the registration answer, which names its program and model - also when that device takes no remote
    child. An older runner would start the first program on the reviewer's model (`model_not_served`), and the one VM of
    a test workgroup's task (ADR-112) holds the task's program alone, whatever the runner reads: there no child of the
    second program exists, and the reviewer runs the base's model instead (reason `no_device`)."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    if case != "bound":
        _features(keys, keys.issuer, MODEL_ACCESS_ORDER, CAPACITY_MOVE)  # the other device runs no second program
    if case == "no_move":
        _obeying(keys, CODEX_RUNTIME)  # the parent's runner takes no remote child: it would keep it
    if case == "bound":
        keys.execute(
            "INSERT INTO hub.wg_vm_policy (wg_id, vm_per_task, set_by, set_at) VALUES (%s, true, %s, now())",
            _desk(keys).wg,
            keys.bill.scene.admin.id,
        )
    if reads:
        keys.execute(
            "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s", CHILD_PROGRAM, keys.device.id
        )
    _desk(keys).set_capacity(keys.device, ROOM)
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    stays = reads and case != "bound"
    [(model, device)] = keys.rows("SELECT requested_model, device_id::text FROM hub.session WHERE id = %s", child)
    assert model == (ASTRA if stays else FABLE)
    own = keys.rows("SELECT agent_program, model_id FROM hub.session_combination")
    assert own == ([(CODEX, ASTRA)] if stays else [])
    assert keys.rows("SELECT reason FROM hub.review2_fallback") == ([] if stays else [("no_device",)])
    if stays:
        assert device == keys.device.id
        assert "child_elsewhere" not in answer
        named = answer["child_program"]
        assert (named["agent_program"], named["program"]["model_id"]) == (CODEX, ASTRA)
        assert _order(keys, child)[:2] == ("subscription", "own")
    # an ordinary child of the task is placed as before
    operation, _answer = _review(ops, session, FABLE)
    assert ops.operation(operation)[:2] == ("accepted", None)


def _kept_with_parent(keys: Keys, child: str) -> None:
    """The review child placed on its parent's device, as with a runner that announced `child.program`."""
    keys.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", keys.device.id, child)


def _child(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str, str, Any]:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    operation, answer = _review(ops, session, *_instructed())
    assert ops.operation(operation)[:2] == ("accepted", None)
    return task, session, str(answer["child_session_id"]), ops


def _features(keys: Keys, device: Any, *features: str) -> None:
    keys.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(features), device.id)


def _attempts_of(keys: Keys, first: str) -> list[tuple[str, str | None]]:
    """`(session, device)` of the attempts of the chain of `first` (`agent_hub.sessions.child_retry`)."""
    return [
        (str(row[0]), None if row[1] is None else str(row[1]))
        for row in keys.rows("SELECT id, device_id FROM hub.session WHERE retry_of = %s ORDER BY created_at, id", first)
    ]


def _closed(keys: Keys, device: Any, *, closed: bool = True) -> None:
    """The device is closed for new sessions as during a runner rollout (ADR-075 addenda 11 and 12), or open again."""
    now, by = keys.hub.clock(), keys.bill.scene.admin.id
    keys.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_pause_reason = %s"
        " WHERE id = %s",
        *((now, by, "maintenance") if closed else (None, None, None)),
        device.id,
    )


def _refused_review_child(
    keys: Keys,
    monkeypatch: pytest.MonkeyPatch,
    *,
    runs: bool = False,
    closed: bool = False,
    beside: bool = False,
    before: Callable[[str], None] = lambda _parent: None,
) -> tuple[str, str, str, Any]:
    """A review child of the second program placed with its parent (`_kept_with_parent`), whose device refuses it for
    lack of capacity (`capacity_exhausted`). Both devices follow chains of attempts (`subagent.retry`), and the
    parent's takes one placed later only with `beside` (`subagent.beside`); the other device (`issuer`) is
    online with room for a child, runs the second program only with `runs` and is `closed` for new sessions. `before`
    gets the parent right before the refusal. Task, parent, refused child, the other device."""
    task, session, child, _ops = _child(keys, monkeypatch)
    _kept_with_parent(keys, child)
    desk, other = _desk(keys), keys.issuer
    later = (SUBAGENT_BESIDE,) if beside else ()
    _features(keys, keys.device, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CODEX_RUNTIME, *later)
    _features(keys, other, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, *([CODEX_RUNTIME] if runs else []))
    room = {**CAPACITY, "vm_memory_budget_mib": 65536, "memory_free_mib": 3 * CHILD_NEED}
    desk.online(other, room)
    desk.set_capacity(other, room)
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.device.id,)]
    if closed:
        _closed(keys, other)
    keys.bill.scene.sessions[child] = (task, desk.wg)
    desk.walk(child, "vm_assigning")
    before(session)
    desk.transition(child, "failed", "capacity_exhausted")
    return task, session, child, other


def test_a_refused_review_child_falls_back_when_no_device_could_ever_start_the_attempt(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 amendment of 2026-12-23: while no other device announces the second program's runtime and the parent's
    takes no child placed later, the next attempt of a refused review child
    (`agent_hub.sessions.child_retry.startable`) never waits without a device - it is an ordinary child of the task on
    the base's model, placed as any attempt, and the task keeps the fallback `no_device`; the task keeps its pin. The
    attempt and its fallback choose from candidates read once, without the disk reservations `load.refreshed` reads
    after the placement lock (ADR-1191)."""
    reads: list[bool] = []
    within: list[list[bool]] = []
    inputs, start = load.inputs, child_retry.start

    def read(*args: Any, **kwargs: Any) -> load.Inputs:
        reads.append(kwargs.get("reserved_now", True))
        return inputs(*args, **kwargs)

    def started(*args: Any) -> UUID:
        before = len(reads)
        found = start(*args)
        within.append(reads[before:])
        return found

    monkeypatch.setattr(load, "inputs", read)
    monkeypatch.setattr(child_retry, "start", started)
    task, _session, child, other = _refused_review_child(keys, monkeypatch)
    assert within == [[False]]
    [(attempt, device)] = _attempts_of(keys, child)
    # the other device runs no second program, but takes an ordinary child: the attempt runs there on the base model
    assert device == other.id
    assert keys.rows("SELECT requested_model FROM hub.session WHERE id = %s", attempt) == [(FABLE,)]
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", attempt) == []
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]
    assert keys.rows("SELECT reason, model FROM hub.review2_fallback WHERE task_id = %s", task) == [
        ("no_device", FABLE)
    ]


def test_a_refused_review_child_waits_for_its_parents_device_while_that_one_alone_runs_its_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882, second amendment of 2026-12-29: the parent's device runs the second program and takes a child placed
    later (`subagent.beside`), so the next attempt keeps the preferred model and waits for it like any other child; no
    fallback is kept. It starts there as soon as the device has room."""
    from agent_hub.scheduler import jobs  # noqa: PLC0415

    task, _session, child, _other = _refused_review_child(keys, monkeypatch, beside=True)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device is None
    combination = "SELECT agent_program, model_id FROM hub.session_combination WHERE session_id = %s"
    assert keys.rows(combination, attempt) == [(CODEX, ASTRA)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == []
    keys.hub.clock.advance(1)
    _desk(keys).online(keys.device, ROOM)
    _desk(keys).set_capacity(keys.device, ROOM)
    jobs.sweep(keys.hub.app.state.hub)
    assert _attempts_of(keys, child) == [(attempt, keys.device.id)]
    assert keys.rows(combination, attempt) == [(CODEX, ASTRA)]


def test_a_refused_review_child_keeps_its_model_and_waits_for_a_closed_device_of_its_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 amendment of 2026-12-26: the only other device that runs the second program is closed for new sessions
    when the attempt is created: it waits on the preferred model with its own combination, no fallback is kept, and
    the sweep places it there once the device is open again."""
    from agent_hub.scheduler import jobs  # noqa: PLC0415

    task, _session, child, other = _refused_review_child(keys, monkeypatch, runs=True, closed=True)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device is None
    assert keys.rows("SELECT requested_model, not_before FROM hub.session WHERE id = %s", attempt) == [(ASTRA, None)]
    combination = "SELECT agent_program, model_id FROM hub.session_combination WHERE session_id = %s"
    assert keys.rows(combination, attempt) == [(CODEX, ASTRA)]
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == []
    _closed(keys, other, closed=False)
    _desk(keys).online(other, ROOM)
    jobs.sweep(keys.hub.app.state.hub)
    assert _attempts_of(keys, child) == [(attempt, other.id)]
    assert keys.rows(combination, attempt) == [(CODEX, ASTRA)]


@pytest.mark.parametrize("beside", [True, False])
def test_a_waiting_review_child_goes_to_its_parents_device_once_that_takes_one_placed_later(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, beside: bool
) -> None:
    """ADR-2928: a review child that waits for a closed device of its program is placed on its parent's device as soon
    as that has room, with its own combination, which the runner reads in its device state - only with a runner that
    announced `subagent.beside`. While it waits it names why (`state_reason`)."""
    from agent_hub.scheduler import jobs  # noqa: PLC0415

    _task, _session, child, _other = _refused_review_child(keys, monkeypatch, runs=True, closed=True)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device is None
    [(reason,)] = keys.rows("SELECT state_reason FROM hub.session WHERE id = %s", attempt)
    assert reason is not None
    if beside:
        _features(keys, keys.device, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CODEX_RUNTIME, SUBAGENT_BESIDE)
    keys.hub.clock.advance(1)
    _desk(keys).online(keys.device, ROOM)
    _desk(keys).set_capacity(keys.device, ROOM)
    jobs.sweep(keys.hub.app.state.hub)
    assert _attempts_of(keys, child) == [(attempt, keys.device.id if beside else None)]
    if beside:
        entry = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}[attempt]
        assert "parent_elsewhere" not in entry
        assert (entry["agent_program"], len(entry["child_prompts"])) == (CODEX, 1)


@pytest.mark.parametrize("runs", [True, False])
def test_a_held_attempt_of_a_refused_review_child_waits_for_its_hold(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, runs: bool
) -> None:
    """An attempt held by the limit of refusals in a row (`plan.held`) waits for its hold without a device: on the
    preferred model while another device runs the second program (ADR-1882 amendment of 2026-12-26), else as an ordinary
    child on the base's model, and the task keeps the fallback `no_device`."""
    from agent_hub.scheduler import settings as scheduler_settings  # noqa: PLC0415

    monkeypatch.setattr(scheduler_settings, "capacity_refusals", lambda: 1)
    task, _session, child, _other = _refused_review_child(keys, monkeypatch, runs=runs)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device is None
    assert keys.rows("SELECT requested_model, not_before IS NOT NULL FROM hub.session WHERE id = %s", attempt) == [
        (ASTRA if runs else FABLE, True)
    ]
    assert keys.rows("SELECT model_id FROM hub.session_combination WHERE session_id = %s", attempt) == (
        [(ASTRA,)] if runs else []
    )
    assert keys.rows("SELECT reason FROM hub.review2_fallback WHERE task_id = %s", task) == (
        [] if runs else [("no_device",)]
    )


def test_an_attempt_without_a_preferred_model_has_no_fallback() -> None:
    """`child_retry._fallback`: a refused child without its own combination, or whose model is no preferred Review 2
    model of the shipped policy, has no fallback (its attempt is placed as before)."""
    from agent_hub.sessions import child_retry  # noqa: PLC0415

    class Rows:
        def __init__(self, row: Any) -> None:
            self.row = row

        def execute(self, *_: Any) -> Any:
            return self

        def fetchone(self) -> Any:
            return self.row

    now = datetime(2026, 12, 27, tzinfo=UTC)
    plan: Any = SimpleNamespace(refused=UUID(int=1), reviewer=None)
    assert child_retry._fallback(Rows(None), plan, now) is None  # type: ignore[arg-type]
    assert child_retry._fallback(Rows(("gpt-5.2-codex",)), plan, now) is None  # type: ignore[arg-type]
    found = child_retry._fallback(Rows((ASTRA,)), plan, now)  # type: ignore[arg-type]
    assert found is not None
    assert (found.model, found.preferred, found.reason) == (FABLE, ASTRA, "no_device")


def test_a_refused_review_child_is_placed_at_once_on_a_device_that_runs_the_program(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The attempt's creation filters by the program's runtime as the child's own placement does: with another device
    that runs the second program and has room, the attempt goes there in the refusal's transaction."""
    _task, _session, child, other = _refused_review_child(keys, monkeypatch, runs=True)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device == other.id
    assert keys.rows("SELECT agent_program FROM hub.session_combination WHERE session_id = %s", attempt) == [(CODEX,)]


def test_a_review_child_of_a_task_that_read_production_logs_gets_its_attempt(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-775 section 3 as amended on 2026-12-23: a refused review child of the second program gets its next attempt
    of that program after a production log read as before one - on the other device that runs the program, with the
    child's own combination."""
    task, session, child, _ops = _child(keys, monkeypatch)
    _kept_with_parent(keys, child)
    desk, other = _desk(keys), keys.issuer
    _features(keys, keys.device, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CODEX_RUNTIME)
    _features(keys, other, MODEL_ACCESS_ORDER, SUBAGENT_RETRY, CODEX_RUNTIME)
    room = {**CAPACITY, "vm_memory_budget_mib": 65536, "memory_free_mib": 3 * CHILD_NEED}
    desk.online(other, room)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', 'ok', 3, %s, %s)",
        new_id(), desk.org, desk.wg, task, session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now, now,
    )  # fmt: skip
    keys.bill.scene.sessions[child] = (task, desk.wg)
    desk.walk(child, "vm_assigning")
    at = format_time(now - timedelta(milliseconds=40))  # as `desk.transition` names it
    refused = {"session_id": child, "state": "failed", "reason": "capacity_exhausted", "at": at}
    with counts_the_occupancy():  # sent as the device sends it (`POST /v1/device/outbox`)
        assert keys.status("session_transition", refused, keys.device) == ("ok", None)
    [(attempt, device)] = _attempts_of(keys, child)
    assert device == other.id
    assert keys.rows("SELECT agent_program FROM hub.session_combination WHERE session_id = %s", attempt) == [(CODEX,)]


PARITY_TYPES = (
    "github.get_pull_request",
    "review.verdict",
    "github.comment",
    "dfx.debug",
    "loki.query",
    "mail.find",
    "subagent.request",
)
"""Operation types the `review` profile allows and refuses, asked of both reviewers."""


def _decided(ops: Any, session: str, op_type: str) -> tuple[str, str | None]:
    operation, _answer = ops.decide(session, op_type)
    state, code = ops.operation(operation)[:2]
    return ("accepted" if state == "duplicate" else state), code


def test_a_review_child_follows_its_review_profile_like_a_first_program_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1882 as amended on 2026-12-23 (the first and the second agent program's provider families are treated alike):
    the review child of the second
    program has no scope of its own - its operations are bounded by its `review`
    profile exactly like those of a first-program review subagent of the same task. An operation the profile allows is
    admitted for both, one it refuses is refused for both; the parent keeps its own rights."""
    task, session, child, ops = _child(keys, monkeypatch)
    operation, answer = _review(ops, session, FABLE)  # a first-program review subagent of the same task
    assert ops.operation(operation)[:2] == ("accepted", None)
    first = str(answer["child_session_id"])
    assert keys.rows("SELECT 1 FROM hub.session_combination WHERE session_id = %s", first) == []
    desk = _desk(keys)
    for reviewer in (child, first):
        _kept_with_parent(keys, reviewer)  # the scene's operations register from the parent's device
        keys.bill.scene.sessions[reviewer] = (task, desk.wg)
        desk.walk(reviewer, "vm_assigning", "prompt_delivering", "working")
    for op_type in PARITY_TYPES:
        assert _decided(ops, child, op_type) == _decided(ops, first, op_type), op_type
    # the profile reads the pull request and gives the verdict, and writes nothing on GitHub - for both
    for reviewer in (child, first):
        assert _decided(ops, reviewer, "github.get_pull_request")[0] == "accepted"
        assert _decided(ops, reviewer, "review.verdict")[0] == "accepted"
        assert _decided(ops, reviewer, "github.comment") == ("denied", "rights_denied")
    operation, _answer = ops.decide(session, "dfx.debug")  # the parent's rights are its own
    assert ops.operation(operation)[1] != "rights_denied"


def test_a_review_child_runs_with_production_logs_like_its_parent(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-775 section 3 as amended on 2026-12-23 holds in both orders for the second program's family as for the
    first's: a review child of the task that has not started yet holds a log query back like any session on no known
    access, and once it runs on its own access of the family it does not; a log query already admitted or answered
    marks the child `logs_read`, and its access walk keeps its family (`access._logs_bar` is false for it)."""
    task, _session, child, _ops = _child(keys, monkeypatch)
    hub = keys.hub
    with hub.pool.connection() as connection:
        assert loki_service.outside_permitted(connection, UUID(task))  # the child's access is not known yet
    desk = _desk(keys)
    now = desk.hub.clock()
    desk.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, %s, %s, '{app=\"api\"}', %s, %s, 100, 'backward', NULL, NULL, %s, NULL)",
        new_id(), desk.org, desk.wg, task, _session, desk.scene.writer.id, desk.scene.device.id,
        now - timedelta(hours=1), now, now,
    )  # fmt: skip
    entries = {item["session_id"]: item for item in keys.state(keys.issuer)["sessions"]}
    assert entries[child]["logs_read"] is True
    with hub.pool.connection() as connection:
        facts = access_module.facts_of(connection, child, now, hub.config.platform_root_key)
        assert facts is not None
        assert facts.logs
        assert facts.pinned is not None
        assert facts.pinned.family == "openai"
        assert not access_module._logs_bar(facts)


def test_a_policy_that_does_not_load_gives_no_review_child(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """`review_child.preferred_program` with a shipped policy that does not load: no model is a preferred Review 2
    model, so the review request takes the ordinary path, which keeps the task's pin - no own combination."""
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    monkeypatch.setattr(hub_policy, "SHIPPED", {"schema": "broken"})
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("rejected", "params_invalid")
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]


def test_a_task_of_the_second_program_stores_no_combination_for_its_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`review_child.decide` for a task pinned to the second program: its own subagents run that program already, so a
    review request of the preferred model runs on the task's pin (`Kept`) - no own combination -, on a device that opens
    its access (`test_reviewer_devices`)."""
    _accepted(monkeypatch, accepted=True)
    desk = _desk(keys)
    _obeying(keys, "agent.codex-app-server", "child.program")
    assert _put(keys, CODEX_LOGIN).status_code == 200
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    task, session = desk.started()
    assert _pinned(keys, task) == [(CODEX, "openai", "subscription")]
    desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[session] = (task, desk.wg)
    ops = keys.bill.meter.ops
    operation, answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]
    entries = {item["session_id"]: item for item in keys.state(keys.device)["sessions"]}
    assert entries[child]["agent_program"] == CODEX  # the task's pin
    assert entries[child]["program"]["model_id"] == ASTRA  # the request's model, not the family's default


def test_a_registration_decides_the_review_child_once(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1191 / E-87: the check H4b, the child's placement and its creation reuse one decision of the registration;
    the next registration decides anew."""
    from agent_hub.agents import review_child  # noqa: PLC0415

    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    real = review_child.decide
    calls: list[str] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(str(kwargs.get("model")))
        return real(*args, **kwargs)

    monkeypatch.setattr(review_child, "decide", counted)
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert calls == [ASTRA]
    operation, _answer = _review(ops, session, ASTRA)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert calls == [ASTRA, ASTRA]
