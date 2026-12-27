"""U-RUN-rules: no session asks a question, and the runner applies the hub's question rule (ADR-2911, the successor of
ADR-2194; the switch `work_through`; `agent_runner.rules.questions`).

Every `human.question` and `human.approval` of a main session is refused with `question_needs_reason`, whatever its
start held. The device state names the closed list of what only a person can do. The runner hands it with the start of a
main session of a guest with the change `WORK-THROUGH`, records in its own store what that start handed the guest
(`runner.session_question_rule`), and refuses a `person.request`, the open step of a person, of a session whose start
handed the rule and whose `reason` is none of its reasons with the same code. The reason of a session whose guest holds
no rule - the switch off, an older hub, an older guest, a rule out of form, a start before the record - is not checked.
The record survives a restart of the daemon. A rule out of form is logged, never applied.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_guest import questions as guest_rule
from agent_hub.features import WORK_THROUGH, Switches
from agent_hub.sessions import question_rule as hub_rule
from agent_runner.operations import checks
from agent_runner.operations.extensions import CheckFailed, PrecheckResult, prechecks
from agent_runner.rules import op_prechecks, questions, session_request
from agent_runner.sessions import service as session_service
from agent_runner.sessions.extensions import request_amenders, state_observers
from agent_runner.sessions.records import LocalSession
from agent_runner.store.migrate import migrate
from agent_runner.subagents import guest_features

RULE = hub_rule.rule(Switches("dev", frozenset({WORK_THROUGH})))
ON: dict[str, Any] = {"question_rule": RULE}
OFF: dict[str, Any] = {"question_rule": hub_rule.rule(Switches("prd"))}
REASONS = ("sign_in", "missing_access", "reserved_approval", "order_conflict", "security")


class Pool:
    """The runner's store on its own PostgreSQL database: a connection per use, so every `asyncio.run` gets its own
    and a new `Pool` of the same database is a daemon after a restart (nothing in memory, the store as it was)."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as conn:
            yield conn


class Log:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        pass


@pytest.fixture
def store(runner_dsn: str) -> str:
    assert migrate(runner_dsn).status == "applied"
    return runner_dsn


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


def device(
    monkeypatch: pytest.MonkeyPatch,
    store: str,
    desired: dict[str, Any] | None,
    *,
    current: bool = True,
    attempts: bool = False,
    named: bool = False,
) -> Any:
    """A daemon context on the runner store `store` whose last device state is `desired` and whose guests have the
    change `WORK-THROUGH` when `current`, `WORK-THROUGH-ACCEPTED` as well when `named` or `attempts`, and
    `WORK-THROUGH-HANDOVER` as well when `attempts`; `form` is the acknowledgement such a guest gives (`start`)."""
    monkeypatch.setattr(questions, "_desired", lambda _context: desired)

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        if feature is guest_features.QUESTION_RULE:
            return current
        if feature is guest_features.QUESTION_ACCEPTED:
            return named or attempts
        assert feature is guest_features.QUESTION_ATTEMPT
        return attempts

    monkeypatch.setattr(questions, "current_guest", current_guest)
    form = questions.BY_NEITHER
    if current and attempts:
        form = questions.BY_ATTEMPT
    elif current and named:
        form = questions.BY_RULE
    return SimpleNamespace(pool=Pool(store), log=Log(), form=form)


def journal(context: Any) -> Any:
    """The journal's parts the observer uses: the daemon's log (`SessionEnv.log`)."""
    return SimpleNamespace(env=SimpleNamespace(log=lambda line: context.log.write(line + "\n")))


def observed(context: Any, body: dict[str, Any], sess: LocalSession | None = None) -> None:
    """The guest's `session.state` record `body` of the session, as the runner's journal hands it to the observer the
    rules area registers (`agent_runner.sessions.journal.session_state`)."""
    [observer] = [found for found in state_observers() if found.name == "rules.questions"]

    async def handled() -> None:
        async with context.pool.connection() as conn:
            await observer.handle(journal(context), conn, sess or session(), body)

    asyncio.run(handled())


def accept(context: Any, sess: LocalSession | None = None, state: str = questions.ACCEPTED_STATE) -> None:
    """The guest's `session.state` record of the session (`observed`): with `sandbox_ready` the guest accepted the
    start; a guest with `WORK-THROUGH` alone names neither its rule nor its attempt."""
    observed(context, {"state": state, "at": "2026-12-23T00:00:00.000Z"}, sess)


