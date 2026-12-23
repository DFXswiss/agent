"""U-RUN-rules: the runner applies the hub's question rule (ADR-2194, the switch `work_through`;
`agent_runner.rules.questions`).

The device state names the closed list of what only a person can do. The runner hands it with the start of a main
session of a guest with the change `WORK-THROUGH`, and refuses a `human.question`, `human.approval` or
`person.request` of such a session whose `reason` is none of the list with `question_needs_reason`. Without a rule (an
older hub, the switch off) nothing is handed or checked; an older guest and a subagent are never checked; a rule out of
form refuses visibly.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import questions as guest_rule
from agent_hub.features import WORK_THROUGH, Switches
from agent_hub.sessions import question_rule as hub_rule
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed, PrecheckResult, prechecks
from agent_runner.rules import op_prechecks, questions, session_request
from agent_runner.sessions.extensions import request_amenders
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

RULE = hub_rule.rule(Switches("dev", frozenset({WORK_THROUGH})))
ON: dict[str, Any] = {"question_rule": RULE}
OFF: dict[str, Any] = {"question_rule": hub_rule.rule(Switches("prd"))}
REASONS = ("sign_in", "missing_access", "reserved_approval", "order_conflict")


@pytest.fixture(autouse=True)
def _no_starts() -> Any:
    questions.forget()
    yield
    questions.forget()


def session(depth: int = 0, session_id: str = "0193000b-0000-7000-8000-000000000001") -> LocalSession:
    return LocalSession(
        id=session_id,
        task_id="0193000b-0000-7000-8000-000000000002",
        org_id="0193000b-0000-7000-8000-000000000003",
        wg_id="0193000b-0000-7000-8000-000000000005",
        vm_id="vm-00000001",
        parent_id=None if depth == 0 else "0193000b-0000-7000-8000-000000000009",
        depth=depth,
        state="sandbox_ready",
        claude_session_id=None,
        model_access="platform",
        model_id=None,
        owner_id=None,
        created_at=datetime(2026, 12, 23, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


def device(monkeypatch: pytest.MonkeyPatch, desired: dict[str, Any] | None, *, current: bool = True) -> Any:
    """A daemon context whose last device state is `desired` and whose guests have the change `WORK-THROUGH` when
    `current`."""
    monkeypatch.setattr(questions, "_desired", lambda _context: desired)

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        assert feature is guest_features.QUESTION_RULE
        return current

    monkeypatch.setattr(questions, "current_guest", current_guest)
    return SimpleNamespace(pool=None)


def check(context: Any, op_type: str, params: dict[str, Any], sess: LocalSession | None = None) -> PrecheckResult:
    request = SimpleNamespace(context=context, session=sess or session(), params=params, operation=None)
    assert op_type in questions.TYPES
    return asyncio.run(questions.check(request))  # type: ignore[arg-type]


def refused(context: Any, op_type: str, params: dict[str, Any], sess: LocalSession | None = None) -> dict[str, Any]:
    with pytest.raises(CheckFailed) as failed:
        check(context, op_type, params, sess)
    return failed.value.error()


def params(op_type: str, **extra: Any) -> dict[str, Any]:
    if op_type == "person.request":
        return {"person": "0193000b-0000-7000-8000-000000000043", "title": "t", "text": "q", **extra}
    return {"question": "q", **extra}


# ------------------------------------------------------------------------------------------------- the rule's form


def test_the_rule_of_the_device_state() -> None:
    assert questions.of(ON) == {"reasons": list(REASONS)}
    # an older hub (no field), the switch off (null) and no device state yet: no rule
    for desired in ({}, OFF, None):
        assert questions.of(desired) is None


@pytest.mark.parametrize(
    "value",
    [
        "sign_in",
        [],
        {"reasons": []},
        {"reasons": "sign_in"},
        {"reasons": ["sign_in", "sign_in"]},
        {"reasons": ["Sign-In"]},
        {"reasons": [1]},
        {"reasons": ["x"] * 17},
        {"reasons": ["sign_in"], "more": 1},
    ],
)
def test_a_rule_out_of_form_is_missing(value: Any) -> None:
    with pytest.raises(questions.RuleMissing):
        questions.of({"question_rule": value})
    assert guest_rule.reasons_of(value) is None


# ------------------------------------------------------------------------------------------------- the pre-check


@pytest.mark.parametrize("op_type", questions.TYPES)
@pytest.mark.parametrize("reason", REASONS)
def test_every_reason_of_the_rule_passes(monkeypatch: pytest.MonkeyPatch, op_type: str, reason: str) -> None:
    assert check(device(monkeypatch, ON), op_type, params(op_type, reason=reason)) == PrecheckResult()


@pytest.mark.parametrize("op_type", questions.TYPES)
@pytest.mark.parametrize("reason", [None, "design", "method", "sign_out"])
def test_a_question_without_a_reason_of_the_rule_is_refused(
    monkeypatch: pytest.MonkeyPatch, op_type: str, reason: str | None
) -> None:
    """No reason, or one the rule does not name (an unknown reason): `question_needs_reason` with the sentence that
    tells the session to evaluate, decide, record and go on."""
    extra = {} if reason is None else {"reason": reason}
    error = refused(device(monkeypatch, ON), op_type, params(op_type, **extra))
    assert error == {"code": "question_needs_reason", "message": guest_rule.REFUSED}
    assert "consistent with what exists, and professional" in error["message"]
    assert "record the decision with its reason" in error["message"]


@pytest.mark.parametrize("desired", [{}, OFF, None])
@pytest.mark.parametrize("op_type", questions.TYPES)
def test_without_a_rule_every_question_passes_as_before(
    monkeypatch: pytest.MonkeyPatch, desired: dict[str, Any] | None, op_type: str
) -> None:
    """The switch off, an older hub without the field, or no device state yet: nothing is checked, and a reason a
    session sends is accepted and ignored."""
    ctx = device(monkeypatch, desired)
    assert check(ctx, op_type, params(op_type)) == PrecheckResult()
    assert check(ctx, op_type, params(op_type, reason="sign_in")) == PrecheckResult()
    assert check(ctx, op_type, params(op_type, reason="design")) == PrecheckResult()


@pytest.mark.parametrize("op_type", questions.TYPES)
def test_an_older_guest_asks_as_before(monkeypatch: pytest.MonkeyPatch, op_type: str) -> None:
    """A guest without `WORK-THROUGH` got no rule and was never told of a reason: its session is not checked."""
    assert check(device(monkeypatch, ON, current=False), op_type, params(op_type)) == PrecheckResult()


@pytest.mark.parametrize("op_type", questions.TYPES)
def test_a_subagent_is_left_to_the_hub(monkeypatch: pytest.MonkeyPatch, op_type: str) -> None:
    """The hub denies a subagent's question with `rights_denied` (check H4); the device does not answer first."""
    assert check(device(monkeypatch, ON), op_type, params(op_type), session(depth=1)) == PrecheckResult()


