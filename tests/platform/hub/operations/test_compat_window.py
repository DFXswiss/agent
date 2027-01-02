"""U-HUB-operations: the hub's compatibility window for older runners (`agent_hub.compat`,
`docs/platform/runbooks/platform-release.md` §0.2).

The guard of the rule: every optional field of a registration is in the register `compat.FACTS`; the hub does not
reject a registration of a device that announced no feature for a missing `OPTIONAL` or `GATED` field; it rejects one
without a `GATED` field from a device that announced its feature; and it refuses one without an `OUTDATED` field, for
each type that needs the field, with `runner_outdated`, never with a bare `params_invalid` (the production incident of
2026-12-15: a hub released before its runners refused every `github.comment` of the older runners). A new field of the
registration fails here until its pull request classifies it and names a type that carries it. The register follows
the hub's actual checks: `review_once` is `GATED` on `review.once` (check H3b, ADR-1145 as amended 2026-12-15); a
device that announced the feature and leaves the field out is refused with the check's own `params_invalid`."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_hub import compat
from agent_hub.device import features
from agent_hub.operations import labels, releases
from agent_hub.operations.register import RegistrationRequest
from agent_runner.operations import failures
from agent_runner.operations import register as runner_register
from agent_runner.subagents import guest_features
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.operations.support import Ops

ROOT = Path(__file__).resolve().parents[4]


REQUIRED = frozenset(name for name, field in RegistrationRequest.model_fields.items() if field.is_required())
"""The fields every runner since the first release sends (`contracts/api/device-operations.request.json` `required`)."""
REFUSALS: dict[str, tuple[frozenset[str], Callable[[str], str | None]]] = {
    "label_ci": (labels.LABEL_TYPES, lambda op_type: labels.refusal(op_type, None)),
    "merge_release": (frozenset({releases.MERGE_TYPE}), lambda op_type: releases.refusal(op_type, None)),
    # ADR-1905: with the release facts but without the target, which a runner before it does not send
    "merge_target": (
        frozenset({releases.MERGE_TYPE}),
        lambda op_type: releases.refusal(op_type, releases.ReleaseFacts(base_release=False, head_release=False), None),
    ),
}
"""For every `OUTDATED` field: the types of the module that needs it and the module's refusal without it."""
OUTDATED = sorted(name for name, fact in compat.FACTS.items() if fact.when_missing == compat.OUTDATED)
OUTDATED_TYPES = sorted((name, op_type) for name in OUTDATED for op_type in compat.FACTS[name].types)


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
    assert compat.FACTS["review_once"].feature == features.REVIEW_ONCE  # the gate of check H3b


def test_an_outdated_field_names_the_types_of_its_check() -> None:
    """The types of an `OUTDATED` field are those of the module whose check needs it, and only such a field names
    types or a fallback of its own."""
    assert set(OUTDATED) == set(REFUSALS)
    for name, fact in compat.FACTS.items():
        if fact.when_missing == compat.OUTDATED:
            assert fact.types == REFUSALS[name][0], name
            assert fact.fallback in failures.OPERATION_ERROR_CODES, name  # every runner reads it
        else:
            assert (fact.types, fact.fallback) == (frozenset(), compat.FALLBACK), name


@pytest.mark.parametrize(("name", "op_type"), OUTDATED_TYPES)
def test_an_outdated_field_is_refused_with_runner_outdated(name: str, op_type: str) -> None:
    """Where letting an older runner pass would be unsafe, the refusal names `runner_outdated`."""
    assert REFUSALS[name][1](op_type) == compat.CODE


CARRIER = {
    "error_code": "task.set_title",
    "triggered_by": "task.set_title",
    "child_profile": "subagent.request",
    "child_model": "subagent.request",
    # ADR-5798: without it the answer does not say at how many tokens the child compacts, and it does not do so early
    "child_compaction": "subagent.request",
    "mac_booking": "mac.request",
    "review_once": "github.comment",
    "ready_target": "github.update_pull_request",
    # PR-2279: without it the hub answers no page address
    "pull_page": "github.create_pull_request",
    # ADR-2032 S9: without it the hub's mirror answers the operation nothing and the device reads GitHub
    "mirror_target": "github.get_pull_request",
    # ADR-3800: without it the runner judged the run itself
    "rerun_target": "github.rerun",
    # ADR-4487: without it the session of the task that pushed last decides the program of a Review 1
    "review_pull": "subagent.request",
    # ADR-538 section 4b point 1: a credential operation is executed by the session's device without the hand-over
    "handover": "github.commit",
    "boot_key": "github.commit",
    "boot_sig": "github.commit",
    # pull-request-records.md: without the clear facts of a record the hub stores none and decides as before
    "review_record": "review.verdict",
    "local_ci_record": "github.comment",
    "notice_record": "github.update_pull_request",
    "release_record": "github.comment",
    "visual_record": "review.verdict",
    "visual_comment": "github.comment",
    # ADR-2925: without it the comment is posted as before
    "plain_comment": "github.comment",
    # ADR-4717: without it the hub answers no ticket of the Git mirror and the device reads GitHub
    "git_mirror": "github.checkout",
}
"""For every `OPTIONAL` and `GATED` field, a type whose registration carries it."""
WINDOW = sorted(name for name, fact in compat.FACTS.items() if fact.when_missing in (compat.OPTIONAL, compat.GATED))


def test_every_field_of_the_window_has_a_carrier() -> None:
    assert set(CARRIER) == set(WINDOW), "name a type that carries the new field in CARRIER"


def _announce(ops: Ops, *tokens: str) -> None:
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", list(tokens), ops.device.id)


