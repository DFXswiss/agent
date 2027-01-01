"""U-HUB-attention (derivation): every rule of ADR-076 section 2 as a table, the mappings against the contract
`contracts/enums/attention.json` (KOR-39)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.attention import derive
from agent_hub.attention.derive import Attention, Inputs, Operation
from agent_hub.orchestration.events import kind_of
from agent_hub.sessions.derive import MODEL_STOP_REASONS
from agent_hub.sessions.transitions import SESSION_FAILURE_REASONS
from agent_hub.tasks.pending import FILES_UNKNOWN, FILES_UNSAVED, PULL_MISSING, TERMINAL_OPEN
from tests.platform.contracts.harness import CONTRACTS

MAIN = uuid.UUID(int=1)
OP = uuid.UUID(int=2)
OLDER = uuid.UUID(int=3)
PERSON = uuid.UUID(int=4)
WAIT_UNTIL = datetime(2026, 12, 19, 18, 0, tzinfo=UTC)


def _inputs(task_state: str, **fields: Any) -> Inputs:
    fields.setdefault("main_id", MAIN)
    return Inputs(task_state=task_state, task_reason=fields.pop("task_reason", None), **fields)


def _op(
    op_type: str, state: str, code: str | None = None, *, superseded: bool = False, op_id: uuid.UUID = OP
) -> Operation:
    return Operation(op_id, op_type, state, code, superseded)


def test_the_categories_equal_the_contract() -> None:
    contract = json.loads((CONTRACTS / "enums" / "attention.json").read_text(encoding="utf-8"))
    found = {row["category"]: (row["order"], tuple(row["reasons"])) for row in contract["categories"]}
    assert found == dict(derive.CATEGORIES)
    assert [row["category"] for row in contract["categories"]] == list(derive.CATEGORIES)


def test_every_outcome_of_every_table_is_a_listed_reason_of_its_category() -> None:
    tables = (
        derive.FAILED_REASONS,
        derive.QUESTION_TYPES,
        derive.BLOCKING_CODES,
        derive.SCHEDULING_REASONS,
        derive.IDLE_REASONS,
    )
    outcomes = {outcome for table in tables for outcome in table.values()} | {derive.FAILED_DEFAULT}
    for category, reason in outcomes:
        assert reason in derive.CATEGORIES[category][1], (category, reason)
    assert set(derive.FAILED_REASONS) <= SESSION_FAILURE_REASONS
    codes = json.loads((CONTRACTS / "enums" / "operation-error-codes.json").read_text(encoding="utf-8"))["codes"]
    assert set(derive.BLOCKING_CODES) <= set(codes)
    assert {reason for _order, reasons in derive.CATEGORIES.values() for reason in reasons} >= derive.WG_WIDE


@pytest.mark.parametrize(
    ("inputs", "expected"),
    [
        # 1. closed wins over everything
        (_inputs("closed", main_state="failed", main_reason="oom"), Attention("done", "closed")),
        # 2. failed by the main session's reason
        (
            _inputs("failed", main_reason="budget_exceeded"),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (
            _inputs("failed", main_reason="credit_exhausted"),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (_inputs("failed", main_reason="unassigned"), Attention("needs_decision", "device_missing", "session", MAIN)),
        (
            _inputs("failed", main_reason="model_access_unavailable"),
            Attention("blocked", "model_access_missing", "session", MAIN),
        ),
        (_inputs("failed", main_reason="device_offline"), Attention("blocked", "device_unreachable", "session", MAIN)),
        (_inputs("failed", main_reason="device_shutdown"), Attention("blocked", "device_unreachable", "session", MAIN)),
        (_inputs("failed", main_reason="vm_start_failed"), Attention("blocked", "guest_error", "session", MAIN)),
        (_inputs("failed", main_reason="guest_unreachable"), Attention("blocked", "guest_error", "session", MAIN)),
        (_inputs("failed", main_reason="sandbox_failed"), Attention("blocked", "guest_error", "session", MAIN)),
        (_inputs("failed", main_reason="capacity_exhausted"), Attention("blocked", "no_capacity", "session", MAIN)),
        # HOT-34: the workgroup's VM was set aside and no replacement could be made - said as it is
        (_inputs("failed", main_reason="vm_set_aside"), Attention("blocked", "vm_set_aside", "session", MAIN)),
        (_inputs("failed", main_reason="agent_exited"), Attention("blocked", "session_failed", "session", MAIN)),
        (_inputs("failed", main_reason="oom"), Attention("blocked", "session_failed", "session", MAIN)),
        # the task's reason stands in for a missing main reason; no main session: no ref
        (_inputs("failed", task_reason="unassigned"), Attention("needs_decision", "device_missing", "session", MAIN)),
        (_inputs("failed", main_id=None), Attention("blocked", "session_failed")),
        # 3a. the task's open question or approval
        (
            _inputs("idle", main_state="idle", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (
            _inputs("idle", main_state="idle", asked=_op("human.approval", "succeeded")),
            Attention("needs_decision", "approval", "operation", OP),
        ),
        # ... also while subagents keep the task working, and for a stopped main session
        (
            _inputs("working", main_state="idle", subagent_working=True, asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (
            _inputs("idle", main_state="stopped", asked=_op("human.approval", "succeeded")),
            Attention("needs_decision", "approval", "operation", OP),
        ),
        # ... also while the main session works in a later turn the platform started (the store passes no question of
        # the turn it works in now) - ADR-076 addendum 2026-12-14
        (
            _inputs(
                "working",
                main_state="working",
                main_working=True,
                operation_running=True,
                asked=_op("human.question", "succeeded"),
            ),
            Attention("needs_decision", "question", "operation", OP),
        ),
        # ... before a refused operation of the last turn and a timed wait
        (
            _inputs(
                "idle",
                main_state="idle",
                asked=_op("human.question", "succeeded", op_id=OLDER),
                last_turn=[_op("github.push", "rejected", "github_not_connected")],
                retry_until=datetime(2026, 12, 14, 15, 0, tzinfo=UTC),
            ),
            Attention("needs_decision", "question", "operation", OLDER),
        ),
        # ... before every `blocked` record of a failed task (the answer starts its next main session) and of a quota
        # wait, but after a failure or a quota wait that needs another decision of a person first
        (
            _inputs("failed", main_reason="oom", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (
            _inputs("failed", main_reason="vm_start_failed", asked=_op("human.approval", "succeeded")),
            Attention("needs_decision", "approval", "operation", OP),
        ),
        (
            _inputs("failed", main_reason="budget_exceeded", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (
            _inputs(
                "idle",
                main_state="suspended",
                main_reason="model_quota_exhausted",
                asked=_op("human.question", "succeeded"),
            ),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (
            _inputs(
                "idle",
                main_state="suspended",
                main_reason="model_quota_exhausted",
                main_wait_until=WAIT_UNTIL,
                main_dfx_choice=True,
                asked=_op("human.question", "succeeded"),
            ),
            Attention("needs_decision", "quota_choice", "session", MAIN, WAIT_UNTIL),
        ),
        # ... after every other decision the answer needs first (`BEFORE_ANSWER`, Review 1 of #1229): a device of a
        # scheduling task, the credit of an idle task and of a refused operation
        (
            _inputs("scheduling", task_reason="no_device", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "device_missing"),
        ),
        (
            _inputs("scheduling", device_assigned=False, asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "device_missing"),
        ),
        (
            _inputs("idle", main_state="idle", main_reason="budget_exceeded", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (
            _inputs(
                "idle",
                main_state="idle",
                asked=_op("human.question", "succeeded", op_id=OLDER),
                last_turn=[_op("subagent.request", "denied", "budget_exceeded")],
            ),
            Attention("needs_decision", "credit_empty", "operation", OP),
        ),
        # ... but before a scheduling task that waits quietly, a pull request waiting for the merge and a conflict
        (
            _inputs("scheduling", task_reason="capacity_exhausted", asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (
            _inputs("idle", main_state="idle", pull="merge", asked=_op("human.approval", "succeeded")),
            Attention("needs_decision", "approval", "operation", OP),
        ),
        (
            _inputs("idle", main_state="idle", conflict_untold=True, asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        # ADR-1490: an escalation of the hub's supervision comes before the merge, after an untold conflict and a
        # question, and never while the task works
        (
            _inputs("idle", main_state="idle", pull="pull_review_missing", pulls_unfinished=True),
            Attention("blocked", "pulls_unfinished", "session", MAIN),
        ),
        (
            _inputs("idle", main_state="idle", conflict_untold=True, pulls_unfinished=True),
            Attention("blocked", "conflict_untold", "session", MAIN),
        ),
        (
            _inputs("idle", main_state="idle", pulls_unfinished=True, asked=_op("human.question", "succeeded")),
            Attention("needs_decision", "question", "operation", OP),
        ),
        (_inputs("working", main_state="working", pulls_unfinished=True), Attention("working", "working")),
        # ADR-1517 section 10: a device that takes no notice says nothing about the agent, so it has a record of its
        # own, after everything the hub knows of the pull requests
        (
            _inputs("idle", main_state="idle", pull="pull_review_missing", pulls_unheard=WAIT_UNTIL),
            Attention("blocked", "pulls_unheard", "session", MAIN),
        ),
        (
            _inputs("idle", main_state="idle", pulls_unfinished=True, pulls_unheard=WAIT_UNTIL),
            Attention("blocked", "pulls_unfinished", "session", MAIN),
        ),
        (
            _inputs("idle", main_state="idle", conflict_untold=True, pulls_unheard=WAIT_UNTIL),
            Attention("blocked", "conflict_untold", "session", MAIN),
        ),
        (_inputs("working", main_state="working", pulls_unheard=WAIT_UNTIL), Attention("working", "working")),
        # ... and never a closed task
        (
            _inputs("closed", main_state="stopped", asked=_op("human.question", "succeeded")),
            Attention("done", "closed"),
        ),
        # a question in the last turn is no refused operation: only `asked` opens a question
        (
            _inputs("idle", main_state="idle", last_turn=[_op("human.question", "succeeded")]),
            Attention("done", "idle"),
        ),
        # a refused question is a refused operation; another successful type does not matter
        (
            _inputs("idle", main_state="idle", last_turn=[_op("human.question", "denied", "rights_denied")]),
            Attention("blocked", "operation_refused", "operation", OP),
        ),
        (_inputs("idle", main_state="idle", last_turn=[_op("github.push", "succeeded")]), Attention("done", "idle")),
        # 3b. a refused operation with a blocking code
        (
            _inputs("idle", main_state="idle", last_turn=[_op("github.push", "rejected", "github_not_connected")]),
            Attention("needs_decision", "connection_missing", "operation", OP),
        ),
        (
            _inputs("idle", main_state="idle", last_turn=[_op("subagent.request", "denied", "budget_exceeded")]),
            Attention("needs_decision", "credit_empty", "operation", OP),
        ),
        (
            _inputs("idle", main_state="idle", last_turn=[_op("github.commit", "failed", "credit_exhausted")]),
            Attention("needs_decision", "credit_empty", "operation", OP),
        ),
        *[
            (
                _inputs("idle", main_state="idle", last_turn=[_op("github.push", state, code)]),
                Attention("blocked", "operation_refused", "operation", OP),
            )
            for state, code in (
                ("denied", "rights_denied"),
                ("failed", "repo_not_accessible"),
                ("rejected", "repo_not_allowed"),
                ("failed", "branch_protected"),
                ("rejected", "secret_detected"),
                ("expired", "model_not_allowed"),
            )
        ],
        # a subagent limit of the hub's settings (ADR-088 section 2), refused by the runner or the hub
        *[
            (
                _inputs("idle", main_state="idle", last_turn=[_op("subagent.request", state, "limit_exceeded")]),
                Attention("blocked", "limit_reached", "operation", OP),
            )
            for state in ("rejected", "denied")
        ],
        # other codes, a missing code, a non-final state and a superseded refusal do not matter
        (
            _inputs("idle", main_state="idle", last_turn=[_op("github.push", "failed", "non_fast_forward")]),
            Attention("done", "idle"),
        ),
        (
            _inputs("idle", main_state="idle", last_turn=[_op("github.push", "expired", "timeout")]),
            Attention("done", "idle"),
        ),
        (_inputs("idle", main_state="idle", last_turn=[_op("github.push", "failed")]), Attention("done", "idle")),
        (_inputs("idle", main_state="idle", last_turn=[_op("github.push", "accepted")]), Attention("done", "idle")),
        (
            _inputs(
                "idle",
                main_state="idle",
                last_turn=[_op("github.push", "rejected", "github_not_connected", superseded=True)],
            ),
            Attention("done", "idle"),
        ),
        # the newest operation that matters decides
        (
            _inputs(
                "idle",
                main_state="idle",
                last_turn=[
                    _op("github.push", "succeeded"),
                    _op("github.commit", "rejected", "secret_detected"),
                    _op("github.push", "rejected", "github_not_connected", op_id=OLDER),
                ],
            ),
            Attention("blocked", "operation_refused", "operation", OP),
        ),
        # ... and never while the main session works
        (
            _inputs(
                "working",
                main_state="working",
                main_working=True,
                last_turn=[_op("github.push", "rejected", "github_not_connected")],
            ),
            Attention("working", "working"),
        ),
        # 4. scheduling: the waiting reasons of KOR-41 first
        *[
            (_inputs("scheduling", main_state="requested", task_reason=reason, device_assigned=False), expected)
            for reason, expected in (
                ("no_device", Attention("needs_decision", "device_missing")),
                ("platform_access_required", Attention("needs_decision", "device_missing")),
                ("placement_offline", Attention("blocked", "device_unreachable")),
                ("credit_exhausted", Attention("needs_decision", "credit_empty")),
                ("wg_vm_limit", Attention("working", "queued")),
                ("placement_full", Attention("working", "queued")),
                ("keys_pending", Attention("working", "queued")),
            )
        ],
        (
            _inputs("scheduling", main_state="requested", device_assigned=False),
            Attention("needs_decision", "device_missing"),
        ),
        (
            _inputs("scheduling", main_state="requested", task_reason="device_offline"),
            Attention("blocked", "device_unreachable"),
        ),
        (
            _inputs("scheduling", main_state="requested", task_reason="capacity_exhausted"),
            Attention("working", "queued"),
        ),
        (_inputs("scheduling", main_id=None), Attention("working", "queued")),
        # 5. starting and working
        (_inputs("starting", main_state="vm_assigning"), Attention("working", "starting")),
        (_inputs("working", main_state="working", main_working=True), Attention("working", "working")),
        (
            _inputs("working", main_state="working", main_working=True, operation_running=True),
            Attention("working", "operation"),
        ),
        (_inputs("working", main_state="idle", subagent_working=True), Attention("working", "subagents")),
        (
            _inputs("working", main_state="idle", subagent_working=True, operation_running=True),
            Attention("working", "operation"),
        ),
        (
            _inputs("working", main_state="working", main_working=True, subagent_working=True),
            Attention("working", "working"),
        ),
        # 6. idle
        (_inputs("idle", main_state="idle"), Attention("done", "idle")),
        (
            _inputs("idle", main_state="idle", main_reason="budget_exceeded"),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (
            _inputs("idle", main_state="suspended", main_reason="credit_exhausted"),
            Attention("needs_decision", "credit_empty", "session", MAIN),
        ),
        (_inputs("idle", main_state="stopped", main_reason="agent_exited"), Attention("done", "idle")),
        # ADR-2911: an open step waits for its person until the task is closed - without a session, after one worked on
        # it, while one works, waits or failed, and before its own pull request and conflict
        (_inputs("idle", main_id=None, step_of=PERSON), Attention("needs_decision", "assigned", "user", PERSON)),
        (
            _inputs("idle", main_state="idle", step_of=PERSON, pull="merge", conflict_untold=True),
            Attention("needs_decision", "assigned", "user", PERSON),
        ),
        (
            _inputs("idle", main_id=None, step_of=PERSON, assigned_to=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON),
        ),
        (
            _inputs("idle", main_state="idle", main_reason="credit_exhausted", step_of=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON, need="credit_empty"),
        ),
        (
            _inputs("scheduling", task_reason="no_device", main_state="requested", step_of=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON, need="device_missing"),
        ),
        (
            _inputs("idle", main_state="suspended", main_wait_until=WAIT_UNTIL, main_dfx_choice=True, step_of=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON, need="quota_choice"),
        ),
        (
            _inputs("idle", main_state="suspended", main_wait_until=WAIT_UNTIL, step_of=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON),
        ),
        *(
            (_inputs(state, main_state=main, step_of=PERSON), Attention("needs_decision", "assigned", "user", PERSON))
            for state, main in (("scheduling", None), ("starting", "agent_starting"), ("working", "working"))
        ),
        (
            _inputs("failed", main_state="failed", step_of=PERSON),
            Attention("needs_decision", "assigned", "user", PERSON),
        ),
        (_inputs("closed", main_id=None, step_of=PERSON), Attention("done", "closed")),
    ],
)
def test_derivation(inputs: Inputs, expected: Attention) -> None:
    assert derive.derive(inputs) == expected


def test_a_main_session_waiting_for_model_quota() -> None:
    """ADR-081 section 5 (KOR-50): the choice of DFX access needs a person unless the task has the consent or the
    org's credit is exhausted; otherwise the task waits by itself. Both records carry the wait."""
    until = datetime(2026, 11, 21, 14, 5, tzinfo=UTC)
    waiting = {"main_state": "suspended", "main_reason": "model_quota_exhausted", "main_wait_until": until}
    choice = Attention("needs_decision", "quota_choice", "session", MAIN, until)
    wait = Attention("blocked", "quota_wait", "session", MAIN, until)
    assert derive.derive(_inputs("idle", main_dfx_choice=True, **waiting)) == choice
    assert derive.derive(_inputs("idle", main_dfx_choice=True, model_consent=True, **waiting)) == wait
    assert derive.derive(_inputs("idle", main_dfx_choice=True, credit_exhausted=True, **waiting)) == wait
    assert derive.derive(_inputs("idle", **waiting)) == wait
    # another pause of the main session is no quota wait
    assert derive.derive(_inputs("idle", main_state="suspended", main_reason="credit_exhausted")) == Attention(
        "needs_decision", "credit_empty", "session", MAIN
    )
    assert derive.derive(_inputs("idle", main_state="idle", main_reason="model_quota_exhausted")) == Attention(
        "done", "idle"
    )
    # 2026-12-19 (tasks #1718 and #2216): the reason outlives the wait the hub lifted (`wait_until` cleared); the
    # session waits for nothing - its next prompt resumes it - and the task shows no pause that goes on by itself
    lifted = {"main_state": "suspended", "main_reason": "model_quota_exhausted"}
    assert derive.derive(_inputs("idle", **lifted)) == Attention("done", "idle")
    assert derive.derive(_inputs("idle", main_dfx_choice=True, **lifted)) == Attention("done", "idle")
    assert not derive.waits("suspended", "model_quota_exhausted", None)
    assert derive.waits("suspended", "model_quota_exhausted", until)
    # Review 1 of #1859: an order without an access that still waits keeps its wait in no `wait_until` - the session
    # still waits; and credit first: while the org's credit is used up the device keeps it suspended
    assert derive.derive(_inputs("idle", main_order_waits=True, **lifted)) == Attention(
        "blocked", "quota_wait", "session", MAIN
    )
    assert derive.waits("suspended", "model_quota_exhausted", None, order_waits=True)
    assert not derive.waits("idle", None, None, order_waits=True)  # an order that waits pauses no idle session here
    assert derive.derive(_inputs("idle", credit_exhausted=True, **lifted)) == Attention(
        "needs_decision", "credit_empty", "session", MAIN
    )
    # a wait time holds any live main session (KOR-50: the item session_wait), an ended one never
    assert derive.derive(_inputs("working", main_state="working", main_wait_until=until)) == wait
    assert derive.derive(_inputs("starting", main_state="agent_starting", main_wait_until=until)) == wait
    assert derive.derive(_inputs("idle", main_state="stopped", main_wait_until=until)) == Attention("done", "idle")
    assert derive.derive(_inputs("scheduling", main_id=None, task_reason="no_device")) == Attention(
        "needs_decision", "device_missing"
    )
    for category, reason in (derive.QUOTA_CHOICE, derive.QUOTA_WAIT):
        assert reason in derive.CATEGORIES[category][1]


