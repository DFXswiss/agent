"""ADR-1882 decision 4 from the session's request to the gates, through the runner's formal check (amendment of
2026-12-21).

Production refused the Review 2 request of a first-program session on the device: the runner's check of
`subagent.request` (`agent_runner.operations.checks.check`, step 7) admitted only a model of the packaged catalog, so
the request never reached the hub, and `test_review_child` did not see it because it registers the hub's body directly.
Here the request starts as the session writes it - the model and the profile the coordinator's real Review 2 job names
- and passes the runner's real check with the packaged catalog before the body the runner registers (`child_model` the
checked `model_id`, `child_profile` the checked `profile`, `agent_runner.operations.register.build`) reaches the real
hub: H4b, the child's placement on a device that announces the second program's runtime, its own combination, its
access order on the owner's own record of the family, the device state, the runner's reading of that state (the
program and the model it starts the child with, `agent_runner.model.ordered.model_of`), the hub's record of the model
the review record is checked against (KONZEPT E-80, `agent_runner.github.a38_models`) and the decision both merge
gates take. Simulated are only the facts `test_review_child` simulates: the release's acceptance, the owner's record
and the device's features.

Every request the hub must not serve is passed on by the runner too and then refused by the hub, never by a model
of its own choice: the reason the runner may hand the case on (ADR-1882 amendment of 2026-12-21, point 2)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent_hub.features import MULTI_AGENT
from agent_hub.scheduler import settings
from agent_runner.github import a38_models
from agent_runner.model import ordered, orders
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from agent_runner.sessions.desired import desired_sessions, program_fields
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _order, _pinned, _record
from tests.platform.hub.models.test_review_child import (
    ASTRA,
    CODEX,
    FABLE,
    _accepted,
    _gates,
    _instructed,
    _main,
    _record_of,
)
from tests.platform.runner.operations.test_checks import request as check_request

SUBAGENT = "subagent.request"


def _runner_checked(model: str, profile: str | None) -> dict[str, Any]:
    """The parameters the session's `subagent.request` names, after the runner's real formal check with the packaged
    catalog (`checks.check`): the effective parameters, or `CheckFailed` as the session would see it."""
    params: dict[str, Any] = {"purpose": "Review 2", "prompt": "Review pull request 7.", "model_id": model}
    if profile is not None:
        params["profile"] = profile
    return checks.check(check_request(SUBAGENT, params))


def _registered(ops: Any, session: str, checked: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The registration the runner sends for the checked request (`agent_runner.operations.register.build`:
    `child_model` from `model_id` towards a hub that decides the child's access, `child_profile` from `profile`), and
    the hub's answer."""
    body = {**ops.request(session, SUBAGENT), "child_model": checked["model_id"]}
    if "profile" in checked:
        body["child_profile"] = checked["profile"]
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


def test_the_review_2_request_runs_from_the_session_through_the_runner_to_the_gates(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    # the session follows the coordinator's real Review 2 job
    model, profile = _instructed()
    assert (model, profile) == (ASTRA, "review")
    # the runner's formal check passes it on (before the amendment: `model_not_allowed` here)
    checked = _runner_checked(model, profile)
    assert (checked["model_id"], checked["profile"]) == (ASTRA, "review")
    # the hub decides the reviewer of decision 4: its own combination on the second program, the task keeps its pin
    operation, answer = _registered(ops, session, checked)
    assert ops.operation(operation)[:2] == ("accepted", None)
    child = str(answer["child_session_id"])
    assert keys.rows(
        "SELECT agent_program, provider_family, access_kind, model_id FROM hub.session_combination"
        " WHERE session_id = %s",
        child,
    ) == [(CODEX, "openai", "subscription", ASTRA)]
    assert _pinned(keys, task) == [("claude-code", "claude", "subscription")]
    # placed on the device that announces the program's runtime, on the owner's own record of the family
    assert keys.rows("SELECT device_id::text FROM hub.session WHERE id = %s", child) == [(keys.device.id,)]
    kind, source = _order(keys, child)[:2]
    assert (kind, source) == ("subscription", "own")
    # the device's runner reads the child from the device state: the second program with the hub's model, no catalog
    # of the first program and no choice of its own (rule E-76)
    state = keys.state(keys.device)
    [desired] = [item for item in desired_sessions(state) if item.session_id == child]
    assert desired.agent_program == CODEX
    assert desired.program is not None
    assert desired.program.model_id == ASTRA
    assert ASTRA in dict(desired.program.models_allowed)
    assert program_fields(desired)["agent_program"] == CODEX
    choice = ordered.model_of(None, desired, orders.Order(seq=1, kind=kind, source=source))
    assert (choice.access, choice.model_id) == ("subscription", ASTRA)
    # the runner reports the start on the model; the hub records it, and the review record is checked against it
    desk = keys.bill.meter.desk
    desk.walk(child, "vm_assigning", "prompt_delivering")
    desk.transition(child, "working", model_access="subscription", model_id=ASTRA)
    response = ops.fleet.client(ops.device).get(f"/v1/device/tasks/{task}")
    assert response.status_code == 200, response.text
    ran = [item["model_id"] for item in response.json()["sessions"] if item["depth"] > 0]
    assert ran == [ASTRA]
    reasons, permitted = a38_models.verdict(_record_of(ASTRA), ran)
    assert reasons == []
    assert permitted == sorted(["OpenAI", "GPT-6.3 Astra", ASTRA])
    # both merge gates (merge rule, auto-merge, Ready rule read the same decision) require the accepted model
    _gates(state, ASTRA)


def _without_multi_agent(keys: Keys) -> None:
    """The switch `multi_agent` off for the hub's decisions: the first program's pin does not hold
    (`pinning.effective`), so the task counts as one without a pin, and no review child is decided."""
    config = keys.hub.config
    settings.bind(replace(config, features=replace(config.features, on=config.features.on - {MULTI_AGENT})))


@pytest.mark.parametrize(
    "case",
    [
        # the program is not accepted: the task's pin refuses the model, as before
        (False, True, ASTRA, ("rejected", "params_invalid")),
        # a model no program knows, on a pinned task
        (True, True, "vendor/unknown-model", ("rejected", "params_invalid")),
        # no pin holds: the hub's catalog decides; a model it does not offer is refused with the runner's former code
        (True, False, ASTRA, ("rejected", "model_not_allowed")),
        (True, False, "vendor/unknown-model", ("rejected", "model_not_allowed")),
        # ... and a model of the catalog is an ordinary review child, as before
        (True, False, FABLE, ("accepted", None)),
    ],
)
def test_the_runner_hands_every_review_model_on_and_the_hub_refuses_all_but_the_decided_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: tuple[bool, bool, str, tuple[str, str | None]]
) -> None:
    """`case`: whether the release accepts the program, whether the switch `multi_agent` is on, the model, and the
    hub's decision."""
    accepted, multi_agent, model, outcome = case
    _accepted(monkeypatch, accepted=accepted)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    config = keys.hub.config
    if not multi_agent:
        _without_multi_agent(keys)
    try:
        checked = _runner_checked(model, "review")
        operation, _answer = _registered(ops, session, checked)
        assert ops.operation(operation)[:2] == outcome
    finally:
        settings.bind(config)
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]


@pytest.mark.parametrize("profile", [None, "development"])
def test_without_the_profile_review_the_runner_refuses_as_before(profile: str | None) -> None:
    """No general way across providers: another profile, or none, keeps the runner's catalog check."""
    with pytest.raises(CheckFailed) as refused:
        _runner_checked(ASTRA, profile)
    assert refused.value.code == "model_not_allowed"
