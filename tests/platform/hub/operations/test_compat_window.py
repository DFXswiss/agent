"""U-HUB-operations: the hub's compatibility window for older runners (`agent_hub.compat`,
`docs/platform/runbooks/platform-release.md` §0.2).

The guard of the rule: every optional field of a registration is in the register `compat.FACTS`; the hub does not
reject a registration of a device that announced no feature for a missing `OPTIONAL` or `GATED` field; it rejects one
without a `GATED` field from a device that announced its feature; and it refuses one without an `OUTDATED` field with
`runner_outdated`, never with a bare `params_invalid` (the production incident of 2026-12-15: a hub released before
its runners refused every `github.comment` of the older runners). A new field of the registration fails here until
its pull request classifies it and names a type that carries it. `review_once` is gated by #1293, on which this pull
request depends: before it, its tests here fail, as the hub of that day did."""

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
from tests.platform.hub.operations.support import Ops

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


CARRIER = {
    "error_code": "task.set_title",
    "triggered_by": "task.set_title",
    "child_profile": "subagent.request",
    "child_model": "subagent.request",
    "mac_booking": "mac.request",
    "review_once": "github.comment",
}
"""For every `OPTIONAL` and `GATED` field, a type whose registration carries it."""
LEFT_OUT = {"review_once": None}
"""The keyword of `Ops.request` that leaves a field out a current runner names by default (`label_ci` and
`review_once` are filled in for their types; the other fields are absent unless given)."""
WINDOW = sorted(name for name, fact in compat.FACTS.items() if fact.when_missing in (compat.OPTIONAL, compat.GATED))


def test_every_field_of_the_window_has_a_carrier() -> None:
    assert set(CARRIER) == set(WINDOW), "name a type that carries the new field in CARRIER"


def _announce(ops: Ops, *tokens: str) -> None:
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(tokens), ops.device.id)


@pytest.mark.parametrize("name", WINDOW)
def test_a_device_without_the_feature_registers_without_the_field_and_is_not_rejected(ops: Ops, name: str) -> None:
    """The compatibility window: the registration of an older runner, which announces no feature and names no field
    of a newer runner, is never `rejected` for the missing field. `review_once` passes only with the gate of #1293
    (the device feature `review.once`), on which this pull request depends."""
    _announce(ops)
    _task, session = ops.session()
    keywords = {name: LEFT_OUT[name]} if name in LEFT_OUT else {}
    body = ops.request(session, CARRIER[name], **keywords)
    assert name not in body
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert response.json()["state"] != "rejected", (name, response.json())


@pytest.mark.parametrize("name", sorted(n for n, f in compat.FACTS.items() if f.when_missing == compat.GATED))
def test_a_device_with_the_feature_is_checked_for_the_field(ops: Ops, name: str) -> None:
    """A gated field is required from a device that announced the feature of the runner that names it."""
    feature = compat.FACTS[name].feature
    assert feature is not None
    _announce(ops, feature)
    _task, session = ops.session()
    keywords = {name: LEFT_OUT[name]} if name in LEFT_OUT else {}
    body = ops.request(session, CARRIER[name], **keywords)
    assert ops.register(body).json()["state"] == "rejected", name


@pytest.mark.parametrize("known", [True, False])
def test_a_registration_without_an_outdated_field_is_refused_runner_outdated(ops: Ops, known: bool) -> None:
    """`label_ci` (the only `OUTDATED` field): the hub records `runner_outdated`, whatever the device announced, and
    answers it in the form the device knows."""
    assert [n for n, f in compat.FACTS.items() if f.when_missing == compat.OUTDATED] == ["label_ci"]
    _announce(ops, *([compat.KNOWS_CODE] if known else []))
    _task, session = ops.session()
    body = ops.request(session, "github.update_issue", label_ci=None)
    answer = ops.register(body).json()
    assert answer["error_code"] == ("runner_outdated" if known else "params_invalid")
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "runner_outdated")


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