def test_a_rule_out_of_form_refuses_visibly(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = device(monkeypatch, {"question_rule": {"reasons": []}})
    error = refused(ctx, "human.question", params("human.question", reason="sign_in"))
    assert error == {"code": "upstream_error", "message": questions.MISSING}


def test_a_start_with_a_rule_out_of_form_is_refused_visibly_not_passed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A start whose device state names a malformed rule hands no rule to the guest, but it is not recorded as a start
    without a rule: the session's questions are refused with `upstream_error`, never passed unchecked (Review 1 of
    #2194 at d05281e)."""
    ctx = device(monkeypatch, {"question_rule": {"reasons": []}})
    request: dict[str, Any] = {}
    asyncio.run(questions.amend(ctx, session(), request))
    assert request == {}
    for op_type in questions.TYPES:
        error = refused(ctx, op_type, params(op_type, reason="sign_in"))
        assert error == {"code": "upstream_error", "message": questions.MISSING}
    # once the hub names a readable rule again, the session is checked by it
    monkeypatch.setattr(questions, "_desired", lambda _context: ON)
    assert refused(ctx, "human.question", params("human.question"))["code"] == "question_needs_reason"


def test_a_session_started_without_the_rule_is_checked_from_its_next_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """The switch went on while the session ran: its guest passes `AskUserQuestion` on as before, so the question that
    comes of it reaches the person; the next start carries the rule and is checked."""
    ctx = device(monkeypatch, OFF)
    request: dict[str, Any] = {}
    asyncio.run(questions.amend(ctx, session(), request))
    assert request == {}
    monkeypatch.setattr(questions, "_desired", lambda _context: ON)
    assert check(ctx, "human.question", params("human.question")) == PrecheckResult()
    asyncio.run(questions.amend(ctx, session(), request))
    assert request == {"question_rule": RULE}
    assert refused(ctx, "human.question", params("human.question"))["code"] == "question_needs_reason"
    # a daemon restart forgets the starts: the device state decides alone
    questions.forget()
    assert refused(ctx, "human.question", params("human.question"))["code"] == "question_needs_reason"


def test_the_prechecks_are_registered() -> None:
    assert set(op_prechecks.PRECHECKS) == {"human.question", "human.approval", "person.request"}
    found = prechecks()
    for op_type in questions.TYPES:
        assert found[op_type] is questions.check


# ------------------------------------------------------------------------------------------------- the start


@pytest.mark.parametrize(
    ("depth", "current", "desired", "expected"),
    [
        (0, True, ON, True),
        (1, True, ON, False),  # a subagent never asks a person
        (0, False, ON, False),  # an older guest refuses the field
        (0, True, OFF, False),  # the switch off
        (0, True, {}, False),  # an older hub
        (0, True, {"question_rule": {"reasons": []}}, False),  # out of form: handed to no guest
    ],
)
def test_the_rule_goes_with_a_main_session_of_a_guest_that_applies_it(
    monkeypatch: pytest.MonkeyPatch, depth: int, current: bool, desired: dict[str, Any], expected: bool
) -> None:
    request: dict[str, Any] = {}
    asyncio.run(questions.amend(device(monkeypatch, desired, current=current), session(depth), request))
    assert request == ({"question_rule": RULE} if expected else {})


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    found = {item.name: item for item in request_amenders()}
    assert found["rules.questions"].amend is questions.amend
    assert found["rules.questions"].on_resume
    assert [item.name for item in session_request.AMENDERS] == [
        "rules.personal",
        "rules.questions",
        "rules.early_stop",
        "rules.moved_target",
    ]


# ------------------------------------------------------------------------------------------------- the form of reason


@pytest.mark.parametrize("op_type", questions.TYPES)
def test_the_formal_check_takes_a_reason_name(op_type: str) -> None:
    """The device checks only the form of a reason; which names count is the hub's rule (rule E-76)."""
    rule = checks.TYPES[op_type].fields["reason"]
    for good in (*REASONS, "design"):
        assert rule(good), good
    for bad in ("", "Sign_in", "1x", "a" * 33, 1, None, "sign in"):
        assert not rule(bad), bad
    assert "reason" not in checks.TYPES[op_type].required


# ------------------------------------------------------------------------------------------------- older guests


def test_an_older_guest_reads_the_refusal_as_params_invalid() -> None:
    """A guest without `WORK-THROUGH` knows no `question_needs_reason`; it may read the refusal of another session of
    its task or workgroup (`get_operation`, `list_operations`, `list_workgroup_operations`)."""
    answer = {"operation_id": "x", "status": "rejected", "error": {"code": "question_needs_reason", "message": "m"}}
    assert guest_features.without_question_codes(answer) == {
        **answer,
        "error": {"code": "params_invalid", "message": "m"},
    }
    assert guest_features.without_question_codes({"status": "pending"}) == {"status": "pending"}
    assert guest_features.question_code(None) is None
    assert guest_features.question_code("timeout") == "timeout"
    assert [
        guest_features.code_for("question_needs_reason", forks=True, moves=True, questions=current)
        for current in (True, False)
    ] == ["question_needs_reason", "params_invalid"]
    assert (guest_features.QUESTION_RULE, guest_features.without_question_codes) in guest_features.older_forms()
    assert guest_features.QUESTION_RULE.name == "WORK-THROUGH"


def test_the_sentences_fit_an_operation_error() -> None:
    for text in (guest_rule.REFUSED, guest_rule.ASK_REFUSED, questions.MISSING):
        assert 1 <= len(text) <= 1024
        assert text.isascii()
        assert text.isprintable()
        assert text.endswith(".")
    for reason in REASONS:
        assert reason in guest_rule.REFUSED
        assert reason in guest_rule.ASK_REFUSED
    assert "human.question" in guest_rule.ASK_REFUSED