def test_a_main_session_held_by_the_urgency_rule() -> None:
    """Rule 2a a (ADR-1148 section 7): a held main session is `blocked/urgency_hold` without `wait_until`, before the
    quota wait its held order makes; the used-up credit is shown first; an ended main session is never held."""
    until = datetime(2026, 12, 14, 12, 15, tzinfo=UTC)
    held = Attention("blocked", "urgency_hold", "session", MAIN)
    credit = Attention("needs_decision", "credit_empty", "session", MAIN)
    # the wait of a held order: the runner suspends the session with `model_quota_exhausted`, the hub set its wait
    waiting = {"main_state": "suspended", "main_reason": "model_quota_exhausted", "main_wait_until": until}
    assert derive.derive(_inputs("idle", **waiting)) == Attention("blocked", "quota_wait", "session", MAIN, until)
    assert derive.derive(_inputs("idle", main_held=True, **waiting)) == held
    # never the choice of DFX access: a hold never crosses to it (section 2 point 7)
    assert derive.derive(_inputs("idle", main_held=True, main_dfx_choice=True, **waiting)) == held
    # held before the runner carried the order out
    assert derive.derive(_inputs("working", main_state="working", main_held=True)) == held
    # an open question of the task (rule 3a) shows above the hold, as above a quota wait, held idle or suspended;
    # the used-up credit of a held session stays above the question (`BEFORE_ANSWER`)
    asked = _op("human.question", "succeeded")
    question = Attention("needs_decision", "question", "operation", OP)
    assert derive.derive(_inputs("idle", main_state="idle", main_held=True, asked=asked)) == question
    assert derive.derive(_inputs("idle", main_held=True, asked=asked, **waiting)) == question
    assert derive.derive(_inputs("idle", main_held=True, credit_exhausted=True, asked=asked, **waiting)) == credit
    assert (
        derive.derive(_inputs("idle", main_state="idle", main_held=True, credit_exhausted=True, asked=asked)) == credit
    )
    # credit first (ADR-081 section 4 point 6): the hold shows the credit; a quota wait keeps its record (section 10)
    assert derive.derive(_inputs("idle", main_held=True, credit_exhausted=True, **waiting)) == credit
    assert derive.derive(_inputs("working", main_state="working", main_held=True, credit_exhausted=True)) == credit
    assert derive.derive(_inputs("idle", credit_exhausted=True, **waiting)).reason == "quota_wait"
    # an ended or missing main session is never held; a closed or failed task keeps its record
    assert derive.derive(_inputs("idle", main_state="stopped", main_held=True)) == Attention("done", "idle")
    assert derive.derive(_inputs("idle", main_state="failed", main_held=True)) == Attention("done", "idle")
    assert derive.derive(_inputs("idle", main_id=None, main_held=True)) == Attention("done", "unstarted")
    assert derive.derive(_inputs("closed", main_state="suspended", main_held=True)) == Attention("done", "closed")
    assert derive.derive(_inputs("failed", main_state="suspended", main_held=True, main_reason="oom")) == Attention(
        "blocked", "session_failed", "session", MAIN
    )
    assert derive.URGENCY_HOLD[1] in derive.CATEGORIES[derive.URGENCY_HOLD[0]][1]
    assert derive.CREDIT_EMPTY[1] in derive.CATEGORIES[derive.CREDIT_EMPTY[0]][1]
    assert derive.served("blocked", "urgency_hold", owner=MAIN, ref_id=MAIN) == {
        "agent_state": "paused",
        "since_kind": "paused",
        "overview": "no_agent",
        "situation": "paused",
        "work_state": "noagent",
        "next_action": "urgency",
        "waits_for": str(MAIN),
    }