def start(context: Any, sess: LocalSession | None = None, *, accepted: bool = True) -> dict[str, Any]:
    """A start of the session (`amend`) that its guest accepted unless not `accepted`, acknowledged in the form of the
    device's guests (`device`): by the attempt, by the rule, or naming neither (`accept`); the request it hands the
    guest."""
    request: dict[str, Any] = {}
    asyncio.run(questions.amend(context, sess or session(), request))
    form = getattr(context, "form", questions.BY_NEITHER)
    if accepted and form == questions.BY_ATTEMPT:
        accept_attempt(context, request[guest_rule.ATTEMPT], request.get(guest_rule.FIELD), sess)
    elif accepted and form == questions.BY_RULE:
        accept_named(context, request.get(guest_rule.FIELD), sess)
    elif accepted:
        accept(context, sess)
    return request


def check(context: Any, op_type: str, params: dict[str, Any], sess: LocalSession | None = None) -> PrecheckResult:
    operation = SimpleNamespace(type=op_type)
    request = SimpleNamespace(context=context, session=sess or session(), params=params, operation=operation)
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


@pytest.mark.parametrize("op_type", questions.QUESTIONS)
@pytest.mark.parametrize("current", [True, False], ids=["guest", "older_guest"])
@pytest.mark.parametrize(
    "desired", [ON, OFF, {}, None, {"question_rule": {"reasons": []}}], ids=["on", "off", "older_hub", "none", "form"]
)
def test_every_question_of_a_main_session_is_refused(
    monkeypatch: pytest.MonkeyPatch, store: str, desired: dict[str, Any] | None, current: bool, op_type: str
) -> None:
    """ADR-2911: a session asks no question, whatever its start held - the rule, none with the switch off, on an older
    hub or an older guest, or one out of form -, before its first start as well, and also with a reason of the rule."""
    ctx = device(monkeypatch, store, desired, current=current)
    expected = {"code": "question_needs_reason", "message": guest_rule.REFUSED}
    assert refused(ctx, op_type, params(op_type)) == expected  # no start recorded yet
    start(ctx)
    for extra in ({}, {"reason": "sign_in"}, {"reason": "design"}):
        assert refused(ctx, op_type, params(op_type, **extra)) == expected
    assert "consistent with what exists, and professional" in expected["message"]
    assert "record it with its reason" in expected["message"]
    assert "person.request" in expected["message"]


@pytest.mark.parametrize("reason", REASONS)
def test_every_reason_of_the_rule_passes(monkeypatch: pytest.MonkeyPatch, store: str, reason: str) -> None:
    ctx = device(monkeypatch, store, ON)
    assert start(ctx) == {"question_rule": RULE}
    assert check(ctx, "person.request", params("person.request", reason=reason)) == PrecheckResult()


@pytest.mark.parametrize("reason", [None, "design", "method", "sign_out"])
def test_an_open_step_without_a_reason_of_the_rule_is_refused(
    monkeypatch: pytest.MonkeyPatch, store: str, reason: str | None
) -> None:
    """No reason, or one the rule does not name (an unknown reason): `question_needs_reason` with the sentence that
    names the reasons and tells the session to evaluate, decide, record and go on."""
    ctx = device(monkeypatch, store, ON)
    start(ctx)
    extra = {} if reason is None else {"reason": reason}
    error = refused(ctx, "person.request", params("person.request", **extra))
    assert error == {"code": "question_needs_reason", "message": guest_rule.NEEDS_REASON}
    assert "consistent with what exists, and professional" in error["message"]
    assert "record it with its reason" in error["message"]


@pytest.mark.parametrize("desired", [{}, OFF, None])
def test_without_a_rule_the_reason_of_an_open_step_is_not_checked(
    monkeypatch: pytest.MonkeyPatch, store: str, desired: dict[str, Any] | None
) -> None:
    """The switch off, an older hub without the field, or no device state yet: nothing is handed or checked; a reason
    a session sends is not checked (it still travels with the operation and is shown, `operations.register`)."""
    ctx = device(monkeypatch, store, desired)
    assert start(ctx) == {}
    assert check(ctx, "person.request", params("person.request")) == PrecheckResult()
    assert check(ctx, "person.request", params("person.request", reason="sign_in")) == PrecheckResult()
    assert check(ctx, "person.request", params("person.request", reason="design")) == PrecheckResult()


