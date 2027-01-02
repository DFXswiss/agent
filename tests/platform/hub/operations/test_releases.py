"""U-HUB-operations (ADR-695 addendum of 2026-12-14): check H3c of `POST /v1/device/operations` - the hub refuses a
`github.merge` of a release (a base `staging` or `main`, or a head `develop`, `staging` or `main` of the same repository
into any base) with `merge_release_base`, on the facts the device names in plaintext (`merge_release`), before anything
is forwarded to a device; a fact that was not read refuses as well, and a merge without facts is refused with a code
every runner knows (fail closed). The release pull request #1223 (`develop` -> `staging`) is refused."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.operations import releases
from agent_hub.operations.device_state import API
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import MERGE_TARGET, NO_IDENTITY, NOT_CONTRACT, Ops


def facts(base_release: bool | None = False, head_release: bool | None = False) -> dict[str, Any]:
    return {"base_release": base_release, "head_release": head_release}


def decide(ops: Ops, session: str, merge_release: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    body = ops.request(session, "github.merge", merge_release=merge_release)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return str(body["operation_id"]), dict(response.json())


@pytest.mark.parametrize(
    "found",
    [
        facts(base_release=True),  # into staging or main, from a feature branch
        facts(base_release=True, head_release=True),  # #1223: develop -> staging, and staging -> main
        facts(head_release=True),  # develop, staging or main of the same repository into any other base
        facts(base_release=None),  # the base could not be read
        facts(head_release=None),  # the head or its repository could not be read
    ],
)
def test_a_release_is_rejected_and_audited(ops: Ops, found: dict[str, Any]) -> None:
    _task, session = ops.session()
    operation, answer = decide(ops, session, found)
    assert answer == {"state": "rejected", "error_code": "merge_release_base"}
    assert ops.operation(operation)[:2] == ("rejected", "merge_release_base")
    assert ops.transitions(operation) == [
        (1, "received", None, ops.device.id),
        (2, "rejected", "merge_release_base", None),
    ]
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {
        "type": "github.merge",
        "error_code": "merge_release_base",
        "duplicate_of": None,
        "local_check": "passed",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[4])


def test_a_session_is_not_refused_for_being_a_session(ops: Ops) -> None:
    """ADR-1905 (the owner's decision of 2026-12-21, superseding the session refusal of ADR-1433): a `github.merge` that
    passed the release checks is no longer `denied` with `rights_denied` for coming from a session - red on the old
    state, which denied it. It is accepted and answered with the hub's merge request of the task owner; this scene's hub
    keeps no such pull request, so the request is refused `not_found` and nothing is queued (the whole path:
    tests/platform/hub/merging/test_session_merge.py)."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, facts())
    assert answer == {"state": "accepted", "merge_request": {"error": "not_found"}}
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert ops.audit(operation) == []  # a plain acceptance: the one audit row comes with the operation's end
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_merge_without_its_target_is_rejected_with_a_code_every_runner_knows(ops: Ops) -> None:
    """A runner before ADR-1905 names the release facts but no `merge_target`; it would merge on the device itself, so
    the hub refuses it (fail closed) with `runner_outdated`, which a device that does not know it reads as
    `rights_denied`, and asks nothing."""
    _task, session = ops.session()
    body = ops.request(session, "github.merge", merge_release=facts(), merge_target=None)
    response = ops.register(body)
    assert (response.status_code, response.json()) == (200, {"state": "rejected", "error_code": "rights_denied"})
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", "runner_outdated")
    assert ops.desk.rows("SELECT count(*) FROM hub.merge_request") == [(0,)]


def test_a_merge_without_the_facts_is_rejected_with_a_code_every_runner_knows(ops: Ops) -> None:
    """An older runner, or one that left the facts out: the hub cannot see the parameters, so it refuses (fail closed)
    with `runner_outdated`, which a device that does not know it reads as `rights_denied` - the code the decision
    parser of every runner takes -, never with `merge_release_base` (`agent_hub.compat`)."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, None)
    assert answer == {"state": "rejected", "error_code": "rights_denied"}
    assert ops.operation(operation)[:2] == ("rejected", "runner_outdated")


def test_the_refusal() -> None:
    assert releases.refusal("github.merge", None) == releases.OUTDATED_CODE == "runner_outdated"
    assert releases.refusal("github.merge", releases.ReleaseFacts(**facts(base_release=True))) == "merge_release_base"
    assert releases.refusal("github.comment", None) is None
    target = releases.MergeTarget.model_validate(MERGE_TARGET)
    assert releases.refusal("github.merge", releases.ReleaseFacts(**facts())) == "runner_outdated"  # no target
    assert releases.refusal("github.merge", releases.ReleaseFacts(**facts()), target) is None
    assert releases.refusal("github.merge", releases.ReleaseFacts(**facts(base_release=True)), target) == (
        "merge_release_base"
    )
    assert not hasattr(releases, "session_refusal")  # ADR-1905: no refusal of a session for being one


def test_other_types_need_no_facts(ops: Ops) -> None:
    _task, session = ops.session()
    assert ops.decide(session, "github.comment")[1] == {"state": "accepted"}


def test_the_facts_come_only_with_a_merge_that_passed_the_local_checks(ops: Ops) -> None:
    _task, session = ops.session()
    rejected = ops.request(
        session, "github.merge", local_check="rejected", error_code="merge_outdated", merge_release=facts()
    )
    for body in (rejected, ops.request(session, "github.comment", merge_release=facts())):
        response = ops.register(body, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/merge_release"]}},
        )


def test_the_hub_names_the_release_branches_with_limits_api_5() -> None:
    """The runner sends `merge_release` only to a hub with `limits.api` 5 (4 is ADR-1259's `dispatch_pull`), which names
    the branches it measures against (`tests/platform/hub/device/test_state.py` reads them in the device state), and
    `merge_target` only to a hub with 8 (ADR-1905)."""
    assert API >= 8  # 6: the hand-over of a registration (ADR-538 section 4b point 1); 8: `merge_target`
    assert releases.RELEASE_BASES == ("staging", "main")
    assert releases.RELEASE_HEADS == ("develop", "staging", "main")