WORK_BY_SITUATION = {
    "answer": "waiting",
    "person": "waiting",
    "merge": "merge",
    "decision": "waiting",
    "stuck": "noagent",
    "paused": "noagent",
    "pull": "noagent",
    "result": "noagent",
    "todo": "noagent",
    "working": "working",
}


def test_every_record_lies_in_exactly_one_task_state_of_dfx_work() -> None:
    """DFX-WORK-STATES: `merge` is the situation `merge`, `waiting`, `working` and `noagent` the rest of their overview,
    `done` the closed task - every reason of every category in exactly one state, in the design's order."""
    assert derive.WORK_STATES == ("merge", "waiting", "working", "noagent", "done")
    contract = CONTRACTS / "api" / "objects.json"
    row = json.loads(contract.read_text(encoding="utf-8"))["$defs"]["attention_row"]["properties"]["work_state"]
    assert tuple(row["anyOf"][0]["enum"]) == derive.WORK_STATES
    for category, (_order, reasons) in derive.CATEGORIES.items():
        for reason in reasons:
            found = derive.work_state_of(category, reason)
            situation = derive.situation_of(category, reason)
            expected = "done" if situation is None else WORK_BY_SITUATION[situation]
            assert found == expected, (category, reason)
            assert derive.served(category, reason, owner=MAIN, ref_id=None)["work_state"] == found
    assert derive.work_state_of("done", "closed") == "done"
    assert derive.work_state_of("needs_decision", "merge") == "merge"
    assert derive.work_state_of("needs_decision", "question") == "waiting"
    assert derive.work_state_of("working", "queued") == "working"
    assert derive.work_state_of("done", "unstarted") == "noagent"
    assert derive.work_state_of("unknown", "x") is None
    assert set(WORK_BY_SITUATION) == set(derive.SITUATIONS)


