"""U-HUB-sessions (ADR-4759, KONZEPT E-106): every state of a session, every state of an operation and every operation
type has a meaning, and each row of the tables of ADR-4759 gives what the table says. A state or a type that is added
without a meaning fails here."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db import migrate
from agent_hub.operations.types import OPERATION_TYPES
from agent_hub.sessions import derive, work
from agent_hub.sessions.work import Parts, Wait
from tests.platform.contracts.harness import CONTRACTS

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
CREATED = NOW - timedelta(minutes=30)
ENTERED = NOW - timedelta(minutes=20)
SINCE = NOW - timedelta(minutes=10)
LATER = NOW + timedelta(minutes=5)
PASSED = NOW - timedelta(seconds=1)
SESSION, OPERATION = UUID(int=1), UUID(int=2)


def _defs() -> dict[str, Any]:
    found: dict[str, Any] = json.loads((CONTRACTS / "common.json").read_text(encoding="utf-8"))["$defs"]
    return found


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _session(
    state: str,
    *,
    placed: bool = True,
    interrupted: datetime | None = None,
    offline: datetime | None = None,
    held: bool = False,
    wait_until: datetime | None = None,
    wait_at: datetime | None = None,
    urgency: bool = False,
    github: tuple[datetime, datetime] | None = None,
    retry: tuple[datetime, datetime] | None = None,
) -> list[Any]:
    """A session as the first column of `work.parts_sql` names it."""
    return [
        str(SESSION),
        state,
        placed,
        _iso(CREATED),
        _iso(interrupted),
        _iso(offline),
        held,
        _iso(wait_until),
        _iso(wait_at),
        urgency,
        *(_iso(value) for value in github or (None, None)),
        *(_iso(value) for value in retry or (None, None)),
        _iso(ENTERED),
    ]


def _operation(
    op_type: str,
    state: str = "executing",
    *,
    session: str = "idle",
    github_until: datetime | None = None,
    offline: datetime | None = None,
    attempt: str | None = None,
    target_offline: datetime | None = None,
    test_vm: str | None = None,
    placed: bool = False,
    held: tuple[datetime, datetime] | None = None,
) -> list[Any]:
    """An operation as the second column of `work.parts_sql` names it."""
    return [
        str(OPERATION),
        str(SESSION),
        op_type,
        state,
        _iso(CREATED),
        session,
        _iso(github_until),
        _iso(offline),
        attempt,
        _iso(target_offline),
        test_vm,
        placed,
        None if held is None else [_iso(value) for value in held],
    ]


def test_every_state_and_every_operation_type_has_a_meaning() -> None:
    defs = _defs()
    assert set(work.SESSIONS) == set(defs["session_state"]["enum"]) == set(derive.STATES)
    assert set(work.OPERATIONS) == set(defs["operation_state"]["enum"])
    assert set(work.EXECUTING) == OPERATION_TYPES
    assert {*work.SESSIONS.values(), *work.OPERATIONS.values()} <= set(work.MEANINGS)
    assert set(work.EXECUTING.values()) <= {work.MACHINE, work.PLACED, work.CHILD, *work.CAUSES}
    assert {state for state, meaning in work.OPERATIONS.items() if meaning != work.END} == {
        "received",
        *work.RUNNING_OPERATIONS,
    }


def test_the_causes_and_the_task_states_equal_the_contract() -> None:
    defs = _defs()
    assert (*work.CAUSES, *work.UNKNOWNS) == tuple(defs["wait_cause"]["enum"])
    assert tuple(defs["task_state"]["enum"]) == derive.TASK_STATES
    assert set(derive.ACTIVE_TASK_STATES) == set(derive.TASK_STATES) - {"idle", "failed", "closed"}
    assert "(" + ", ".join(f"'{state}'" for state in derive.ACTIVE_TASK_STATES) + ")" == derive.ACTIVE_TASK_SQL


@pytest.mark.parametrize(
    ("row", "works", "cause", "since", "until"),
    [
        (_session("requested", placed=False), False, "queued", CREATED, None),
        *(
            (_session(state), False, "starting", CREATED, None)
            for state in (
                "requested",
                "vm_assigning",
                "vm_ready",
                "sandbox_ready",
                "agent_starting",
                "prompt_delivering",
            )
        ),
        (_session("resuming"), False, "starting", ENTERED, None),
        (_session("working"), True, None, None, None),
        (
            _session("working", held=True, wait_until=LATER, wait_at=SINCE),
            False,
            "quota_wait",
            SINCE,
            LATER,
        ),
        (
            _session("working", held=True, wait_until=LATER, wait_at=SINCE, urgency=True),
            False,
            "urgency_hold",
            SINCE,
            LATER,
        ),
        (_session("suspended", held=True, wait_until=LATER, wait_at=SINCE), False, "quota_wait", SINCE, LATER),
        # an order without an access keeps its wait in no time: the wait began with the pause
        (_session("suspended", held=True), False, "quota_wait", ENTERED, None),
        # the hold goes on past its time, when the runner looks again: only a report or the hub's order ends it
        (_session("working", held=True, wait_until=PASSED, wait_at=SINCE), False, "quota_wait", SINCE, PASSED),
        (_session("working", offline=SINCE), False, "device_silent", SINCE, None),
        (_session("working", interrupted=SINCE, offline=SINCE), False, "device", SINCE, None),
        (_session("idle", interrupted=SINCE), False, "device", SINCE, None),
        (_session("idle"), False, None, None, None),
        (_session("suspended"), False, None, None, None),
        # the wait of a continued turn began with its stop, also when a later time was named since (ADR-4686)
        (_session("idle", retry=(LATER, SINCE)), False, "model_retry", ENTERED, LATER),
        # a continuation is still due for `RETRY_STARTS` past its time, and no longer after it
        (_session("idle", retry=(PASSED, SINCE)), False, "model_retry", ENTERED, PASSED + work.RETRY_STARTS),
        (_session("idle", retry=(PASSED - work.RETRY_STARTS, SINCE)), False, None, None, None),
        (_session("idle", github=(LATER, SINCE)), False, "github_wait", SINCE, LATER),
        (_session("idle", github=(PASSED, SINCE)), False, None, None, None),
        # the turn of a session goes on beside an operation that waits for the quota: both are named
        (_session("working", github=(LATER, SINCE)), True, "github_wait", SINCE, LATER),
        *((_session(state), False, None, None, None) for state in ("stopping", "stopped", "failed")),
    ],
)
def test_the_meaning_of_a_session(
    row: list[Any], works: bool, cause: str | None, since: datetime | None, until: datetime | None
) -> None:
    found = work.parts([row], None, NOW)
    assert found.works is works
    wait = None if cause is None or since is None else Wait(cause, since, until, SESSION)
    assert found.waits == (() if wait is None else (wait,))
    # the meaning stored with the session and served with its row says the same
    if works or wait is None:
        named = work.meaning(work.WORK if works else work.REST)
    else:
        named = work.meaning(work.UNKNOWN if cause == work.DEVICE_SILENT else work.WAIT, wait)
    assert found.sessions == {str(SESSION): named}
    ends = work.SESSIONS[row[1]] == work.END
    assert work.served(row[1], named) == (work.meaning(work.END) if ends else named)


@pytest.mark.parametrize("state", sorted(work.SESSIONS))
def test_a_session_without_a_stored_meaning_is_never_served_as_working(state: str) -> None:
    kept = work.SESSIONS[state] in {work.REST, work.END}
    assert work.served(state, None) == work.meaning(work.SESSIONS[state] if kept else work.UNKNOWN)


def test_only_a_changed_meaning_is_written() -> None:
    session = str(SESSION)
    found = work.parts([_session("working")], None, NOW)
    works, rests, ends = (work.meaning(kind) for kind in (work.WORK, work.REST, work.END))
    assert work.changed_meanings(None, found) == {}
    assert work.changed_meanings([[session, "working", False, None]], found) == {session: works}
    assert work.changed_meanings([[session, "working", False, works]], found) == {}
    assert work.changed_meanings([[session, "working", True, works]], found) == {session: ends}
    # a session `parts_sql` leaves out rests; without a stored meaning it is served so already
    assert work.changed_meanings([[session, "idle", False, None]], Parts()) == {}
    assert work.changed_meanings([[session, "idle", False, works]], Parts()) == {session: rests}


def test_the_meaning_of_a_session_matches_the_contract() -> None:
    contract = _defs()["session_meaning"]
    assert tuple(contract["properties"]["kind"]["enum"]) == work.MEANINGS
    assert set(work.meaning(work.REST)) == set(contract["required"]) == set(contract["properties"])


@pytest.mark.parametrize("op_type", sorted(OPERATION_TYPES))
@pytest.mark.parametrize("state", work.RUNNING_OPERATIONS)
def test_the_meaning_of_an_operation_of_each_type(op_type: str, state: str) -> None:
    """Beside a resting session: only what the runner carries out itself works, and only once it is carried out."""
    kind = work.EXECUTING[op_type]
    found = work.parts(None, [_operation(op_type, state)], NOW)
    if kind == work.CHILD:
        assert found == Parts()  # the session of the subagent is a part of its own
        return
    if kind == work.MACHINE and state == "executing":
        assert found == Parts(works=True)
        return
    # an executing test of which its runner says nothing is unknown
    placed = "test_unreported" if state == "executing" else "test_vm"
    cause = {work.MACHINE: "operation", work.PLACED: placed}.get(kind, kind)
    assert found == Parts(False, (Wait(cause, CREATED, None, SESSION, OPERATION),))


@pytest.mark.parametrize(
    ("row", "works", "cause", "since"),
    [
        # a test without an attempt the hub placed: what its runner says, and unknown when it says nothing
        (_operation("test.run", "accepted"), False, "test_vm", CREATED),
        (_operation("test.run"), False, "test_unreported", CREATED),
        (_operation("test.run", test_vm="waiting"), False, "test_vm", CREATED),
        (_operation("test.run", test_vm="running"), True, None, None),
        (_operation("test.run", test_vm="running", session="working"), True, None, None),
        (_operation("test.run", test_vm="running", offline=SINCE), False, "device_silent", SINCE),
        # an attempt the hub placed that has not started waits for its VM, also under a runner that says nothing
        (_operation("test.run", placed=True), False, "test_vm", CREATED),
        (_operation("test.run", placed=True, test_vm="waiting"), False, "test_vm", CREATED),
        (_operation("test.run", placed=True, offline=SINCE), False, "device_silent", SINCE),
        # an earlier attempt the hub placed ended, and the runner carries the next one out itself
        (_operation("test.run", attempt="ended", test_vm="running"), True, None, None),
        (_operation("test.run", attempt="running", test_vm="waiting"), True, None, None),
        # a placed test works only while an attempt of it runs on a device that answers
        (_operation("test.run", attempt="running"), True, None, None),
        (_operation("test.run", attempt="running", offline=SINCE), True, None, None),
        (_operation("test.run", attempt="running", target_offline=SINCE), False, "device_silent", SINCE),
        (_operation("test.run", attempt="ended"), False, "operation", CREATED),
        (_operation("test.run", attempt="lost"), False, "operation", CREATED),
        # what the runner carries out itself in a turn is part of that turn
        (_operation("github.commit", session="working"), False, None, None),
        (_operation("github.commit", "accepted", session="working"), False, None, None),
        (_operation("github.get_checks", session="working"), False, "checks", CREATED),
        # an operation held for the quota is named by its session, once
        (_operation("github.commit", github_until=LATER), False, None, None),
        (_operation("github.commit", github_until=PASSED), True, None, None),
        (_operation("mail.send", github_until=LATER), True, None, None),
        (_operation("github.commit", offline=SINCE), False, "device_silent", SINCE),
        (_operation("test.run", offline=SINCE), False, "device_silent", SINCE),
        # a type this release does not know is a wait, never work
        (_operation("later.thing"), False, "operation", CREATED),
    ],
)
def test_what_changes_the_meaning_of_an_operation(
    row: list[Any], works: bool, cause: str | None, since: datetime | None
) -> None:
    found = work.parts(None, [row], NOW)
    assert found.works is works
    expected = () if cause is None or since is None else (Wait(cause, since, None, SESSION, OPERATION),)
    assert found.waits == expected


@pytest.mark.parametrize("op_type", work.HELD_SENDS)
@pytest.mark.parametrize("state", work.RUNNING_OPERATIONS)
@pytest.mark.parametrize("session", ["idle", "working"])
def test_a_send_held_for_a_confirmation_waits_for_that_person(op_type: str, state: str, session: str) -> None:
    """From the beginning of the hold, also beside the turn that asked for it; without an open hold it is as before."""
    row = _operation(op_type, state, session=session, held=(SINCE, LATER))
    assert work.parts(None, [row], NOW) == Parts(False, (Wait("confirmation", SINCE, LATER, SESSION, OPERATION),))
    # the hold ran out: the device that carries it out ends the send the next time it asks
    passed = _operation(op_type, state, session=session, held=(SINCE, PASSED))
    assert work.parts(None, [passed], NOW) == work.parts(None, [_operation(op_type, state, session=session)], NOW)
    silent = _operation(op_type, state, session=session, held=(SINCE, LATER), offline=SINCE)
    # nobody knows what a silent device does; during a turn the session itself says so
    named = ["device_silent"] if session == "idle" else []
    assert [wait.cause for wait in work.parts(None, [silent], NOW).waits] == named


def test_a_working_part_does_not_hide_the_waiting_ones() -> None:
    found = work.parts(
        [_session("working"), _session("requested", placed=False)],
        [_operation("test.run", session="working", test_vm="waiting")],
        NOW,
    )
    assert found.works
    assert [wait.cause for wait in found.waits] == ["queued", "test_vm"]
    state = derive.task_state(
        closed=False, parts=found, main=derive.MainSession("working", None, True), scheduling_reason=None
    )
    assert state.state == "working"


def test_no_operation_counts_while_the_main_session_is_interrupted() -> None:
    assert work.parts(None, [_operation("github.commit")], NOW, main_interrupted=True) == Parts()


def test_a_stop_waits_for_the_report_of_its_continuation_once() -> None:
    stopped = NOW - timedelta(seconds=10)
    until = stopped + work.STOP_REPORT_WAIT
    for reason in sorted(derive.MODEL_STOP_REASONS):
        found = work.parts([_session("idle")], None, NOW, stop=(reason, stopped))
        expected = (Wait("model_retry", stopped, until),) if reason in work.CONTINUED_STOPS else ()
        assert found.waits == expected
    late = work.parts([_session("idle")], None, until, stop=("model_rate_limit", stopped))
    assert late == Parts()
    # the stopped session, which `parts_sql` leaves out while it only rests, waits as well
    named = work.parts(None, None, NOW, stop=("model_rate_limit", stopped), stopped=SESSION)
    assert named.sessions == {str(SESSION): work.meaning(work.WAIT, Wait("model_retry", stopped))}
    # the reported continuation replaces the expected one
    reported = work.parts([_session("idle", retry=(LATER, SINCE))], None, NOW, stop=("model_rate_limit", stopped))
    assert reported.waits == (Wait("model_retry", ENTERED, LATER, SESSION),)


def test_a_refused_login_waits_for_its_continuation_in_a_subagent_only() -> None:
    stopped = NOW - timedelta(seconds=10)
    until = stopped + work.STOP_REPORT_WAIT
    stop = (work.LOGIN_STOP, stopped)
    assert work.parts(None, None, NOW, stop=stop, stopped=SESSION) == Parts()
    found = work.parts(None, None, NOW, stop=stop, stopped=SESSION, subagent_login=True)
    assert found.waits == (Wait("model_retry", stopped, until, SESSION),)
    assert work.parts(None, None, until, stop=stop, stopped=SESSION, subagent_login=True) == Parts()
    # another stop the runner never continues stays one beside a subagent's refused login
    billing = ("model_billing_error", stopped)
    assert work.parts(None, None, NOW, stop=billing, stopped=SESSION, subagent_login=True) == Parts()


def test_the_stored_waits_are_the_oldest_ones_and_match_the_contract() -> None:
    rows = []
    for number in range(work.WAITS_MAX + 3):
        row = _operation("mail.find")
        row[0] = str(UUID(int=100 + number))
        row[4] = _iso(CREATED + timedelta(seconds=number))
        rows.append(row)
    found = work.stored(work.parts(None, rows[::-1], NOW))
    assert [wait["operation_id"] for wait in found] == [row[0] for row in rows[: work.WAITS_MAX]]
    contract = json.loads((CONTRACTS / "api" / "objects.json").read_text(encoding="utf-8"))["$defs"]
    assert set(found[0]) == set(contract["task_wait"]["required"])
    assert contract["task_row"]["properties"]["waits"]["maxItems"] == work.WAITS_MAX


def test_the_stored_waits_keep_the_oldest_of_every_cause() -> None:
    """A confirmation and an unknown part behind more waits than the list holds stay named (ADR-4759)."""
    rows = []
    for number in range(work.WAITS_MAX + 5):
        row = _operation("mail.find")
        row[0], row[4] = str(UUID(int=100 + number)), _iso(CREATED + timedelta(seconds=number))
        rows.append(row)
    unreported = _operation("test.run")
    unreported[4] = _iso(CREATED + timedelta(minutes=5))
    held = _operation("mail.send", held=(CREATED + timedelta(minutes=6), LATER))
    found = work.stored(work.parts(None, [*rows, unreported, held], NOW))
    assert len(found) == work.WAITS_MAX
    assert [wait["cause"] for wait in found[-2:]] == ["test_unreported", "confirmation"]
    assert [wait["since"] for wait in found] == sorted(wait["since"] for wait in found)
    assert len(work.CAUSES) + len(work.UNKNOWNS) <= work.WAITS_MAX


def test_the_index_of_the_unsettled_sessions_names_what_the_parts_are_read_by() -> None:
    """The planner takes a partial index only for the very condition it was built with."""
    assert work.MORE_THAN_RESTS_SQL in work.parts_sql("%(task)s").replace("s.", "")
    (path,) = (Path(migrate.__file__).parent / "migrations").glob("*_session_unsettled.sql")
    assert f"ON hub.session (task_id)\n  WHERE {work.UNSETTLED_SQL};" in path.read_text(encoding="utf-8")


def test_the_index_of_the_resting_sessions_names_what_the_retired_devices_are_read_by() -> None:
    """As above, for the resting sessions of a retired device whose end is not stored."""
    read = work.RESTING_UNENDED_SQL.replace("state", "s.state").replace("meaning", "s.meaning")
    assert read in work.retired_resting_sql()
    assert read in work.retired_resting_sql("%(device)s")
    (path,) = (Path(migrate.__file__).parent / "migrations").glob("*_session_device_resting.sql")
    built = f"ON hub.session (device_id, task_id)\n  WHERE {work.RESTING_UNENDED_SQL};"
    assert built in path.read_text(encoding="utf-8")


def test_the_machine_types_are_read_as_work_by_the_statement_of_the_record() -> None:
    sql = work.machine_runs_sql("o")
    assert {name for name in OPERATION_TYPES if f"'{name}'" in sql} == set(work.MACHINE_TYPES)


def test_a_task_with_an_unreported_test_is_unknown_with_that_reason() -> None:
    found = work.parts([_session("idle")], [_operation("test.run"), _operation("mail.find")], NOW)
    main = derive.MainSession("idle", None, True)
    state = derive.task_state(closed=False, parts=found, main=main, scheduling_reason=None)
    assert state == derive.TaskState("unknown", "test_unreported", CREATED)
