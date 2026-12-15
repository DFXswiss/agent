"""U-HUB-operations: the hub's compatibility window for older runners (`agent_hub.compat`,
`docs/platform/runbooks/platform-release.md` §0.2).

The guard of the rule: every optional field of a registration is in the register `compat.FACTS`, a field the hub needs
only from a newer runner is gated on a feature that runner announces, and a field without which the hub refuses is
refused with `runner_outdated`, never with a bare `params_invalid` (the production incident of 2026-12-15: a hub
released before its runners refused every `github.comment` of the older runners). A new field of the registration
fails here until its pull request classifies it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_hub import compat
from agent_hub.device import features
from agent_hub.operations import labels
from agent_hub.operations.register import RegistrationRequest
from agent_runner.operations import failures
from agent_runner.operations import register as runner_register
from agent_runner.subagents import guest_features
from agent_runner.sync import ws as runner_ws

ROOT = Path(__file__).resolve().parents[4]
REQUIRED = frozenset(name for name, field in RegistrationRequest.model_fields.items() if field.is_required())
"""The fields every runner since the first release sends (`contracts/api/device-operations.request.json` `required`)."""
OUTDATED_REFUSALS = {"label_ci": lambda: labels.refusal("github.update_pull_request", None)}
"""The hub's refusal of a registration without each `OUTDATED` field."""


def test_every_optional_field_of_the_registration_is_classified() -> None:
    """The guard: a field a pull request adds to the registration fails here until `compat.FACTS` says what the hub
    does without it."""
    optional = set(RegistrationRequest.model_fields) - REQUIRED
    assert optional == set(compat.FACTS), "classify the new registration fields in agent_hub.compat.FACTS"
    contract = json.loads((ROOT / "contracts/api/device-operations.request.json").read_text("utf-8"))
    for branch in contract["oneOf"]:
        # the hub requires no field that a branch of the contract leaves optional
        assert set(branch["required"]) >= REQUIRED, sorted(REQUIRED - set(branch["required"]))


def test_a_gated_field_names_a_feature_the_runner_announces() -> None:
    """A field the hub needs only from a newer runner is gated on that runner's feature token, which the runner of
    this release announces; nothing else may name a feature."""
    for name, fact in compat.FACTS.items():
        if fact.when_missing == compat.GATED:
            assert fact.feature is not None, name
            assert fact.feature in runner_ws.FEATURES, f"{name}: the runner announces {fact.feature}"
            assert features.parse_features(fact.feature) == (fact.feature,), name
        else:
            assert fact.feature is None, name


@pytest.mark.parametrize("name", sorted(n for n, f in compat.FACTS.items() if f.when_missing == compat.OUTDATED))
def test_an_outdated_field_is_refused_with_runner_outdated(name: str) -> None:
    """Where letting an older runner pass would be unsafe, the refusal names `runner_outdated`."""
    assert OUTDATED_REFUSALS[name]() == compat.CODE


def test_the_device_reads_the_code_in_the_form_it_knows() -> None:
    assert compat.device_code(compat.CODE, knows=True) == "runner_outdated"
    assert compat.device_code(compat.CODE, knows=False) == "params_invalid" == compat.FALLBACK
    assert compat.device_code("label_forbidden", knows=False) == "label_forbidden"
    assert compat.device_code(None, knows=False) is None
    assert compat.FALLBACK in failures.OPERATION_ERROR_CODES  # every runner knows it


def test_the_refusal_names_the_missing_field_only_to_a_device_that_knows_the_code() -> None:
    request = RegistrationRequest.model_construct(label_ci=None)
    assert compat.missing(request) == "label_ci"
    assert compat.refusal_field(compat.CODE, request, knows=True) == {"runner_outdated": {"needs": "label_ci"}}
    assert compat.refusal_field(compat.CODE, request, knows=False) == {}
    assert compat.refusal_field("params_invalid", request, knows=True) == {}


def test_the_runner_of_this_release_announces_that_it_knows_the_code() -> None:
    assert compat.KNOWS_CODE in runner_ws.FEATURES
    assert compat.CODE in failures.OPERATION_ERROR_CODES
    assert compat.NEEDS_FIELD == runner_register.OUTDATED


def test_the_runner_names_the_missing_field_to_the_session() -> None:
    decision = runner_register.parse_decision(
        {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": "label_ci"}}
    )
    assert (decision.error_code, decision.outdated_needs) == ("runner_outdated", "label_ci")
    text = failures.hub_reason("github.update_pull_request", "rejected", "runner_outdated", needs="label_ci")
    assert "registration field label_ci" in text
    assert "runner_outdated" in text
    assert "runner of the hub's release" in text
    assert "what the hub needs" in failures.hub_reason("github.comment", "rejected", "runner_outdated")


@pytest.mark.parametrize(
    "data",
    [
        {"state": "rejected", "error_code": "params_invalid", "runner_outdated": {"needs": "label_ci"}},
        {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": "Label"}},
        {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": "x", "more": 1}},
        {"state": "accepted", "runner_outdated": {"needs": "label_ci"}},
    ],
)
def test_the_runner_refuses_the_field_outside_the_contract(data: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="decision"):
        runner_register.parse_decision(data)


def test_an_older_guest_reads_runner_outdated_as_params_invalid() -> None:
    answer = {"operation_id": "o", "status": "rejected", "error": {"code": "runner_outdated", "message": "m"}}
    assert guest_features.without_outdated_codes(answer)["error"] == {"code": "params_invalid", "message": "m"}
    assert guest_features.code_for("runner_outdated", forks=True, moves=True, outdated=False) == "params_invalid"
    assert guest_features.code_for("runner_outdated", forks=True, moves=True) == "runner_outdated"
    assert guest_features.OUTDATED.name == "RUNNER-OUTDATED"