def test_an_operation_waiting_for_the_github_quota() -> None:
    """HOT-52: an operation of a live session waits for the GitHub account's quota and goes on by itself - a wait with
    its time, "In progress" only while something of the task works beside it (ADR-4783); a question of the last turn
    and the model-quota wait come first."""
    until = datetime(2026, 12, 2, 0, 34, 37, tzinfo=UTC)
    beside = _inputs("working", main_state="working", turn_runs=True, github_wait_until=until)
    assert derive.derive(beside) == Attention("working", "github_wait", None, None, until)
    wait = Attention("blocked", "github_wait", None, None, until)
    assert derive.derive(_inputs("working", main_state="idle", github_wait_until=until)) == wait
    assert derive.derive(_inputs("idle", main_state="idle", github_wait_until=until)) == wait
    model = datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
    assert derive.derive(_inputs("working", main_state="working", main_wait_until=model, github_wait_until=until)) == (
        Attention("blocked", "quota_wait", "session", MAIN, model)
    )
    assert derive.derive(_inputs("closed", github_wait_until=until)) == Attention("done", "closed")
    assert derive.derive(_inputs("scheduling", main_id=None, github_wait_until=until)).reason != "github_wait"
    assert derive.GITHUB_WAIT[1] in derive.CATEGORIES[derive.GITHUB_WAIT[0]][1]
    assert derive.overview_of(*derive.GITHUB_WAIT) == derive.OVERVIEW_NO_AGENT


