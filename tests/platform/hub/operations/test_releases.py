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
from tests.platform.hub.operations.support import NO_IDENTITY, NOT_CONTRACT, Ops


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


def test_a_session_never_merges_a_pull_request_that_is_no_release(ops: Ops) -> None:
    """ADR-1433 (owner's words of 2026-12-16: "der claude session selbst sollte es nicht zustehen zu mergen, eigentlich
    ist das agent hub arbeit"): a `github.merge` that passed the release checks is `denied` with `rights_denied`, a code
    every runner knows, and audited - the hub merges, else a person. Red on the old state: it was accepted."""
    _task, session = ops.session()
    operation, answer = decide(ops, session, facts())
    assert answer == {"state": "denied", "error_code": "rights_denied"}
    assert ops.operation(operation)[:2] == ("denied", "rights_denied")
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.denied", "denied")
    assert audit[4]["error_code"] == "rights_denied"
    contracts_registry().validate("audit/operation.denied.json", audit[4])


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
    assert releases.refusal("github.merge", releases.ReleaseFacts(**facts())) is None
    assert releases.refusal("github.comment", None) is None
    assert releases.session_refusal("github.merge") == releases.SESSION_CODE == "rights_denied"
    assert releases.session_refusal("github.comment") is None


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
    the branches it measures against (`tests/platform/hub/device/test_state.py` reads them in the device state)."""
    assert API >= 5  # 6: the hand-over of a registration (ADR-538 section 4b point 1)
    assert releases.RELEASE_BASES == ("staging", "main")
    assert releases.RELEASE_HEADS == ("develop", "staging", "main")
