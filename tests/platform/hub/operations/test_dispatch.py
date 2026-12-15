"""U-HUB-operations (ADR-1259 section 3, rule E-76): check H4c of `POST /v1/device/operations` - the hub decides from
its own links of the task (`hub.pr_link`) whether the branch of a `github.workflow_dispatch` belongs to a pull request
of the task, on the link tags the device names in plaintext (`dispatch_pull`), and refuses the type without them (fail
closed); an accepted dispatch answers the tag the hub matched, also on a repetition. Another task's pull request, a tag
of another epoch or workgroup and a branch without a pull request (no tag) are refused alike."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.operations import dispatch
from agent_hub.operations.device_state import API
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, NOT_CONTRACT, Ops, tag

TYPE = "github.workflow_dispatch"
LINKED = tag("pull-1")
OTHER = tag("pull-2")


def link(ops: Ops, task: str, value: str, *, epoch: int = 1, session: str | None = None, person: bool = False) -> None:
    """A link of the task: one a device registered for a session, or one a person made by the address (`linked_by`)."""
    wg = ops.scene.sessions[session][1] if session is not None else ops.desk.wg
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, now())",
        wg,
        epoch,
        value,
        task,
        None if person else session,
        ops.scene.writer.id if person else None,
    )


def body(ops: Ops, session: str, facts: dict[str, Any] | None, **options: Any) -> dict[str, Any]:
    found = ops.request(session, TYPE, **options)
    if facts is not None:
        found["dispatch_pull"] = facts
    return found


def decide(ops: Ops, session: str, facts: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    found = body(ops, session, facts)
    response = ops.register(found)
    assert response.status_code == 200, response.text
    return str(found["operation_id"]), dict(response.json())


def test_the_hub_takes_the_facts_from_limits_api_3() -> None:
    assert API == 3  # the runner names `dispatch_pull` only to a hub with `limits.api` 3 or more
    assert dispatch.MAX_TAGS == 20


def test_a_branch_of_a_pull_request_of_the_task_is_accepted_with_the_tag_the_hub_matched(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    operation, answer = decide(ops, session, {"epoch": 1, "tags": [OTHER, LINKED]})
    assert answer == {"state": "accepted", "dispatch_pull": {"tag": LINKED}}
    assert ops.operation(operation)[:2] == ("accepted", None)
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.accepted", "ok")
    # a repetition answers the decision again
    repeated = ops.register(body(ops, session, {"epoch": 1, "tags": [OTHER, LINKED]}, operation=operation))
    assert repeated.json() == {**answer, "replayed": True}


def test_the_first_tag_in_the_order_of_the_registration_wins(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    link(ops, task, OTHER, session=session)
    assert decide(ops, session, {"epoch": 1, "tags": [OTHER, LINKED]})[1]["dispatch_pull"] == {"tag": OTHER}
    assert decide(ops, session, {"epoch": 1, "tags": [LINKED, OTHER]})[1]["dispatch_pull"] == {"tag": LINKED}


def test_a_pull_request_a_person_linked_to_the_task_counts(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, person=True)
    assert decide(ops, session, {"epoch": 1, "tags": [LINKED]})[1] == {
        "state": "accepted",
        "dispatch_pull": {"tag": LINKED},
    }


@pytest.mark.parametrize(
    ("facts", "other_task", "epoch"),
    [
        ({"epoch": 1, "tags": []}, False, 1),  # a branch without an open pull request
        ({"epoch": 1, "tags": [OTHER]}, False, 1),  # a pull request that is no link of any task
        ({"epoch": 1, "tags": [LINKED]}, True, 1),  # another task's pull request
        ({"epoch": 2, "tags": [LINKED]}, False, 1),  # the tag of another epoch
    ],
)
def test_a_branch_that_belongs_to_no_pull_request_of_the_task_is_rejected_and_audited(
    ops: Ops, facts: dict[str, Any], other_task: bool, epoch: int
) -> None:
    task, session = ops.session()
    if other_task:
        other, other_session = ops.session()
        link(ops, other, LINKED, session=other_session)
    else:
        link(ops, task, LINKED, session=session, epoch=epoch)
    operation, answer = decide(ops, session, facts)
    assert answer == {"state": "rejected", "error_code": "rights_denied"}
    assert ops.operation(operation)[:2] == ("rejected", "rights_denied")
    assert ops.transitions(operation) == [
        (1, "received", None, ops.device.id),
        (2, "rejected", "rights_denied", None),
    ]
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {
        "type": TYPE,
        "error_code": "rights_denied",
        "duplicate_of": None,
        "local_check": "passed",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[4])


def test_a_dispatch_without_the_facts_is_rejected(ops: Ops) -> None:
    """A runner that leaves the facts out: the hub cannot tell which pull request the branch belongs to (fail
    closed)."""
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    operation, answer = decide(ops, session, None)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.operation(operation)[:2] == ("rejected", "params_invalid")


def test_a_repetition_after_the_link_was_removed_names_no_tag(ops: Ops) -> None:
    """The device then has no decision and starts nothing (`decision_missing` on the device)."""
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    found = body(ops, session, {"epoch": 1, "tags": [LINKED]})
    assert ops.register(found).json()["dispatch_pull"] == {"tag": LINKED}
    ops.desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", LINKED)
    assert ops.register(found).json() == {"state": "accepted", "replayed": True}


def test_the_facts_come_only_with_a_dispatch_that_passed_the_local_checks(ops: Ops) -> None:
    _task, session = ops.session()
    facts = {"epoch": 1, "tags": [LINKED]}
    for found in (
        body(ops, session, facts, local_check="rejected", error_code="rights_denied"),
        {**ops.request(session, "github.comment"), "dispatch_pull": facts},
    ):
        response = ops.register(found, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/dispatch_pull"]}},
        )
    # the runner's own refusal needs no facts
    refused = body(ops, session, None, local_check="rejected", error_code="params_invalid")
    assert ops.register(refused).json() == {"state": "rejected", "error_code": "params_invalid"}


@pytest.mark.parametrize(
    "facts",
    [
        {"epoch": 1},
        {"tags": [LINKED]},
        {"epoch": 0, "tags": [LINKED]},
        {"epoch": 1, "tags": ["short"]},
        {"epoch": 1, "tags": [tag(str(n)) for n in range(21)]},
        {"epoch": 1, "tags": [LINKED], "number": 1},
    ],
)
def test_facts_outside_the_contract_are_refused(ops: Ops, facts: dict[str, Any]) -> None:
    _task, session = ops.session()
    response = ops.register(body(ops, session, facts), extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


def test_other_types_need_no_facts_and_get_no_tag(ops: Ops) -> None:
    _task, session = ops.session()
    assert ops.decide(session, "github.comment")[1] == {"state": "accepted"}