def test_a_continuation_after_a_model_error_is_a_wait_with_its_time_and_never_work() -> None:
    """Rule 3d (FIX-02 amendment 2026-12-11): the platform continues a turn a model error ended by itself. Until then
    nothing works, so the task is paused and in no count of the working ones; one part in real work is enough for a
    task to work (KONZEPT E-106, ADR-4686)."""
    until = datetime(2026, 12, 11, 10, 0, 37, tzinfo=UTC)
    retry = Attention("blocked", "model_retry", None, None, until)
    assert derive.derive(_inputs("idle", main_state="idle", retry_until=until)) == retry
    works = _inputs("working", main_state="working", main_working=True, retry_until=until)
    assert derive.derive(works) == Attention("working", "working")
    helped = _inputs("working", main_state="idle", subagent_working=True, retry_until=until)
    assert derive.derive(helped) == Attention("working", "subagents")
    # a quota wait, a question of the last turn and a GitHub wait come first
    model = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
    assert derive.derive(_inputs("idle", main_state="idle", main_wait_until=model, retry_until=until)).reason == (
        "quota_wait"
    )
    assert derive.derive(_inputs("idle", main_state="idle", github_wait_until=model, retry_until=until)).reason == (
        "github_wait"
    )
    assert derive.derive(_inputs("closed", retry_until=until)) == Attention("done", "closed")
    assert derive.derive(_inputs("scheduling", main_id=None, retry_until=until)).reason != "model_retry"
    assert derive.MODEL_RETRY[1] in derive.CATEGORIES[derive.MODEL_RETRY[0]][1]
    assert derive.overview_of(*derive.MODEL_RETRY) == derive.OVERVIEW_NO_AGENT
    assert derive.situation_of(*derive.MODEL_RETRY) == derive.SITUATION_PAUSED
    assert derive.work_state_of(*derive.MODEL_RETRY) == derive.WORK_NO_AGENT


