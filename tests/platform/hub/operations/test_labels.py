"""U-HUB-operations (ADR-983): check H3a of `POST /v1/device/operations` - the hub refuses every operation that would
add the label `ci` without a defect-free Review 1 of the pull request's current head, before anything is forwarded to a
device, on the facts the device names in plaintext (`label_ci`), and every type that sets labels without them (fail
closed); the refusal is recorded in the operation rows and the audit. The incident of DFXswiss/agent#980 (the label `CI`
added while Review 1 of the head had found two defects) is refused."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_hub import compat
from agent_hub.operations import labels
from agent_hub.operations import register as register_module
from agent_hub.operations.device_state import API
from agent_runner.subagents.guest_features import LABEL_CODES
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_release_rules import orchestrator

ROOT = Path(__file__).resolve().parents[4]
LABEL_TYPES = ("github.create_issue", "github.update_issue", "github.update_pull_request")
BLOCKED = {"requested": True, "present": False, "review1": False, "person": False}
RUNNER_CODES_BEFORE_983 = frozenset(
    {
        "unknown_type",
        "params_invalid",
        "repo_not_allowed",
        "repo_not_accessible",
        "branch_protected",
        "branch_exists",
        "non_fast_forward",
        "path_invalid",
        "secret_detected",
        "size_exceeded",
        "github_not_connected",
        "not_found",
        "limit_exceeded",
        "budget_exceeded",
        "credit_exhausted",
        "rights_denied",
        "hub_unreachable",
        "upstream_error",
        "timeout",
        "model_not_allowed",
        "tree_mismatch",
        "no_changes",
        "workvm_unavailable",
        "identity_forbidden",
        "identity_unavailable",
        "conflict_markers",
        "conflicts_unresolved",
        "merge_outdated",
        "merge_pending",
        "merge_unsupported",
        "workspace_dirty",
        "device_failed",
        "repo_read_only",
        "mode_not_instructed",
        "mode_needs",
        "device_short",
    }
)
"""`agent_runner.operations.extensions.OPERATION_ERROR_CODES` of 0cfe1158, the production release before ADR-983: the
decision parser of such a runner takes a refusal only with one of these codes."""


def facts(requested: bool = True, present: bool | None = False, review1: bool | None = False) -> dict[str, Any]:
    return {"requested": requested, "present": present, "review1": review1, "person": False}


def without_person(named: dict[str, Any]) -> dict[str, Any]:
    """The facts as a runner from before #3317 names them."""
    return {name: value for name, value in named.items() if name != "person"}