def _without(ops: Ops, session: str, name: str, op_type: str) -> dict[str, Any]:
    """A registration of `op_type` without the field `name`: `Ops.request` names `label_ci`, `review_once`,
    `merge_release` and `ready_target` for their types as a current runner does unless its keyword is None; the other
    fields are absent unless given."""
    if name == "label_ci":
        body = ops.request(session, op_type, label_ci=None)
    elif name == "review_once":
        body = ops.request(session, op_type, review_once=None)
    elif name == "merge_release":
        body = ops.request(session, op_type, merge_release=None)
    elif name == "merge_target":
        body = ops.request(session, op_type, merge_target=None)
    elif name == "ready_target":
        body = ops.request(session, op_type, ready_target=None)
    else:
        body = ops.request(session, op_type)
    assert name not in body
    return body


@pytest.mark.parametrize("name", WINDOW)
def test_a_device_without_the_feature_registers_without_the_field_and_is_not_rejected(ops: Ops, name: str) -> None:
    """The compatibility window: the registration of an older runner, which announces no feature and names no field
    of a newer runner, is never `rejected` for the missing field."""
    _announce(ops)
    _task, session = ops.session()
    response = ops.register(_without(ops, session, name, CARRIER[name]))
    assert response.status_code == 200, response.text
    assert response.json()["state"] != "rejected", (name, response.json())


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("name", sorted(n for n, f in compat.FACTS.items() if f.when_missing == compat.GATED))
def test_a_device_with_the_feature_is_checked_for_the_field(ops: Ops, name: str, known: bool) -> None:
    """A gated field is required from a device that announced the feature of the runner that names it: such a device
    runs a broken runner of the hub's release, not an outdated one, so the refusal keeps the check's own code
    (`params_invalid`), never `runner_outdated` - also when the device knows that code."""
    feature = compat.FACTS[name].feature
    assert feature is not None
    _announce(ops, feature, *([compat.KNOWS_CODE] if known else []))
    _task, session = ops.session()
    body = _without(ops, session, name, CARRIER[name])
    assert ops.register(body).json() == {"state": "rejected", "error_code": "params_invalid"}, name
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "params_invalid")


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize(("name", "op_type"), OUTDATED_TYPES)
def test_a_registration_without_an_outdated_field_is_refused_runner_outdated(
    ops: Ops, name: str, op_type: str, known: bool
) -> None:
    """The hub records `runner_outdated`, whatever the device announced, and answers it in the form the device knows:
    the code with the missing field to a runner that knows it, else the field's fallback, the code that device read
    for the same refusal before."""
    _announce(ops, *([compat.KNOWS_CODE] if known else []))
    _task, session = ops.session()
    body = _without(ops, session, name, op_type)
    answer = ops.register(body).json()
    if known:
        assert answer == {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": name}}
    else:
        assert answer == {"state": "rejected", "error_code": compat.FACTS[name].fallback}
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "runner_outdated")


def test_the_registration_reads_every_feature_of_the_device_in_one_statement(ops: Ops) -> None:
    """`features.features_of`: the flags of a repeated registration's answer (`code.runner_outdated` with the older
    ones) come from one read of the device's row (ADR-1191); an unknown device has none. A new registration reads them
    with the runner version (`features.features_and_version`, `test_features.py`)."""
    _announce(ops, compat.KNOWS_CODE, features.VM_CPUS)
    with ops.hub.pool.connection() as connection:
        assert features.features_of(connection, ops.device.id) == {compat.KNOWS_CODE, features.VM_CPUS}
        assert features.features_of(connection, "01a27a11-0000-7000-8000-000000000000") == frozenset()


def test_the_device_reads_the_code_in_the_form_it_knows() -> None:
    assert compat.device_code(compat.CODE, knows=True, op_type="github.merge") == "runner_outdated"
    assert compat.device_code(compat.CODE, knows=False, op_type="github.merge") == "rights_denied"
    assert compat.device_code(compat.CODE, knows=False, op_type="github.comment") == "params_invalid"
    assert compat.device_code(compat.CODE, knows=False, op_type=None) == "params_invalid" == compat.FALLBACK
    assert compat.device_code("label_forbidden", knows=False, op_type="github.merge") == "label_forbidden"
    assert compat.device_code(None, knows=False, op_type=None) is None
    assert compat.FALLBACK in failures.OPERATION_ERROR_CODES  # every runner knows it


def test_the_fallback_follows_the_operation_type() -> None:
    """`fallback_for`: the `fallback` of the `OUTDATED` field the type needs, else `FALLBACK`; the runner maps a guest
    without RUNNER-OUTDATED the same way (`guest_features.OUTDATED_FALLBACKS`)."""
    expected = {
        op_type: fact.fallback
        for fact in compat.FACTS.values()
        if fact.when_missing == compat.OUTDATED
        for op_type in fact.types
    }
    assert {op_type: compat.fallback_for(op_type) for op_type in expected} == expected
    assert compat.fallback_for("github.merge") == "rights_denied"
    assert compat.fallback_for("task.set_title") == compat.FALLBACK
    assert {t: f for t, f in expected.items() if f != compat.FALLBACK} == guest_features.OUTDATED_FALLBACKS
    assert guest_features.OUTDATED_CODES == {compat.CODE: compat.FALLBACK}


def test_the_refusal_names_the_missing_field_of_its_type_only_to_a_device_that_knows_the_code() -> None:
    request = RegistrationRequest.model_construct(type="github.update_issue", label_ci=None, review_once=None)
    assert compat.missing(request) == "label_ci"
    # a gated field is never the missing field of a refusal with `runner_outdated`
    assert compat.missing(RegistrationRequest.model_construct(type="github.comment", review_once=None)) is None
    assert compat.missing(RegistrationRequest.model_construct(type="task.set_title", label_ci=None)) is None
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