def test_a_stop_by_the_model_provider_is_its_own_reason_and_never_a_plain_idle() -> None:
    """ADR-4581: an idle task whose reason is a stop by the model provider is `needs_decision/model_refused`, a
    wait for a person (ADR-4686), before what its pull requests lack; while the platform's continuation is due the
    record names that time (rule 3d), and a task that works shows its work."""
    stopped = Attention("needs_decision", "model_refused", "session", MAIN)
    for reason in sorted(MODEL_STOP_REASONS):
        assert derive.derive(_inputs("idle", main_state="idle", task_reason=reason)) == stopped
    limited = _inputs("idle", main_state="idle", task_reason="model_rate_limit", pull="pull_review_missing")
    assert derive.derive(limited) == stopped
    assert derive.agent_state(*derive.MODEL_REFUSED) == "question"
    assert derive.situation_of(*derive.MODEL_REFUSED) == derive.SITUATION_DECISION
    assert derive.overview_of(*derive.MODEL_REFUSED) == derive.OVERVIEW_WAITING
    assert derive.MODEL_REFUSED[1] in derive.CATEGORIES[derive.MODEL_REFUSED[0]][1]
    until = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)
    due = _inputs("idle", main_state="idle", task_reason="model_rate_limit", retry_until=until)
    assert derive.derive(due) == Attention("blocked", "model_retry", None, None, until)
    # an open question of the task stays the record, as before every record that is not `BEFORE_ANSWER`
    asked = _inputs("idle", main_state="idle", task_reason="model_overloaded", asked=_op("human.question", "succeeded"))
    assert derive.derive(asked) == Attention("needs_decision", "question", "operation", OP)
    assert derive.derive(_inputs("idle", main_state="idle")) == Attention("done", "idle")


