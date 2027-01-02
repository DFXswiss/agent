"""U-HUB-operations (ADR-1259 section 3, rule E-76): check H4c of `POST /v1/device/operations` - the hub decides from
its own links of the task (`hub.pr_link`) whether the branch of a `github.workflow_dispatch` belongs to a pull request
of the task, on the link tags the device names in plaintext (`dispatch_pull`), and on the fact `workflow` whether the
workflow file may run as the branch holds it; it refuses the type without the facts (fail closed). An accepted dispatch
answers the tag the hub matched, a refused one its reason, both also on a repetition. Another task's pull request, a
tag of another epoch or workgroup and a branch without a pull request (no tag) are refused alike; a changed or new
workflow file is refused before the tags are matched, a missing or unknown fact fails closed. The decision is one
lookup per registration (ADR-1191)."""

from __future__ import annotations

from typing import Any, cast
from uuid import uuid4

import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.operations import dispatch
from agent_hub.operations.device_state import API
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.operations.support import NO_IDENTITY, NOT_CONTRACT, Ops, tag

TYPE = "github.workflow_dispatch"
LINKED = tag("pull-1")
OTHER = tag("pull-2")
SAME = "same"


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


def facts(*tags: str, epoch: int = 1, workflow: str | None = SAME) -> dict[str, Any]:
    found: dict[str, Any] = {"epoch": epoch, "tags": list(tags)}
    return found if workflow is None else {**found, "workflow": workflow}


def body(ops: Ops, session: str, named: dict[str, Any] | None, **options: Any) -> dict[str, Any]:
    found = ops.request(session, TYPE, **options)
    if named is not None:
        found["dispatch_pull"] = named
    return found


def decide(ops: Ops, session: str, named: dict[str, Any] | None, **options: Any) -> tuple[str, dict[str, Any]]:
    found = body(ops, session, named)
    response = ops.register(found, **options)
    assert response.status_code == 200, response.text
    return str(found["operation_id"]), dict(response.json())


def test_the_hub_takes_the_facts_from_limits_api_4() -> None:
    assert API >= 4  # the runner names `dispatch_pull` only to a hub with `limits.api` 4 or more (5: #1228)
    assert dispatch.MAX_TAGS == 20


