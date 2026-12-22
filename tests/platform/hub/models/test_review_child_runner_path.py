"""ADR-1882 decision 4 through the runner's formal check (amendment of 2026-12-21).

The runner's check of `subagent.request` (`agent_runner.operations.checks.check`, step 7) passes a request with the
profile `review` whose model the packaged catalog does not list on to the hub. Here such requests pass the runner's
real check and register at the real hub as the runner sends them (`child_model`, `child_profile`): the hub decides the
reviewer of decision 4 and refuses every other model outside the task's pin, never by a model of its own choice."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from agent_hub.features import MULTI_AGENT
from agent_hub.scheduler import settings
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_pinned import _record
from tests.platform.hub.models.test_review_child import ASTRA, CODEX, FABLE, _accepted, _instructed, _main
from tests.platform.runner.operations.test_checks import request as check_request

SUBAGENT = "subagent.request"


def _runner_checked(model: str, profile: str | None) -> dict[str, Any]:
    """The session's `subagent.request` after the runner's real formal check with the packaged catalog."""
    params: dict[str, Any] = {"purpose": "Review 2", "prompt": "Review pull request 7.", "model_id": model}
    if profile is not None:
        params["profile"] = profile
    return checks.check(check_request(SUBAGENT, params))


def _registered(ops: Any, session: str, checked: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The registration the runner sends for the checked request (`child_model`, `child_profile`) and the answer."""
    body = {**ops.request(session, SUBAGENT), "child_model": checked["model_id"]}
    if "profile" in checked:
        body["child_profile"] = checked["profile"]
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


def test_the_review_2_request_passes_the_runner_and_the_hub_decides_the_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accepted(monkeypatch, accepted=True)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    model, profile = _instructed()  # the coordinator's real Review 2 job
    checked = _runner_checked(model, profile)  # before the amendment: `model_not_allowed` here
    operation, answer = _registered(ops, session, checked)
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert keys.rows(
        "SELECT agent_program, model_id FROM hub.session_combination WHERE session_id = %s",
        str(answer["child_session_id"]),
    ) == [(CODEX, ASTRA)]


def _without_multi_agent(keys: Keys) -> None:
    """The switch `multi_agent` off for the hub's decisions: no pin holds and no review child is decided."""
    config = keys.hub.config
    settings.bind(replace(config, features=replace(config.features, on=config.features.on - {MULTI_AGENT})))


@pytest.mark.parametrize(
    "case",
    [
        (False, True, ASTRA, ("rejected", "params_invalid")),
        (True, True, "vendor/unknown-model", ("rejected", "params_invalid")),
        (True, False, ASTRA, ("rejected", "model_not_allowed")),
        (True, False, "vendor/unknown-model", ("rejected", "model_not_allowed")),
        (True, False, FABLE, ("accepted", None)),
    ],
)
def test_the_runner_hands_every_review_model_on_and_the_hub_refuses_all_but_the_decided_reviewer(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, case: tuple[bool, bool, str, tuple[str, str | None]]
) -> None:
    """`case`: whether the release accepts the program, whether `multi_agent` is on, the model, the hub's decision."""
    accepted, multi_agent, model, outcome = case
    _accepted(monkeypatch, accepted=accepted)
    _task, session, ops = _main(keys)
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    config = keys.hub.config
    if not multi_agent:
        _without_multi_agent(keys)
    try:
        operation, _answer = _registered(ops, session, _runner_checked(model, "review"))
        assert ops.operation(operation)[:2] == outcome
    finally:
        settings.bind(config)
    assert keys.rows("SELECT count(*) FROM hub.session_combination") == [(0,)]


@pytest.mark.parametrize("profile", [None, "development"])
def test_without_the_profile_review_the_runner_refuses_as_before(profile: str | None) -> None:
    with pytest.raises(CheckFailed) as refused:
        _runner_checked(ASTRA, profile)
    assert refused.value.code == "model_not_allowed"