def test_a_refused_turn_on_a_silent_device_is_unknown_and_no_wait_for_a_person() -> None:
    """ADR-4686 with ADR-1517 section 10 (KONZEPT E-106): the runner continues a rate limit, an overload and a server
    error by itself, so once its device is known to be silent nobody knows whether the turn goes on. A refused login
    waits for a person in any case, a known time of the next try comes first, and an agent that was woken is not
    silent."""
    silent = {"main_state": "idle", "pulls_unheard": datetime(2026, 12, 31, 9, 0, tzinfo=UTC)}
    refused = Attention("needs_decision", "model_refused", "session", MAIN)
    for reason in sorted(MODEL_STOP_REASONS):
        unknown = Attention("blocked", "pulls_unheard", "session", MAIN)
        expected = unknown if reason in derive.CONTINUED_STOPS else refused
        assert derive.derive(_inputs("idle", **silent, task_reason=reason)) == expected
    limited = _inputs("idle", **silent, task_reason="model_rate_limit", retry_until=WAIT_UNTIL)
    assert derive.derive(limited) == Attention("blocked", "model_retry", None, None, WAIT_UNTIL)
    woken = _inputs("idle", **silent, task_reason="model_rate_limit", pulls_unfinished=True)
    assert derive.derive(woken) == refused


def test_a_subagent_that_stands_still_without_an_access_is_a_wait_with_its_cause() -> None:
    """Rules 3d and 6 (ADR-4686, KONZEPT E-106): a missing access has its cause and its beginning and no time, an
    instruction that waits for a used-up one has that time; what a person must do first and real work come before."""
    since = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    until = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    missing = Attention("blocked", "model_access_missing", "session", MAIN, since=since)
    for more in ({}, {"task_reason": "model_rate_limit"}, {"retry_until": until}, {"instruction_until": until}):
        assert derive.derive(_inputs("idle", main_state="idle", access_missing_since=since, **more)) == missing
    works = _inputs("working", main_state="working", main_working=True, access_missing_since=since)
    assert derive.derive(works) == Attention("working", "working")
    assert derive.derive(_inputs("closed", access_missing_since=since)) == Attention("done", "closed")
    waits = Attention("blocked", "quota_wait", "session", MAIN, until)
    assert derive.derive(_inputs("idle", main_state="idle", instruction_until=until)) == waits
    login = _inputs("idle", main_state="idle", task_reason="model_authentication_failed", instruction_until=until)
    assert derive.derive(login) == Attention("needs_decision", "model_refused", "session", MAIN)
    credit = _inputs("idle", main_state="idle", main_reason="credit_exhausted", instruction_until=until)
    assert derive.derive(credit) == Attention("needs_decision", "credit_empty", "session", MAIN)
    assert derive.derive(_inputs("working", main_state="working", main_working=True, instruction_until=until)) == (
        Attention("working", "working")
    )


def test_a_turn_that_stopped_early_or_that_nobody_checked_is_no_plain_idle() -> None:
    """ADR-4681 section 7: only a task that rests carries the reasons, what its pull requests lack comes first, and an
    ended session leaves nothing unchecked."""
    early = Attention("blocked", "ended_early", "session", MAIN)
    assert derive.derive(_inputs("idle", main_state="idle", ended_early=True)) == early
    unchecked = Attention("blocked", "end_unchecked", "session", MAIN)
    # an earlier early stop and a last turn nobody checked: whether that turn finished the work is unknown
    assert derive.derive(_inputs("idle", main_state="idle", ended_early=True, end_unchecked=True)) == unchecked
    assert derive.derive(_inputs("idle", main_state="stopped", ended_early=True, end_unchecked=True)) == early
    assert derive.derive(_inputs("idle", main_state="idle", end_unchecked=True)) == unchecked
    assert derive.derive(_inputs("idle", main_state="stopped", end_unchecked=True)) == Attention("done", "idle")
    for field in ("ended_early", "end_unchecked"):
        lacking = _inputs("idle", main_state="idle", pull="pull_review_missing", **{field: True})
        assert derive.derive(lacking) == Attention("done", "pull_review_missing")
        assert derive.derive(_inputs("working", main_state="working", **{field: True})).category == "working"
        assert derive.derive(_inputs("closed", **{field: True})) == Attention("done", "closed")
    unread = _inputs("idle", main_state="idle", result_unread=True, unsaved="files_unknown")
    assert derive.derive(unread) == Attention("blocked", "result_unread", "session", MAIN)
    for word in derive.UNSAVED:
        # its files stay on the device after the session ended as well
        for state in ("idle", "stopped"):
            found = derive.derive(_inputs("idle", main_state=state, unsaved=word))
            assert found == Attention("blocked", word, "session", MAIN)
        assert derive.derive(_inputs("closed", unsaved=word)) == Attention("done", "closed")
    assert set(derive.UNSAVED) == {PULL_MISSING, TERMINAL_OPEN, FILES_UNSAVED, FILES_UNKNOWN}
    assert derive.situation_of(*derive.ENDED_EARLY) == derive.SITUATION_STUCK
    assert derive.agent_state(*derive.ENDED_EARLY) == "failed"


def test_an_end_nobody_proved_never_counts_as_a_result() -> None:
    assert len(derive.UNPROVEN) == 6
    for reason in derive.UNPROVEN:
        assert derive.agent_state("blocked", reason) == "unknown"
        assert derive.situation_of("blocked", reason) == derive.SITUATION_STUCK
        assert derive.work_state_of("blocked", reason) == derive.WORK_NO_AGENT
        assert derive.next_action("blocked", reason) is None