def decide(ops: Ops, session: str, op_type: str, label_ci: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    body = ops.request(session, op_type, label_ci=label_ci)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


def test_the_types_that_set_labels_are_those_of_the_contracts() -> None:
    contracts = json.loads((ROOT / "contracts/ops/objects.json").read_text("utf-8"))["$defs"]
    setting = {
        f"github.{name[len('params_github_') :]}"
        for name, schema in contracts.items()
        if name.startswith("params_github_")
        and "labels" in schema.get("properties", {})
        and name != "params_github_list_issues"
    }
    assert setting == set(LABEL_TYPES)
    assert {*LABEL_TYPES, "web.request"} == labels.LABEL_TYPES  # a web request may reach a GitHub API
    assert API >= 2  # the runner sends `label_ci` only to a hub with `limits.api` 2 or more


@pytest.mark.parametrize("op_type", LABEL_TYPES)
def test_adding_ci_without_a_clean_review_1_is_rejected_and_audited(ops: Ops, op_type: str) -> None:
    _task, session = ops.session()
    operation, answer = decide(ops, session, op_type, BLOCKED)
    assert answer == {"state": "rejected", "error_code": "label_forbidden"}
    assert ops.operation(operation)[:2] == ("rejected", "label_forbidden")
    assert ops.transitions(operation) == [
        (1, "received", None, ops.device.id),
        (2, "rejected", "label_forbidden", None),
    ]
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {
        "type": op_type,
        "error_code": "label_forbidden",
        "duplicate_of": None,
        "local_check": "passed",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[4])


def test_the_incident_of_980_is_rejected(ops: Ops) -> None:
    """DFXswiss/agent#980, 2026-12-11T17:57:53Z: `dfx-agent[bot]` added the label `CI` to the pull request while
    Review 1 of its head had found two defects - the device read no defect-free Review 1 of the head."""
    _task, session = ops.session()
    assert decide(ops, session, "github.update_pull_request", facts(review1=False))[1] == {
        "state": "rejected",
        "error_code": "label_forbidden",
    }


@pytest.mark.parametrize("op_type", LABEL_TYPES)
def test_a_type_that_sets_labels_without_the_facts_is_rejected(ops: Ops, op_type: str) -> None:
    """An older runner, or one that leaves the facts out: the hub cannot see the parameters, so it refuses with
    `runner_outdated` (`labels.OUTDATED_CODE`) and answers it in a code that runner reads (`compat.FALLBACK`). The
    incident of 2026-12-14: the hub answered `label_forbidden`, which the decision parser of a runner without ADR-983
    refused as an invalid answer and retried until every `github.update_pull_request` of that runner expired as
    `hub_unreachable` ten minutes later."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, op_type, None)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.operation(operation)[:2] == ("rejected", "runner_outdated")  # the hub's record names the reason
    assert ops.transitions(operation)[-1] == (2, "rejected", "runner_outdated", None)
    assert set(answer) <= {"state", "replayed", "error_code"}  # the fields an older parser takes for a refusal


def test_a_runner_that_knows_the_code_reads_runner_outdated_and_the_missing_field(ops: Ops) -> None:
    """A device that announced `code.runner_outdated` gets the code and the field the hub needs, also on a
    repetition."""
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [compat.KNOWS_CODE], ops.device.id)
    _task, session = ops.session()
    body = ops.request(session, "github.update_pull_request", label_ci=None)
    expected = {"state": "rejected", "error_code": "runner_outdated", "runner_outdated": {"needs": "label_ci"}}
    assert ops.register(body).json() == expected
    assert ops.register(body).json() == {**expected, "replayed": True}


def test_the_refusal_without_facts_is_a_code_a_runner_without_adr_983_knows() -> None:
    assert labels.OUTDATED_CODE != labels.CODE
    assert labels.OUTDATED_CODE == compat.CODE
    for op_type in LABEL_TYPES:
        assert compat.device_code(labels.OUTDATED_CODE, knows=False, op_type=op_type) in RUNNER_CODES_BEFORE_983
    assert labels.CODE not in RUNNER_CODES_BEFORE_983
    assert LABEL_CODES[labels.CODE] == compat.FALLBACK  # what a guest without ADR-983 gets as well
    assert labels.refusal("github.update_pull_request", None) == "runner_outdated"
    assert labels.refusal("github.update_pull_request", labels.LabelFacts(**BLOCKED)) == "label_forbidden"
    assert labels.refusal("github.update_pull_request", labels.LabelFacts(**facts(requested=False))) is None
    assert labels.refusal("github.comment", None) is None


@pytest.mark.parametrize(
    "label_ci",
    [
        facts(requested=False, present=None, review1=None),  # other labels, a removal of ci, no labels at all
        facts(present=True, review1=None),  # keeping the ci a person set
        facts(present=False, review1=True),  # ci after a defect-free Review 1 of the current head
    ],
)
def test_other_labels_a_kept_ci_and_ci_after_a_clean_review_1_are_accepted(ops: Ops, label_ci: dict[str, Any]) -> None:
    _task, session = ops.session()
    for op_type in LABEL_TYPES:
        assert decide(ops, session, op_type, label_ci)[1] == {"state": "accepted"}, op_type


@pytest.mark.parametrize("label_ci", [facts(present=None, review1=None), facts(present=False, review1=None)])
def test_a_fact_that_was_not_read_never_lets_ci_through(ops: Ops, label_ci: dict[str, Any]) -> None:
    _task, session = ops.session()
    assert decide(ops, session, "github.update_pull_request", label_ci)[1]["error_code"] == "label_forbidden"


def test_a_web_request_that_would_put_ci_on_an_issue_is_rejected(ops: Ops) -> None:
    """A `web.request` with a vault item may reach a GitHub API: the hub judges it on its facts (it never carries a
    Review 1), and refuses one without them."""
    _task, session = ops.session()
    rejected = {"state": "rejected", "error_code": "label_forbidden"}
    assert decide(ops, session, "web.request", facts(review1=False, present=None))[1] == rejected
    assert decide(ops, session, "web.request", None)[1] == {"state": "rejected", "error_code": "params_invalid"}
    assert decide(ops, session, "web.request", facts(requested=False, present=None))[1]["state"] != "rejected"


def test_other_types_ignore_the_facts_and_need_none(ops: Ops) -> None:
    _task, session = ops.session()
    assert decide(ops, session, "github.comment", None)[1] == {"state": "accepted"}
    assert decide(ops, session, "github.comment", BLOCKED)[1] == {"state": "accepted"}
    assert decide(ops, session, "github.get_issue", None)[1] == {"state": "accepted"}


def test_the_facts_come_only_with_a_registration_that_passed_the_local_checks(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.update_pull_request", local_check="rejected", error_code="label_forbidden")
    assert "label_ci" not in body
    assert ops.register(body).json() == {"state": "rejected", "error_code": "label_forbidden"}  # the runner's refusal
    body = ops.request(
        session, "github.update_pull_request", local_check="rejected", error_code="label_forbidden", label_ci=BLOCKED
    )
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/label_ci"]}},
    )


@pytest.mark.parametrize(
    "label_ci",
    [
        {"requested": True, "present": False},
        {"requested": "yes", "present": False, "review1": False},
        {"requested": True, "present": 0, "review1": False},
        {**BLOCKED, "head": "a" * 40},
    ],
)
def test_facts_outside_the_contract_are_refused(ops: Ops, label_ci: dict[str, Any]) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.update_pull_request", label_ci=label_ci)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


def test_the_refusal_comes_after_the_rights_and_before_the_limits_and_the_slot(ops: Ops) -> None:
    _task, session = ops.session()
    holder, _answer = ops.decide(session, dedupe="same")
    body = ops.request(session, "github.update_pull_request", dedupe="same", label_ci=BLOCKED)
    answer = ops.register(body).json()
    assert answer == {"state": "rejected", "error_code": "label_forbidden"}
    assert ops.slot_holder("same") == holder
    assert register_module._type_refusal.__doc__ is not None


@pytest.mark.parametrize(
    ("op_type", "label_ci", "refused"),
    [
        ("github.update_pull_request", None, True),
        ("github.update_pull_request", labels.LabelFacts(**facts()), True),
        ("github.update_pull_request", labels.LabelFacts(**facts(present=True, review1=None)), False),
        ("github.update_pull_request", labels.LabelFacts(**facts(present=None, review1=True)), False),
        ("github.update_pull_request", labels.LabelFacts(**facts(requested=False, present=None, review1=None)), False),
        ("github.update_pull_request", labels.LabelFacts(**without_person(facts(requested=False))), True),
        ("github.comment", None, False),
        ("github.comment", labels.LabelFacts(**without_person(facts())), False),
    ],
)
def test_the_rule(op_type: str, label_ci: labels.LabelFacts | None, refused: bool) -> None:
    assert labels.refused(op_type, label_ci) is refused


@pytest.mark.parametrize("op_type", [*LABEL_TYPES, "web.request"])
def test_a_label_that_names_who_waits_for_whom_is_refused(ops: Ops, op_type: str) -> None:
    """DFXswiss/agent#3240, `waits-for:owner-login` (#3317): refused whatever the facts of `ci` say, also after a
    defect-free Review 1, and recorded as every refusal."""
    _task, session = ops.session()
    for others in (facts(requested=False, present=None, review1=None), facts(present=True, review1=True)):
        operation, answer = decide(ops, session, op_type, {**others, "person": True})
        assert answer == {"state": "rejected", "error_code": "label_forbidden"}
        assert ops.operation(operation)[:2] == ("rejected", "label_forbidden")


def test_labels_that_name_no_person_are_taken(ops: Ops) -> None:
    _task, session = ops.session()
    for op_type in LABEL_TYPES:
        named = {**facts(requested=False, present=None, review1=None), "person": False}
        assert decide(ops, session, op_type, named)[1] == {"state": "accepted"}, op_type


@pytest.mark.parametrize("op_type", [*LABEL_TYPES, "web.request"])
@pytest.mark.parametrize(
    "named",
    [
        facts(requested=False, present=None, review1=None),
        facts(present=True, review1=None),
        facts(present=False, review1=True),
        facts(),
    ],
)
def test_facts_that_do_not_say_whether_a_person_is_named_are_refused(
    ops: Ops, op_type: str, named: dict[str, Any]
) -> None:
    """A runner from before #3317: the hub cannot tell whether its labels name `waits-for:<login>`, so it refuses
    whatever the facts of `ci` say, in a code that runner reads."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, op_type, without_person(named))
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.operation(operation)[:2] == ("rejected", "runner_outdated")


def test_a_runner_that_knows_the_code_reads_runner_outdated_without_the_person(ops: Ops) -> None:
    """The registration names `label_ci`, so the answer names no missing field, also on a repetition."""
    ops.desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", [compat.KNOWS_CODE], ops.device.id)
    _task, session = ops.session()
    body = ops.request(session, "github.update_pull_request", label_ci=without_person(facts(requested=False)))
    expected = {"state": "rejected", "error_code": "runner_outdated"}
    assert ops.register(body).json() == expected
    assert ops.register(body).json() == {**expected, "replayed": True}


def test_a_null_for_the_person_is_outside_the_contract(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.update_pull_request", label_ci={**facts(), "person": None})
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_the_hosted_orchestrator_sets_ci_as_its_person_may(ops: Ops) -> None:
    """ADR-4749, group C. Red before: `label_forbidden`, although the person may set the label at any time."""
    session = orchestrator(ops)
    for op_type in LABEL_TYPES:
        for named in (BLOCKED, facts(present=None, review1=None)):
            assert decide(ops, session, op_type, named)[1]["state"] == "accepted"


def test_the_opening_for_the_hosted_orchestrator_reaches_nobody_else(ops: Ops) -> None:
    """A subagent of its session, an ordinary session of the same person, a name of a person in the labels, and a
    device that names no facts stay refused."""
    session = orchestrator(ops)
    task = ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
    _other, ordinary = ops.session()
    assert decide(ops, ordinary, LABEL_TYPES[2], BLOCKED)[1]["error_code"] == "label_forbidden"
    assert decide(ops, session, LABEL_TYPES[2], {**BLOCKED, "person": True})[1]["error_code"] == "label_forbidden"
    ops.desk.execute("UPDATE hub.session SET depth = 1 WHERE id = %s", session)  # a session below the main one
    assert ops.desk.rows("SELECT depth FROM hub.session WHERE task_id = %s", task) == [(1,)]
    assert decide(ops, session, LABEL_TYPES[2], BLOCKED)[1]["error_code"] == "label_forbidden"