def test_the_open_step_of_an_older_guest_is_not_checked(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """A guest without `WORK-THROUGH` got no rule and was never told of a reason: the reason of its open step is not
    checked, also after an earlier start of the same session on a guest that had the change."""
    ctx = device(monkeypatch, store, ON)
    start(ctx)
    ctx = device(monkeypatch, store, ON, current=False)
    assert start(ctx) == {}
    assert check(ctx, "person.request", params("person.request")) == PrecheckResult()


@pytest.mark.parametrize("op_type", questions.TYPES)
def test_a_subagent_is_left_to_the_hub(monkeypatch: pytest.MonkeyPatch, store: str, op_type: str) -> None:
    """The hub denies a subagent's question with `rights_denied` (check H4); the device does not answer first."""
    ctx = device(monkeypatch, store, ON)
    assert start(ctx, session(depth=1)) == {}
    assert check(ctx, op_type, params(op_type), session(depth=1)) == PrecheckResult()


def test_a_start_with_a_rule_out_of_form_hands_none_and_checks_nothing_but_says_so(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """Review 1 of #2194 at 9318e82: the guest of such a start holds no rule and its session was told of none, so the
    reason of an open step is unchecked until its next start; the rule out of form is logged with the session, never
    applied and never silent."""
    ctx = device(monkeypatch, store, {"question_rule": {"reasons": []}})
    assert start(ctx) == {}
    assert ctx.log.lines == [f"{questions.UNUSABLE} session={session().id}\n"]
    # the hub's device state is readable again: the session stays as its start handed it until its next start
    monkeypatch.setattr(questions, "_desired", lambda _context: ON)
    assert check(ctx, "person.request", params("person.request")) == PrecheckResult()
    assert start(ctx) == {"question_rule": RULE}
    assert refused(ctx, "person.request", params("person.request"))["code"] == "question_needs_reason"


def test_a_session_started_without_the_rule_is_checked_from_its_next_start(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """The switch went on while the session ran: its session was told of no reasons, so its open step passes; the next
    start carries the rule and is checked."""
    ctx = device(monkeypatch, store, OFF)
    assert start(ctx) == {}
    monkeypatch.setattr(questions, "_desired", lambda _context: ON)
    assert check(ctx, "person.request", params("person.request")) == PrecheckResult()
    assert start(ctx) == {"question_rule": RULE}
    assert refused(ctx, "person.request", params("person.request"))["code"] == "question_needs_reason"


def test_a_restart_of_the_daemon_keeps_what_each_start_handed(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """The record lives in the runner's store: a daemon after a restart (nothing in memory) still checks the session
    whose start handed the rule and still leaves alone the one whose start handed none, whatever the device state says
    now."""
    checked, unchecked = session(), session(session_id="0193000b-0000-7000-8000-0000000000aa")
    start(device(monkeypatch, store, ON), checked)
    start(device(monkeypatch, store, OFF), unchecked)
    for desired in (ON, OFF, None):
        restarted = device(monkeypatch, store, desired)
        assert (
            refused(restarted, "person.request", params("person.request"), checked)["code"] == "question_needs_reason"
        )
        assert check(restarted, "person.request", params("person.request", reason="sign_in"), checked) == (
            PrecheckResult()
        )
        assert check(restarted, "person.request", params("person.request"), unchecked) == PrecheckResult()
    # a session no start of this runner recorded (it started before this record): its guest holds no rule
    stranger = session(session_id="0193000b-0000-7000-8000-0000000000bb")
    assert check(device(monkeypatch, store, ON), "person.request", params("person.request"), stranger) == (
        PrecheckResult()
    )
    with psycopg.connect(store, autocommit=True) as conn:
        rows = conn.execute("SELECT session_id::text, reasons FROM runner.session_question_rule ORDER BY 1").fetchall()
    assert rows == [(checked.id, list(REASONS)), (unchecked.id, None)]


def test_the_record_follows_only_a_start_the_guest_accepted(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """Review 2 at 60f3a92: the request's rule becomes the record only when the guest accepted that start, so the
    pre-check always follows what the guest holds - not a start the runner prepared and the guest refused or never
    took, also across a retried hand-over and a change of the switch between two starts."""
    on = device(monkeypatch, store, ON)
    assert start(on, accepted=False) == {"question_rule": RULE}  # handed, but the guest never took it
    assert check(on, "person.request", params("person.request")) == PrecheckResult()
    accept(on, state="agent_starting")  # another record of the guest is no acceptance
    assert check(on, "person.request", params("person.request")) == PrecheckResult()
    assert start(on) == {"question_rule": RULE}  # the hand-over tried again, and accepted
    assert refused(on, "person.request", params("person.request"))["code"] == "question_needs_reason"
    off = device(monkeypatch, store, OFF)  # the switch went off: the next start hands no rule ...
    assert start(off, accepted=False) == {}
    # ... and until its guest takes that start, it still holds the rule of the start before
    assert refused(off, "person.request", params("person.request"))["code"] == "question_needs_reason"
    accept(off)
    assert check(off, "person.request", params("person.request")) == PrecheckResult()
    accept(off)  # the same record again changes nothing
    assert check(off, "person.request", params("person.request")) == PrecheckResult()


def accept_named(context: Any, named: Any, sess: LocalSession | None = None) -> None:
    """The `sandbox_ready` record of a guest with the change `WORK-THROUGH-ACCEPTED`: it names the rule of the start it
    accepted (`question_rule`, null for none; #2310)."""
    body = {"state": questions.ACCEPTED_STATE, "at": "2026-12-23T00:00:00.000Z", guest_rule.FIELD: named}
    observed(context, body, sess)


def accept_attempt(context: Any, attempt: Any, named: Any = None, sess: LocalSession | None = None) -> None:
    """The `sandbox_ready` record of a guest with the change `WORK-THROUGH-HANDOVER`: it names the runner's attempt of
    the start it accepted (`question_attempt`) beside that start's rule (#2335)."""
    body = {"state": questions.ACCEPTED_STATE, "at": "2026-12-23T00:00:00.000Z", guest_rule.FIELD: named}
    observed(context, {**body, guest_rule.ATTEMPT: attempt}, sess)


def stored(store: str, sess: LocalSession | None = None) -> tuple[Any, Any]:
    """The record of the session: what its guest holds (`reasons`) and the start prepared and not accepted yet."""
    found = (sess or session()).id
    with psycopg.connect(store, autocommit=True) as conn:
        row = conn.execute(
            "SELECT reasons, pending FROM runner.session_question_rule WHERE session_id = %s", (found,)
        ).fetchone()
    assert row is not None
    return row[0], row[1]


def _rule(desired: dict[str, Any]) -> Any:
    return desired["question_rule"]


@pytest.mark.parametrize(("first", "second"), [(ON, OFF), (OFF, ON)], ids=["on_then_off", "off_then_on"])
def test_the_record_is_the_rule_the_guest_names_after_a_lost_answer_and_a_changed_retry(
    monkeypatch: pytest.MonkeyPatch, store: str, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """#2310, Review 2 of #2194 finding 2, in both directions: the answer to the first start was lost; the switch
    changed and the runner prepared the start again with the other rule; the guest refused that conflicting retry
    (`id_conflict`, which the resume takes as accepted), so it holds the first start's rule; its `sandbox_ready` of the
    first start comes only after the retry was prepared. The record is the rule the guest names - the first start's -,
    and the retry's rule stays prepared and is never promoted by that record."""
    held = _rule(first)
    ctx = device(monkeypatch, store, first, named=True)
    assert start(ctx, accepted=False) == ({} if held is None else {"question_rule": held})
    retried = device(monkeypatch, store, second, named=True)
    assert start(retried, accepted=False) == ({} if _rule(second) is None else {"question_rule": _rule(second)})
    accept_named(retried, held)  # the delayed acceptance of the first start
    assert stored(store) == (None if held is None else list(REASONS), {"reasons": _rule(second) and list(REASONS)})
    if held is None:
        assert check(retried, "person.request", params("person.request")) == PrecheckResult()
    else:
        assert refused(retried, "person.request", params("person.request"))["code"] == "question_needs_reason"


@pytest.mark.parametrize("desired", [ON, OFF], ids=["on", "off"])
def test_a_retry_with_the_same_rule_is_settled_by_the_named_acceptance(
    monkeypatch: pytest.MonkeyPatch, store: str, desired: dict[str, Any]
) -> None:
    """The answer was lost and the start prepared again with the same rule: the guest names it, the record takes it
    and nothing stays prepared."""
    held = _rule(desired)
    ctx = device(monkeypatch, store, desired, named=True)
    start(ctx, accepted=False)
    start(ctx, accepted=False)
    accept_named(ctx, held)
    assert stored(store) == (None if held is None else list(REASONS), None)


@pytest.mark.parametrize(("first", "second"), [(ON, OFF), (OFF, ON)], ids=["on_then_off", "off_then_on"])
def test_a_guest_that_accepted_the_retry_names_its_rule(
    monkeypatch: pytest.MonkeyPatch, store: str, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """The first start was never taken and the guest accepted the retry with the changed rule: the record is the
    retry's rule, and nothing stays prepared."""
    ctx = device(monkeypatch, store, first, named=True)
    start(ctx, accepted=False)
    retried = device(monkeypatch, store, second, named=True)
    start(retried, accepted=False)
    accept_named(retried, _rule(second))
    assert stored(store) == (_rule(second) and list(REASONS), None)


def test_an_older_guests_record_promotes_the_start_prepared_last(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """A guest with `WORK-THROUGH` alone names no rule in its `sandbox_ready`: the start prepared last becomes the
    record, as on develop - the documented limit of ADR-2194 (question gate decision 6): after a lost answer and a
    retry with another rule the record can differ from what such a guest holds until its next start."""
    start(device(monkeypatch, store, ON), accepted=False)
    retried = device(monkeypatch, store, OFF)
    start(retried, accepted=False)
    accept(retried)  # no `question_rule` in the record
    assert stored(store) == (None, None)
    assert check(retried, "person.request", params("person.request")) == PrecheckResult()


@pytest.mark.parametrize("named", [{"reasons": []}, {"reasons": "sign_in"}, "sign_in", ["sign_in"]])
def test_a_named_rule_out_of_form_changes_nothing(monkeypatch: pytest.MonkeyPatch, store: str, named: Any) -> None:
    """A rule out of the contract's form in the guest's record is taken for nothing: the record and the prepared start
    stay as they were."""
    ctx = device(monkeypatch, store, ON, named=True)
    start(ctx)
    start(ctx, accepted=False)
    before = stored(store)
    accept_named(ctx, named)
    assert stored(store) == before


def attempts(store: str, sess: LocalSession | None = None) -> list[Any]:
    """The reasons of the session's outstanding attempts, oldest first."""
    with psycopg.connect(store, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT reasons FROM runner.session_question_attempt WHERE session_id = %s ORDER BY created_at, attempt_id",
            ((sess or session()).id,),
        ).fetchall()
    return [row[0] for row in rows]


def unmatched(attempt: str = "") -> list[str]:
    """The log line of an acknowledgement no outstanding attempt matches (`questions.UNMATCHED`)."""
    return [f"{questions.UNMATCHED} session={session().id} attempt={attempt}\n"]


@pytest.mark.parametrize(("first", "second"), [(ON, OFF), (OFF, ON)], ids=["on_then_off", "off_then_on"])
def test_the_acknowledged_attempt_s_own_rule_becomes_the_record_after_a_changed_retry(
    monkeypatch: pytest.MonkeyPatch, store: str, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """#2335 (Review 2 of #2310, finding 2), in both directions, for a guest of `WORK-THROUGH-HANDOVER`: each start
    carries an attempt of its own; the guest acknowledges the first one late, after the retry with the changed rule was
    prepared. The record is the rule the runner stored with that attempt - whatever rule the record names beside it -
    and the retry stays outstanding with its `pending`, until its own acknowledgement makes it the record."""
    ctx = device(monkeypatch, store, first, attempts=True)
    one = start(ctx, accepted=False)[guest_rule.ATTEMPT]
    retried = device(monkeypatch, store, second, attempts=True)
    two = start(retried, accepted=False)[guest_rule.ATTEMPT]
    assert attempts(store) == [_rule(first) and list(REASONS), _rule(second) and list(REASONS)]
    accept_attempt(retried, one, named=_rule(second))  # the rule beside it is never taken
    assert stored(store) == (_rule(first) and list(REASONS), {"reasons": _rule(second) and list(REASONS)})
    assert attempts(store) == [_rule(second) and list(REASONS)]
    accept_attempt(retried, two)
    assert (stored(store), attempts(store), ctx.log.lines, retried.log.lines) == (
        (_rule(second) and list(REASONS), None),
        [],
        [],
        [],
    )


@pytest.mark.parametrize("named", [None, {"reasons": ["sign_in"]}], ids=["fabricated_null", "never_issued_list"])
def test_a_named_rule_no_outstanding_attempt_handed_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, store: str, named: Any
) -> None:
    """#2335: a guest of `WORK-THROUGH-ACCEPTED` names a rule no outstanding attempt handed - null while the only
    outstanding start handed the rule, or a list no start handed. Nothing changes, the session stays checked (no
    acknowledgement loosens the record), and the device logs it."""
    ctx = device(monkeypatch, store, ON, named=True)
    start(ctx)
    start(ctx, accepted=False)
    before = (stored(store), attempts(store))
    accept_named(ctx, named)
    assert (stored(store), attempts(store)) == before
    assert refused(ctx, "person.request", params("person.request"))["code"] == "question_needs_reason"
    assert ctx.log.lines == unmatched()


@pytest.mark.parametrize("attempt", ["0193000b-0000-7000-8000-0000000000ee", "x", None])
def test_an_attempt_never_issued_changes_nothing(monkeypatch: pytest.MonkeyPatch, store: str, attempt: Any) -> None:
    """#2335: an attempt the runner never issued for the session - an unknown identity, or one out of form - changes
    nothing, whatever rule the record names beside it, and is logged (an identity out of form is not repeated)."""
    ctx = device(monkeypatch, store, ON, attempts=True)
    start(ctx, accepted=False)
    before = (stored(store), attempts(store))
    accept_attempt(ctx, attempt, named=RULE)
    assert (stored(store), attempts(store)) == before
    shown = attempt if attempt == "0193000b-0000-7000-8000-0000000000ee" else ""
    assert ctx.log.lines == unmatched(shown)


def test_a_repeated_acknowledgement_changes_nothing(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    """#2335: once an attempt is acknowledged it and every older one are gone; the same acknowledgement again - after a
    later start was acknowledged - matches nothing, also by the rule it named, and the record stays the later
    start's."""
    on = device(monkeypatch, store, ON, attempts=True)
    one = start(on, accepted=False)[guest_rule.ATTEMPT]
    accept_attempt(on, one, named=RULE)
    off = device(monkeypatch, store, OFF, attempts=True)
    two = start(off, accepted=False)[guest_rule.ATTEMPT]
    accept_attempt(off, two)
    assert stored(store) == (None, None)
    accept_attempt(off, one, named=RULE)
    accept_named(off, RULE)
    assert (stored(store), attempts(store)) == ((None, None), [])
    assert check(off, "person.request", params("person.request")) == PrecheckResult()
    assert off.log.lines == unmatched(one) + unmatched()


def test_an_acknowledgement_that_names_less_than_its_start_expects_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """Review 2 of #2335, finding 5: a guest of `WORK-THROUGH-HANDOVER` holds the rule of an acknowledged start; a
    start with the rule and a retry without it are prepared, each naming its attempt, and a `sandbox_ready` that names
    neither field arrives - the form of a guest with `WORK-THROUGH` alone. It promotes nothing (the retry's null would
    loosen the record), removes no attempt, is logged, and the session stays checked."""
    on = device(monkeypatch, store, ON, attempts=True)
    one = start(on, accepted=False)[guest_rule.ATTEMPT]
    accept_attempt(on, one, named=RULE)
    start(on, accepted=False)
    off = device(monkeypatch, store, OFF, attempts=True)
    start(off, accepted=False)
    before = (stored(store), attempts(store))
    assert before == ((list(REASONS), {"reasons": None}), [list(REASONS), None])
    accept(off)
    assert (stored(store), attempts(store)) == before
    assert refused(off, "person.request", params("person.request"))["code"] == "question_needs_reason"
    assert off.log.lines == unmatched()


def test_an_older_guests_record_promotes_the_retry_also_from_off_to_on(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """#2335 (Review 2 of #2310, finding 11): the documented limit of a guest with `WORK-THROUGH` alone, in the other
    direction as well - the first start handed no rule, the retry handed it, and the record that names neither makes
    the retry's rule the record, though such a guest may hold the first start's (none): its open step without a reason
    is then refused until its next start."""
    start(device(monkeypatch, store, OFF), accepted=False)
    retried = device(monkeypatch, store, ON)
    start(retried, accepted=False)
    accept(retried)
    assert (stored(store), attempts(store)) == ((list(REASONS), None), [])
    unreasoned = params("person.request")
    assert refused(retried, "person.request", unreasoned)["code"] == "question_needs_reason"


@pytest.mark.parametrize("form", [questions.BY_NEITHER, questions.BY_RULE])
@pytest.mark.parametrize(("held", "prepared"), [(ON, OFF), (OFF, ON)], ids=["loosen", "tighten"])
def test_a_start_an_older_runner_prepared_leaves_the_previous_record_until_the_next_start(
    monkeypatch: pytest.MonkeyPatch, store: str, form: str, held: dict[str, Any], prepared: dict[str, Any]
) -> None:
    """Review 1 of #2335 at 5706a02, finding 4, and Review 2 of #2335 at 80407f6, finding 3, in both directions: a
    runner of #2310 prepared the start without an attempt (only `pending`, with the other rule than the record) and the
    guest's `sandbox_ready` is seen after the runner's upgrade - naming the rule of that start, or naming neither. The
    acknowledgement matches no outstanding attempt, so the previous start's record stays, neither loosened nor
    tightened, and the device logs it; the session keeps that record until its next start."""
    ctx = device(monkeypatch, store, held, named=form == questions.BY_RULE)
    start(ctx)
    before = stored(store)
    with psycopg.connect(store, autocommit=True) as conn:
        conn.execute(
            "UPDATE runner.session_question_rule SET pending = %s WHERE session_id = %s",
            (Jsonb({"reasons": _rule(prepared) and list(REASONS)}), session().id),
        )
    if form == questions.BY_RULE:
        accept_named(ctx, _rule(prepared))
    else:
        accept(ctx)
    assert stored(store) == (before[0], {"reasons": _rule(prepared) and list(REASONS)})
    assert attempts(store) == []
    unreasoned = params("person.request")
    if _rule(held) is None:
        assert check(ctx, "person.request", unreasoned) == PrecheckResult()
    else:
        assert refused(ctx, "person.request", unreasoned)["code"] == "question_needs_reason"
    assert ctx.log.lines == unmatched()


def test_a_guest_that_names_the_rule_but_sends_neither_field_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """Review 2 of #2335 at 80407f6, finding 4: a guest of `WORK-THROUGH-ACCEPTED` must name the rule of the start it
    accepted; a `sandbox_ready` of it without `question_rule` - the form of a guest with `WORK-THROUGH` alone -
    acknowledges no attempt of the form `rule`: the retry's null is not promoted, nothing is removed, the device logs
    it, and the session stays checked."""
    on = device(monkeypatch, store, ON, named=True)
    start(on)
    off = device(monkeypatch, store, OFF, named=True)
    start(off, accepted=False)
    before = (stored(store), attempts(store))
    assert before == ((list(REASONS), {"reasons": None}), [None])
    accept(off)
    assert (stored(store), attempts(store)) == before
    assert refused(off, "person.request", params("person.request"))["code"] == "question_needs_reason"
    assert (on.log.lines, off.log.lines) == ([], unmatched())


@pytest.mark.parametrize(
    ("guest", "form"),
    [
        ((False, False, False), questions.BY_NEITHER),
        ((False, True, True), questions.BY_NEITHER),
        ((True, False, False), questions.BY_NEITHER),
        ((True, True, False), questions.BY_RULE),
        ((True, False, True), questions.BY_ATTEMPT),
        ((True, True, True), questions.BY_ATTEMPT),
    ],
)
def test_each_start_records_the_form_of_acknowledgement_its_guest_gives(
    monkeypatch: pytest.MonkeyPatch, store: str, guest: tuple[bool, bool, bool], form: str
) -> None:
    """Review 2 of #2335 at 80407f6, finding 4: the form follows the guest's changes - `WORK-THROUGH-HANDOVER` the
    attempt, `WORK-THROUGH-ACCEPTED` without it the rule, `WORK-THROUGH` alone or no change of the rule neither - and
    only a start of the form `attempt` names its attempt in the request."""
    current, named, attempted = guest
    ctx = device(monkeypatch, store, ON, current=current, named=named, attempts=attempted)
    request = start(ctx, accepted=False)
    assert (guest_rule.ATTEMPT in request) == (form == questions.BY_ATTEMPT)
    with psycopg.connect(store, autocommit=True) as conn:
        rows = conn.execute(
            "SELECT ack_form FROM runner.session_question_attempt WHERE session_id = %s", (session().id,)
        ).fetchall()
    assert rows == [(form,)]


def test_a_subagents_record_is_never_written(monkeypatch: pytest.MonkeyPatch, store: str) -> None:
    ctx = device(monkeypatch, store, ON)
    child = session(depth=1, session_id="0193000b-0000-7000-8000-0000000000cc")
    assert start(ctx, child) == {}
    with psycopg.connect(store, autocommit=True) as conn:
        rows = conn.execute("SELECT 1 FROM runner.session_question_rule WHERE session_id = %s", (child.id,)).fetchall()
    assert rows == []


def test_the_rule_is_read_from_the_device_state_of_the_running_session_service(
    monkeypatch: pytest.MonkeyPatch, store: str
) -> None:
    """The real lookup of the last reconcile's device state (`questions._desired`): a daemon whose session area has not
    built its service yet hands no rule; with it, the rule its device state names."""

    async def current_guest(_pool: Any, _vm: str | None, feature: Any) -> bool:
        return feature is guest_features.QUESTION_RULE

    monkeypatch.setattr(questions, "current_guest", current_guest)
    ctx = SimpleNamespace(pool=Pool(store), log=Log())
    assert questions._desired(ctx) is None
    assert start(ctx) == {}
    service = session_service.SessionService.__new__(session_service.SessionService)
    service.env = SimpleNamespace(desired=ON)  # type: ignore[assignment]
    setattr(ctx, session_service.ATTRIBUTE, service)
    assert questions._desired(ctx) == ON
    assert start(ctx) == {"question_rule": RULE}
    assert refused(ctx, "person.request", params("person.request"))["code"] == "question_needs_reason"


def test_the_prechecks_are_registered() -> None:
    assert set(op_prechecks.PRECHECKS) == {"human.question", "human.approval", "person.request"}
    found = prechecks()
    for op_type in questions.TYPES:
        assert found[op_type] is questions.check


# ------------------------------------------------------------------------------------------------- the start


@pytest.mark.parametrize(
    ("guest", "desired", "expected"),
    [
        ((0, True), ON, True),
        ((1, True), ON, False),  # a subagent never asks a person
        ((0, False), ON, False),  # an older guest refuses the field
        ((0, True), OFF, False),  # the switch off
        ((0, True), {}, False),  # an older hub
        ((0, True), {"question_rule": {"reasons": []}}, False),  # out of form: handed to no guest, logged
    ],
)
def test_the_rule_goes_with_a_main_session_of_a_guest_that_applies_it(
    monkeypatch: pytest.MonkeyPatch, store: str, guest: tuple[int, bool], desired: dict[str, Any], expected: bool
) -> None:
    depth, current = guest
    assert start(device(monkeypatch, store, desired, current=current), session(depth)) == (
        {"question_rule": RULE} if expected else {}
    )


def test_the_amender_is_registered_also_for_a_resumed_session() -> None:
    found = {item.name: item for item in request_amenders()}
    assert found["rules.questions"].amend is questions.amend
    assert found["rules.questions"].on_resume
    assert [item.name for item in session_request.AMENDERS] == [
        "rules.personal",
        "rules.switches",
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
    for text in (guest_rule.REFUSED, guest_rule.ASK_REFUSED, guest_rule.NEEDS_REASON):
        assert 1 <= len(text) <= 1024
        assert text.isascii()
        assert text.isprintable()
        assert text.endswith(".")
        assert "person.request" in text
        assert "human." not in text  # no refusal names a way to ask
    for reason in REASONS:
        assert reason in guest_rule.NEEDS_REASON