def test_a_wake_the_hub_gave_up_is_shown_while_the_task_rests() -> None:
    """ADR-4685: a step the task waited for ended and the hub could not wake its agent for it. The idle task is
    `blocked/wake_undelivered`, before what its pull requests lack and after a stop by the model provider."""
    found = Attention("blocked", "wake_undelivered", "session", MAIN)
    assert derive.derive(_inputs("idle", main_state="idle", wake_undelivered=True)) == found
    lacking = _inputs("idle", main_state="idle", wake_undelivered=True, pull="pull_review_missing")
    assert derive.derive(lacking) == found
    refused = _inputs("idle", main_state="idle", wake_undelivered=True, task_reason="model_overloaded")
    assert derive.derive(refused).reason == "model_refused"
    assert derive.derive(_inputs("working", main_state="working", wake_undelivered=True)).category == "working"
    assert derive.agent_state("blocked", "wake_undelivered") == "failed"


def test_the_wait_for_a_wake_is_neither_work_nor_an_end() -> None:
    """KONZEPT E-106: while the hub wakes the agent for the end of a step, the idle task has a record of that wait -
    unknown while the agent's device is away, never `working` and never `done`. Only a live main session is woken."""
    since = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    waits = {"main_state": "idle", "wake_since": since}
    pending = Attention("blocked", "wake_pending", "session", MAIN)
    unknown = Attention("blocked", "wake_unknown", "session", MAIN)
    assert derive.derive(_inputs("idle", **waits)) == pending
    assert derive.derive(_inputs("idle", **waits, main_device_away=True)) == unknown
    assert derive.derive(_inputs("idle", **waits, pull="pull_review_missing", conflict_untold=True)) == pending
    assert derive.derive(_inputs("idle", **waits, wake_undelivered=True)).reason == "wake_undelivered"
    assert derive.derive(_inputs("idle", **waits, task_reason="model_overloaded")).reason == "model_refused"
    assert derive.derive(_inputs("working", main_state="working", wake_since=since)).category == "working"
    assert derive.derive(_inputs("closed", **waits)) == Attention("done", "closed")
    assert derive.derive(_inputs("idle", main_state="stopped", wake_since=since)) == Attention("done", "idle")
    # a device that is away changes nothing for a task that waits for no wake
    assert derive.derive(_inputs("idle", main_state="idle", main_device_away=True)) == Attention("done", "idle")
    for outcome in derive.QUIET_WAITS:
        assert outcome[1] in derive.CATEGORIES[outcome[0]][1]
        assert derive.situation_of(*outcome) == derive.SITUATION_PAUSED
        assert derive.agent_state(*outcome) == "paused"
        assert kind_of(*outcome) is None


def test_a_task_that_works_for_a_subagent_on_its_way_names_its_subagents() -> None:
    """ADR-4581, rule 5: a task whose main session ended its turn works while a subagent of it works or starts
    (`subagent_working` counts both) or an operation of it runs."""
    waiting = _inputs("working", main_state="idle", subagent_working=True)
    assert derive.derive(waiting) == Attention("working", "subagents")
    running = _inputs("working", main_state="idle", operation_running=True)
    assert derive.derive(running) == Attention("working", "operation")
    assert derive.agent_state("working", "subagents") == "working"


def test_a_task_of_which_nothing_works_names_the_test_or_the_subagent_it_waits_for() -> None:
    """ADR-4783: first the test, then the subagent; what works is named before both, and while a device is silent or a
    test cannot be seen the record promises neither wait."""
    test = {"main_state": "idle", "operation_running": True, "test_waits": True}
    helper = {"main_state": "idle", "subagent_working": True, "subagent_starts": True}
    assert derive.derive(_inputs("working", **test)) == Attention("working", "test_wait")
    assert derive.derive(_inputs("working", **helper)) == Attention("working", "subagent_wait")
    # the open request of the subagent is an operation too, and it waits for the same start
    assert derive.derive(_inputs("working", **helper, operation_running=True)).reason == "subagent_wait"
    assert derive.derive(_inputs("working", **{**helper, **test})).reason == "test_wait"
    assert derive.derive(_inputs("working", **test, machine_runs=True)).reason == "operation"
    assert derive.derive(_inputs("working", **test, turn_runs=True, main_working=True)).reason == "working"
    assert derive.derive(_inputs("working", **helper, turn_runs=True)).reason == "subagents"
    silent = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)
    assert derive.derive(_inputs("working", **test, silent_since=silent)).reason == "operation"
    assert derive.derive(_inputs("working", **helper, silent_since=silent)).reason == "subagents"
    assert derive.derive(_inputs("working", **test, run_untold=True)).reason == "operation"
    assert not {"test_wait", "subagent_wait"} & derive.UNNAMED_REASONS


def test_a_session_that_stands_still_until_its_continuation_is_paused_not_working() -> None:
    """P1 of 2026-12-22: tasks stopped by a `429` showed `working` while nothing ran until a person pushed them; the
    task's state word says `paused` while the platform's continuation of the turn is due."""
    assert derive.agent_state(*derive.MODEL_RETRY) == "paused"
    assert derive.SINCE_KINDS[derive.agent_state(*derive.MODEL_RETRY)] == "paused"
    assert derive.agent_state(derive.WORKING, "working") == "working"