def test_a_branch_of_a_pull_request_of_the_task_is_accepted_with_the_tag_the_hub_matched(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    found = body(ops, session, facts(OTHER, LINKED))
    operation = str(found["operation_id"])
    answer = ops.register(found).json()
    assert answer == {"state": "accepted", "dispatch_pull": {"tag": LINKED}}
    assert ops.operation(operation)[:2] == ("accepted", None)
    assert ops.audit(operation) == []  # a plain acceptance: the one audit row comes with the operation's end
    # a repetition answers the decision again
    assert ops.register(found).json() == {**answer, "replayed": True}


def test_the_first_tag_in_the_order_of_the_registration_wins(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    link(ops, task, OTHER, session=session)
    assert decide(ops, session, facts(OTHER, LINKED))[1]["dispatch_pull"] == {"tag": OTHER}
    assert decide(ops, session, facts(LINKED, OTHER))[1]["dispatch_pull"] == {"tag": LINKED}


def test_a_pull_request_a_person_linked_to_the_task_counts(ops: Ops) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, person=True)
    assert decide(ops, session, facts(LINKED))[1] == {"state": "accepted", "dispatch_pull": {"tag": LINKED}}


def rejected(ops: Ops, operation: str, code: str) -> None:
    assert ops.operation(operation)[:2] == ("rejected", code)
    assert ops.transitions(operation) == [(1, "received", None, ops.device.id), (2, "rejected", code, None)]
    (audit,) = ops.audit(operation)
    assert audit[:2] == ("operation.rejected", "rejected")
    assert audit[4] == {"type": TYPE, "error_code": code, "duplicate_of": None, "local_check": "passed", **NO_IDENTITY}
    contracts_registry().validate("audit/operation.rejected.json", audit[4])


@pytest.mark.parametrize(
    ("named", "other_task", "epoch"),
    [
        (facts(workflow=None), False, 1),  # a branch without an open pull request: nothing more was read
        (facts(), False, 1),
        (facts(OTHER), False, 1),  # a pull request that is no link of any task
        (facts(LINKED), True, 1),  # another task's pull request
        (facts(LINKED, epoch=2), False, 1),  # the tag of another epoch
        (facts(OTHER, workflow="modified"), False, 1),  # no tag matches: the unknown fact is not reached
    ],
)
def test_a_branch_that_belongs_to_no_pull_request_of_the_task_is_rejected_with_its_reason(
    ops: Ops, named: dict[str, Any], other_task: bool, epoch: int
) -> None:
    task, session = ops.session()
    if other_task:
        other, other_session = ops.session()
        link(ops, other, LINKED, session=other_session)
    else:
        link(ops, task, LINKED, session=session, epoch=epoch)
    found = body(ops, session, named)
    answer = ops.register(found, extensions=NOT_CONTRACT if named.get("workflow") == "modified" else None).json()
    assert answer == {"state": "rejected", "error_code": "rights_denied", "dispatch_pull": {"refused": "not_own"}}
    rejected(ops, str(found["operation_id"]), "rights_denied")
    # a repetition answers the same reason without a lookup
    repeated = ops.register(found, extensions=NOT_CONTRACT if named.get("workflow") == "modified" else None).json()
    assert repeated == {**answer, "replayed": True}


@pytest.mark.parametrize(("workflow", "reason"), [("changed", "workflow_changed"), ("new", "workflow_new")])
def test_a_changed_or_new_workflow_file_is_rejected_whatever_the_tags_say(ops: Ops, workflow: str, reason: str) -> None:
    """Also on the head branch of the task's own pull request: a person dispatches a workflow the branch changed or
    added; the hub checks the fact before the tags."""
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    for named in (facts(LINKED, workflow=workflow), facts(workflow=workflow)):
        found = body(ops, session, named)
        answer = ops.register(found).json()
        assert answer == {"state": "rejected", "error_code": "rights_denied", "dispatch_pull": {"refused": reason}}
        rejected(ops, str(found["operation_id"]), "rights_denied")
        assert ops.register(found).json() == {**answer, "replayed": True}


@pytest.mark.parametrize("workflow", [None, "modified", "SAME"])
def test_a_matching_tag_without_a_known_workflow_fact_fails_closed(ops: Ops, workflow: str | None) -> None:
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    operation, answer = decide(ops, session, facts(LINKED, workflow=workflow), extensions=NOT_CONTRACT)
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    rejected(ops, operation, "params_invalid")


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
    found = body(ops, session, facts(LINKED))
    assert ops.register(found).json()["dispatch_pull"] == {"tag": LINKED}
    ops.desk.execute("DELETE FROM hub.pr_link WHERE tag = %s", LINKED)
    assert ops.register(found).json() == {"state": "accepted", "replayed": True}


def test_the_facts_come_only_with_a_dispatch_that_passed_the_local_checks(ops: Ops) -> None:
    _task, session = ops.session()
    named = facts(LINKED)
    for found in (
        body(ops, session, named, local_check="rejected", error_code="rights_denied"),
        {**ops.request(session, "github.comment"), "dispatch_pull": named},
    ):
        response = ops.register(found, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": ["/dispatch_pull"]}},
        )
    # the runner's own refusal needs no facts, and its repetition names no reason
    refused = body(ops, session, None, local_check="rejected", error_code="params_invalid")
    assert ops.register(refused).json() == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.register(refused).json() == {"state": "rejected", "error_code": "params_invalid", "replayed": True}


@pytest.mark.parametrize(
    "named",
    [
        {"epoch": 1},
        {"tags": [LINKED]},
        {"epoch": 0, "tags": [LINKED]},
        {"epoch": 1, "tags": ["short"]},
        {"epoch": 1, "tags": [tag(str(n)) for n in range(21)]},
        {"epoch": 1, "tags": [LINKED], "number": 1},
        {"epoch": 1, "tags": [LINKED], "workflow": "x" * 33},
        {"epoch": 1, "tags": [LINKED], "workflow": 1},
    ],
)
def test_facts_outside_the_contract_are_refused(ops: Ops, named: dict[str, Any]) -> None:
    _task, session = ops.session()
    response = ops.register(body(ops, session, named), extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


def coordinated(ops: Ops, task: str) -> None:
    """The task's working mode `coordinator` switched on by a person (ADR-1417)."""
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/coordinator", json={}).status_code == 200


def test_a_light_check_is_admitted_only_for_a_task_in_the_coordinator_mode(ops: Ops) -> None:
    """ADR-1478: the fact `light` of a task without the working mode `coordinator` is refused with its reason, also on
    a repetition; with the mode on (and the switch, on in the test hub) the same dispatch is decided like any other.
    A repetition of the refusal keeps its reason: with the mode on since, the tag that matches says the light rule
    refused it; a light check of another task's pull request refused before the mode was on repeats as `not_own`."""
    task, session = ops.session()
    link(ops, task, LINKED, session=session)
    found = body(ops, session, {**facts(LINKED), "light": True})
    foreign = body(ops, session, {**facts(OTHER), "light": True})
    assert ops.register(foreign).json()["dispatch_pull"] == {"refused": "light_not_coordinated"}
    answer = ops.register(found).json()
    refusal = {
        "state": "rejected",
        "error_code": "rights_denied",
        "dispatch_pull": {"refused": "light_not_coordinated"},
    }
    assert answer == refusal
    rejected(ops, str(found["operation_id"]), "rights_denied")
    assert ops.register(found).json() == {**refusal, "replayed": True}
    # the fact `workflow` comes first
    changed = ops.register(body(ops, session, {**facts(LINKED, workflow="changed"), "light": True})).json()
    assert changed["dispatch_pull"] == {"refused": "workflow_changed"}
    coordinated(ops, task)
    admitted = decide(ops, session, {**facts(LINKED), "light": True})[1]
    assert admitted == {"state": "accepted", "dispatch_pull": {"tag": LINKED}}
    assert ops.register(found).json() == {**refusal, "replayed": True}
    assert ops.register(foreign).json()["dispatch_pull"] == {"refused": "not_own"}
    # an own branch is still needed: a light check of another task's pull request is `not_own`
    assert decide(ops, session, {**facts(OTHER), "light": True})[1]["dispatch_pull"] == {"refused": "not_own"}


def test_light_is_true_or_absent(ops: Ops) -> None:
    _task, session = ops.session()
    response = ops.register(body(ops, session, {**facts(LINKED), "light": False}), extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_a_light_check_needs_the_switch_and_reads_the_mode_only_then() -> None:
    """`light_allowed`: no lookup while the switch `coordinator_light_on_push` is off; one probe of the task's mode row
    while it is on."""
    calls: list[str] = []

    class Rows:
        def __init__(self, row: tuple[int] | None) -> None:
            self.row = row

        def execute(self, sql: str, _params: object) -> Rows:
            calls.append(sql)
            return self

        def fetchone(self) -> tuple[int] | None:
            return self.row

    def connection(row: tuple[int] | None) -> dispatch.Connection:
        """A stand-in of the hub's connection that answers `row` to every statement and records the statements."""
        return cast(dispatch.Connection, Rows(row))

    on = Switches("dev", frozenset({features.COORDINATOR_LIGHT_ON_PUSH}))
    task: Any = uuid4()
    assert not dispatch.light_allowed(connection((1,)), None, task)
    assert not dispatch.light_allowed(connection((1,)), Switches("prd"), task)
    assert calls == []
    assert dispatch.light_allowed(connection((1,)), on, task)
    assert not dispatch.light_allowed(connection(None), on, task)
    assert calls == [dispatch.COORDINATED, dispatch.COORDINATED]
    light = dispatch.DispatchFacts(epoch=1, tags=[LINKED], workflow=SAME, light=True)
    refused = dispatch.decide(connection(None), TYPE, light, wg_id=uuid4(), task_id=task, switches=on)
    assert refused == dispatch.Decision(code="rights_denied", reason=dispatch.LIGHT)
    rejected_code = ("rejected", "rights_denied")
    assert dispatch.replayed_refusal(TYPE, light, rejected_code) == refused  # nothing allowed: light
    # allowed now: a tag of the task that matches now says the refusal was the light rule, none says `not_own`
    assert dispatch.replayed_refusal(TYPE, light, rejected_code, lambda: True, lambda _facts: True) == refused
    assert dispatch.replayed_refusal(TYPE, light, rejected_code, lambda: True) == dispatch.Decision(
        code="rights_denied", reason=dispatch.NOT_OWN
    )
    plain = dispatch.DispatchFacts(epoch=1, tags=[LINKED], workflow=SAME)
    assert dispatch.replayed_refusal(
        TYPE, plain, rejected_code, lambda: True, lambda _facts: True
    ) == dispatch.Decision(code="rights_denied", reason=dispatch.NOT_OWN)


def test_other_types_need_no_facts_and_get_no_tag(ops: Ops) -> None:
    _task, session = ops.session()
    assert ops.decide(session, "github.comment")[1] == {"state": "accepted"}


def test_the_decision_is_one_lookup_and_none_for_other_types() -> None:
    """ADR-1191: `decide` reads `hub.pr_link` at most once; the hub's other answers need no lookup."""
    calls: list[str] = []

    class Connection:
        def execute(self, sql: str, _params: object) -> Connection:
            calls.append(sql)
            return self

        def fetchone(self) -> tuple[str] | None:
            return (LINKED,)

    wg, task = uuid4(), uuid4()
    connection: Any = Connection()
    known = dispatch.DispatchFacts(epoch=1, tags=[LINKED], workflow=SAME)
    decision = dispatch.decide(connection, TYPE, known, wg_id=wg, task_id=task)
    assert decision == dispatch.Decision(tag=LINKED)
    assert len(calls) == 1
    assert dispatch.answer(decision) == {"dispatch_pull": {"tag": LINKED}}
    assert dispatch.refused_field(decision) == {}
    assert dispatch.decide(connection, "github.comment", known, wg_id=wg, task_id=task) is None
    assert dispatch.answer(None) == dispatch.refused_field(None) == {}
    assert dispatch.replayed_refusal("github.comment", known, ("rejected", "rights_denied")) is None
    assert dispatch.replayed_refusal(TYPE, None, ("rejected", "rights_denied")) is None
    assert dispatch.replayed_refusal(TYPE, known, ("rejected", "params_invalid")) is None
    assert len(calls) == 1
