"""U-HUB-coordinator-failing (ADR-1417, addendum "One failing pull request stops no other"): one pull request of a task
whose decision raises - an unreadable kept state, a statement that ran into its time limit, a hand-back, a closing
record or the start of a session that fails - keeps its old state while the others of the task go on; three failures in
a row are kept, audited once and shown, and the first success clears them; a failure of what all pull requests share is
counted as well. A state that stays unreadable is given up after `failing.UNREAD_WAIT`, and no review is ordered twice
for it. Every other reader of the kept states goes on past one it cannot read."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import carry, failing, machine, scope, store
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.db.pool import transaction
from agent_hub.openpulls import store as openpulls
from agent_hub.records import hub_records
from agent_hub.sessions.effects import Effects
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import OTHER, TAG
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_carry import OLD, SCOPE_ON, _observed
from tests.platform.hub.coordinator.test_carry import ON as CARRY_ON
from tests.platform.hub.coordinator.test_carry import _context as _reading
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _ended,
    _helper,
    _jobs,
    _main_sessions,
    _now,
    _off,
    _on,
    _post,
    _pull,
    _review,
    _second_repo,
    _session,
    _state,
    _sweep,
    _turn,
    comments_decide,
)
from tests.platform.hub.coordinator.test_hand_back import ELSEWHERE, PULL, _not_core, _repo, _take_part
from tests.platform.hub.coordinator.test_step_job import _task
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["comments_decide", "core_org"]

NEWER = NUMBER + 5
OLDER_KEY = store.key_of(REPO, NUMBER)
NEWER_KEY = store.key_of("invented-org/invented-other", NEWER)
MINUTE = timedelta(minutes=1)
BACK = store.hand_key(1, "t" * 42 + "A")


def _two(ops: Ops) -> tuple[str, str, str]:
    """A task with two open pull requests, `NUMBER` and the newest one `NEWER` in another repository, whose session's
    turn has ended; the task, its session and the repository of the newest one."""
    task, session = _on(ops)
    _pull(ops, task)
    second = _second_repo(ops)
    _another(ops, task, second, NEWER, "e" * 40)
    _session(ops, session, "idle")
    return task, session, second


def _keep(ops: Ops, task: str, value: dict[str, Any]) -> None:
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(value), task)


def _unreadable(value: dict[str, Any]) -> dict[str, Any]:
    """The kept state without a field the machine needs, so `machine.State.of` raises a `KeyError`."""
    return {key: item for key, item in value.items() if key != "since"}


def _failed_audits(ops: Ops) -> list[dict[str, Any]]:
    rows = audit_rows(ops.desk, "task.mode_driver")
    return [row[3] for row in rows if row[3].get("reason") == failing.STEP_FAILED]


def _counts(ops: Ops, task: str) -> dict[str, tuple[int, str]]:
    kept = _driver(ops, task).get(failing.FAILED) or {}
    return {key: (entry["count"], entry["error"]) for key, entry in kept.items()}


def _head(ops: Ops, repo: str, head: str) -> None:
    ops.desk.execute(
        "UPDATE hub.core_pull SET head_sha = %s, mergeable_head_sha = %s, changed_files_head = %s WHERE repo_id = %s",
        head,
        head,
        head,
        repo,
    )


def test_an_unreadable_state_of_one_pull_request_stops_no_other(ops: Ops) -> None:
    """Red on the old code: `store.step` raised for the whole task in every pass, so the other pull request got no job
    for its new head, and the list of the jobs answered 500."""
    task, session, second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    good, broken = before[store.OTHERS][OLDER_KEY], _unreadable(before[store.OTHERS][OLDER_KEY])
    _keep(ops, task, {**before, store.OTHERS: {OLDER_KEY: broken}})
    _head(ops, second, "d" * 40)
    _sweep(ops, now + MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", "d" * 40)
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: broken}  # kept as it is stored
    assert _counts(ops, task) == {OLDER_KEY: (1, "KeyError")}
    # the device still gets the job of the other one, and its report counts
    [job] = _jobs(ops)
    assert job["covers"] == [str(order.id)]
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: broken}
    # the third failure in a row is audited, once, with the class of the error and never its text
    _sweep(ops, now + 2 * MINUTE)
    assert _failed_audits(ops) == []
    _sweep(ops, now + 3 * MINUTE)
    row = {"mode": "coordinator", "step": "review_1", "reason": "step_failed", "error": "KeyError", "number": NUMBER}
    assert _failed_audits(ops) == [row]
    third = _driver(ops, task)
    assert third[failing.FAILED][OLDER_KEY] == {
        "count": failing.LIMIT,
        "error": "KeyError",
        "since": format_time(store.in_ms(now + MINUTE)),
        "unreadable_since": format_time(store.in_ms(now + MINUTE)),
    }
    # a failure that stays writes nothing more
    _sweep(ops, now + 4 * MINUTE)
    assert _driver(ops, task) == third
    assert _failed_audits(ops) == [row]
    # the first success clears it
    _keep(ops, task, {**third, store.OTHERS: {OLDER_KEY: good}})
    _sweep(ops, now + 5 * MINUTE)
    assert failing.FAILED not in _driver(ops, task)
    assert machine.State.of(_driver(ops, task)[store.OTHERS][OLDER_KEY]).number == NUMBER


@pytest.mark.parametrize("failing_one", [NUMBER, NEWER], ids=["the older one", "the newest one"])
def test_a_statement_that_times_out_for_one_pull_request_stops_no_other(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, failing_one: int
) -> None:
    """A real `statement_timeout` of PostgreSQL, which aborts the transaction it runs in. Red on the old code: neither
    pull request got a job."""
    task, _session_id, _second = _two(ops)
    now, real = _now(ops), store._facts_of

    def slow(connection: Any, task_id: Any, pull: Any, *args: Any, **values: Any) -> Any:
        if int(pull[2]) == failing_one:
            connection.execute("SET LOCAL statement_timeout = 20")
            connection.execute("SELECT pg_sleep(5)")
        return real(connection, task_id, pull, *args, **values)

    key, good = (OLDER_KEY, NEWER) if failing_one == NUMBER else (NEWER_KEY, NUMBER)
    with monkeypatch.context() as patched:
        patched.setattr(store, "_facts_of", slow)
        _sweep(ops, now)
        assert _counts(ops, task) == {key: (1, "QueryCanceled")}
        [job] = _jobs(ops)
        assert f"#{good}" in job["text"]
        assert f"#{failing_one}" not in job["text"]
    _sweep(ops, now + MINUTE)  # the failure is over: the next pass decides it too
    assert _counts(ops, task) == {}
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2


def test_an_unreadable_state_of_the_newest_pull_request_moves_as_it_is(ops: Ops) -> None:
    """The newest one's own state is unreadable, then a newer pull request becomes the task's: the unreadable state
    moves to the others unchanged, its failures go on under the same key, and the newer one is decided."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    broken = _unreadable(_driver(ops, task))
    _keep(ops, task, broken)
    _sweep(ops, now + MINUTE)
    assert {key: item for key, item in _driver(ops, task).items() if key != failing.FAILED} == broken
    assert _counts(ops, task) == {OLDER_KEY: (1, "KeyError")}
    _another(ops, task, _second_repo(ops), NEWER, "e" * 40)
    _sweep(ops, now + 2 * MINUTE)
    newest = _driver(ops, task)
    assert (newest["number"], newest["step"]) == (NEWER, "review_1")
    assert newest[store.OTHERS] == {OLDER_KEY: broken}
    assert _counts(ops, task) == {OLDER_KEY: (2, "KeyError")}


def test_a_state_without_its_number_passes_nothing_to_another_pull_request_of_the_same_head(ops: Ops) -> None:
    """Two pull requests of the task with one head: the state of the first has lost its number, so it cannot move to
    the others when the second becomes the task's newest, and is given up there. Red before: the second one went on with
    the scope, the carried Review 1 and the closing comment of the first."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    at = store.in_ms(now)
    first = replace(
        _state(ops, task),
        scope=machine.Scope(machine.FULL, "b" * 40, 301, at, reason="wide"),
        carry=(machine.Carry(1, machine.CARRIED, "b" * 40, 302, at, "tree", "c" * 40),),
        writes=(machine.Write(UUID(int=3), machine.CLOSING_COMMENT, HEAD, at),),
    )
    broken = {key: item for key, item in first.json(at).items() if key != "number"}
    _keep(ops, task, broken)
    _another(ops, task, _second_repo(ops), NEWER, HEAD)
    _sweep(ops, now + MINUTE)
    beside = (failing.FAILED, store.OTHERS)
    assert {key: item for key, item in _driver(ops, task).items() if key not in beside} == broken
    assert _counts(ops, task) == {NEWER_KEY: (1, "KeyError")}
    _sweep(ops, now + 2 * MINUTE + failing.UNREAD_WAIT)
    newest = _state(ops, task)
    assert (store.key_of(str(newest.repo), newest.number or 0), newest.head) == (NEWER_KEY, HEAD)
    assert (newest.scope, newest.carry, newest.writes) == (None, (), ())
    assert _counts(ops, task) == {}


def test_a_hand_back_that_fails_stops_no_pull_request_of_the_machine(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreadable hand-back is kept and counted under its own key; a failure of the whole part keeps every one."""
    task, _session_id, second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    handed = machine.State(step=machine.HANDED_BACK, repo=REPO, number=7, since=store.in_ms(now)).json(now)
    kept = {**before[store.OTHERS], BACK: _unreadable(handed)}
    _keep(ops, task, {**before, store.OTHERS: kept})
    _head(ops, second, "d" * 40)
    _sweep(ops, now + MINUTE)
    assert _state(ops, task).head == "d" * 40
    assert _driver(ops, task)[store.OTHERS][BACK] == kept[BACK]
    assert _counts(ops, task) == {BACK: (1, "KeyError")}

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    _keep(ops, task, {**before, store.OTHERS: {**before[store.OTHERS], BACK: handed}})
    monkeypatch.setattr(store, "hand_backs", broken)
    _head(ops, second, "f" * 40)
    _sweep(ops, now + 2 * MINUTE)
    assert _state(ops, task).head == "f" * 40
    assert _driver(ops, task)[store.OTHERS][BACK] == handed
    assert _counts(ops, task) == {store.HANDED: (1, "RuntimeError")}


def _handed(ops: Ops, task: str) -> dict[str, Any]:
    """The kept hand-backs of the task by their key."""
    kept = _driver(ops, task).get(store.OTHERS) or {}
    return {key: value for key, value in kept.items() if key.startswith(store.HANDED)}


def test_a_hand_back_that_fails_keeps_no_other_one_from_its_job(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two places the rows name, and the reason of the older one cannot be read. Red before: both shared one part, so
    neither pull request got its job while that lasted."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _take_part(ops, task, session, "created", {**PULL, "number": 614}, tag=OTHER)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    _session(ops, session, "idle")
    now, real = _now(ops), store.start_reason_of
    first, second = store.hand_key(1, TAG), store.hand_key(1, OTHER)

    def broken(connection: Any, task_id: UUID, pull: tuple[UUID, int] | None = None) -> Any:
        if pull is not None and pull[1] == PULL["number"]:
            connection.execute("SELECT 1 / 0")
        return real(connection, task_id, pull)

    with monkeypatch.context() as patched:
        patched.setattr(store, "start_reason_of", broken)
        _sweep(ops, now)
        assert _counts(ops, task) == {first: (1, "DivisionByZero")}
        assert [(key, kept["number"]) for key, kept in _handed(ops, task).items()] == [(second, 614)]
        [job] = _jobs(ops)
        assert _post(ops, job["id"], session).status_code == 200
        _turn(ops, session)
    _sweep(ops, now + MINUTE)
    assert _counts(ops, task) == {}
    assert _handed(ops, task).keys() == {first, second}
    [again] = _jobs(ops)
    assert again["id"] == _handed(ops, task)[first]["order"]["id"]


def test_a_kept_hand_back_whose_read_fails_stays_and_keeps_no_other_one_from_its_job(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the hub leads, whether anybody works on a kept hand-back is read for each by itself."""
    core_org(ops.scene.org)
    lead(ops.desk)
    task, session = _on(ops)
    _take_part(ops, task, session, "created", ELSEWHERE)
    _take_part(ops, task, session, "created", {**ELSEWHERE, "number": 8}, tag=OTHER)
    _session(ops, session, "idle")
    now, first, second = _now(ops), store.hand_key(1, TAG), store.hand_key(1, OTHER)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    before = _handed(ops, task)
    assert before.keys() == {first}

    def broken(connection: Any, *_args: Any, **_values: Any) -> None:
        connection.execute("SELECT 1 / 0")

    with monkeypatch.context() as patched:
        patched.setattr(store, "_offered_back", broken)
        _sweep(ops, now + MINUTE)
    assert _counts(ops, task) == {first: (1, "DivisionByZero")}
    after = _handed(ops, task)
    assert after.keys() == {first, second}
    assert after[first] == before[first]
    [other] = _jobs(ops)
    assert other["id"] == after[second]["order"]["id"]
    _sweep(ops, now + 2 * MINUTE)
    assert _counts(ops, task) == {}
    assert _handed(ops, task).keys() == {first, second}


def test_a_hand_back_that_dropped_out_stays_while_its_turn_cannot_be_read(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its pull request is merged. Its turn may still run as far as the hub knows, so it holds the next hand-back; once
    the turn is read, and is over, it drops out and the next one comes."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "created", ELSEWHERE)
    _take_part(ops, task, session, "created", {**ELSEWHERE, "number": 8}, tag=OTHER)
    _session(ops, session, "idle")
    now, first, second = _now(ops), store.hand_key(1, TAG), store.hand_key(1, OTHER)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    before = _handed(ops, task)
    assert before.keys() == {first}
    ops.desk.execute(
        "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now() WHERE tag = %s", TAG
    )

    real = store._running

    def broken(connection: Any, state: machine.State, **values: Any) -> bool:
        if store._delivered(state):  # only the turn of a delivered job is read
            connection.execute("SELECT 1 / 0")
        return real(connection, state, **values)

    with monkeypatch.context() as patched:
        patched.setattr(store, "_running", broken)
        _sweep(ops, now + MINUTE)
    assert _counts(ops, task) == {first: (1, "DivisionByZero")}
    assert _handed(ops, task) == before
    assert _jobs(ops) == []
    _sweep(ops, now + 2 * MINUTE)
    assert _counts(ops, task) == {}
    [other] = _jobs(ops)
    after = _handed(ops, task)
    assert after.keys() == {second}
    assert after[second]["order"]["id"] == other["id"]


def test_the_audit_of_a_failing_hand_back_names_its_number(ops: Ops) -> None:
    """Red before: its key is an opaque place, so the row named no pull request."""
    task, _session_id, _second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    handed = machine.State(step=machine.HANDED_BACK, repo=REPO, number=7, since=store.in_ms(now)).json(now)
    _keep(ops, task, {**before, store.OTHERS: {**before[store.OTHERS], BACK: _unreadable(handed)}})
    for minute in range(1, failing.LIMIT + 1):
        _sweep(ops, now + minute * MINUTE)
    row = {"mode": "coordinator", "step": "handed_back", "reason": "step_failed", "error": "KeyError", "number": 7}
    assert _failed_audits(ops) == [row]


@pytest.mark.parametrize("unreadable", [False, True], ids=["its facts", "its kept state"])
def test_a_failing_pull_request_with_a_waiting_job_holds_a_hand_back(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch, unreadable: bool
) -> None:
    """Red before: the pull request whose decision failed was missing where a hand-back looks for the other jobs, so the
    hand-back was given into the turn its waiting job is for."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    _not_core(ops, task, session, "created")
    _session(ops, session, "idle")

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    with monkeypatch.context() as patched:
        if unreadable:
            _keep(ops, task, _unreadable(before))
        else:
            patched.setattr(store, "_facts_of", broken)
        _sweep(ops, now + MINUTE)
        assert _counts(ops, task) == {OLDER_KEY: (1, "KeyError" if unreadable else "RuntimeError")}
        assert _handed(ops, task) == {}
    _keep(ops, task, before)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _sweep(ops, now + 2 * MINUTE)  # the turn of that job is over: the hand-back comes
    [(_key, handed)] = _handed(ops, task).items()
    assert (handed["order"]["kind"], handed["order"]["reason"]) == (machine.HAND_BACK, "not_core")


def test_a_turn_that_cannot_be_read_stops_no_other_pull_request(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whether the turn of a delivered job began is read for each pull request by itself. Red before: one read that
    failed ended the decision of the whole task."""
    task, session, second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session, covers=job["covers"]).status_code == 200
    _turn(ops, session)
    kept, real = _driver(ops, task)[store.OTHERS][OLDER_KEY], store._running

    def broken(connection: Any, state: machine.State, **values: Any) -> bool:
        if state.number == NUMBER:
            connection.execute("SELECT 1 / 0")
        return real(connection, state, **values)

    _head(ops, second, "d" * 40)
    with monkeypatch.context() as patched:
        patched.setattr(store, "_running", broken)
        _sweep(ops, now + MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", "d" * 40)
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: kept}
    assert _counts(ops, task) == {OLDER_KEY: (1, "DivisionByZero")}
    _sweep(ops, now + 2 * MINUTE)
    assert _counts(ops, task) == {}


def test_an_unreadable_state_is_given_up_and_no_review_is_ordered_twice(ops: Ops) -> None:
    """An open pull request goes on after `UNREAD_WAIT`, waiting for the review that may be running: only once that run
    ended without a result is it started again. Red before: the state stayed unreadable for ever."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    helper = _helper(ops, session, now)  # the review of that job runs
    broken = _unreadable(_driver(ops, task))
    _keep(ops, task, broken)
    for passed in (timedelta(), failing.UNREAD_WAIT):
        _sweep(ops, now + MINUTE + passed)
        assert {key: item for key, item in _driver(ops, task).items() if key != failing.FAILED} == broken
    given_up = now + 2 * MINUTE + failing.UNREAD_WAIT
    _sweep(ops, given_up)
    state = _state(ops, task)
    assert (state.step, state.order, state.head, state.tries) == ("review_1", None, HEAD, 1)
    assert _counts(ops, task) == {}
    _sweep(ops, given_up + machine.REVIEW_IDLE * 2)  # the review runs on: no second one
    assert _state(ops, task).order is None
    _ended(ops, helper, "idle", given_up + machine.REVIEW_IDLE * 2)  # its turn ended without a result
    _sweep(ops, given_up + machine.REVIEW_IDLE * 3)
    assert _state(ops, task).order is None
    _sweep(ops, given_up + machine.REVIEW_IDLE * 3 + MINUTE)
    again = _state(ops, task)
    assert again.order is not None
    assert (again.order.kind, again.tries) == ("review_1", 2)


def test_failures_of_another_kind_use_up_nothing_of_the_wait(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Statements ran into their limit for 16 minutes, then the state cannot be read. Red before: it was given up in the
    first pass that could not read it, because the wait counted from the first failure of any kind."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    broken = _unreadable(_driver(ops, task))

    def slow(*_args: Any, **_values: Any) -> Any:
        raise psycopg.errors.QueryCanceled("an invented failure")

    def kept() -> dict[str, Any]:
        """The one entry; the state is as it was stored."""
        driver = _driver(ops, task)
        [entry] = driver.pop(failing.FAILED).values()
        assert driver == broken
        return cast(dict[str, Any], entry)

    with monkeypatch.context() as patched:
        patched.setattr(store, "_facts_of", slow)
        for minute in (1, 17):
            _sweep(ops, now + minute * MINUTE)
    failed = _driver(ops, task)[failing.FAILED]
    since = format_time(store.in_ms(now + MINUTE))
    assert failed == {OLDER_KEY: {"count": 2, "error": "QueryCanceled", "since": since}}
    _keep(ops, task, {**broken, failing.FAILED: failed})
    unread = now + 18 * MINUTE
    entry = {"count": 3, "error": "KeyError", "since": since, "unreadable_since": format_time(store.in_ms(unread))}
    for passed in (timedelta(), failing.UNREAD_WAIT):
        _sweep(ops, unread + passed)
        assert kept() == entry
    # given up, but the pass fails for another reason: it stays given up
    with monkeypatch.context() as patched:
        patched.setattr(store, "_facts_of", slow)
        _sweep(ops, unread + failing.UNREAD_WAIT + MINUTE)
    assert kept() == {**entry, "error": "QueryCanceled"}
    _sweep(ops, unread + failing.UNREAD_WAIT + 2 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.order, state.head, state.tries) == ("review_1", None, HEAD, 1)
    assert _counts(ops, task) == {}


def test_a_review_the_hub_holds_moves_a_pull_request_on_whose_state_was_given_up(ops: Ops) -> None:
    """The older pull request of two: its clean Review 1 came while its state was unreadable, so Review 2 is next."""
    task, session, _second = _two(ops)
    repo = ops.desk.rows("SELECT id::text FROM hub.core_repo WHERE full_name = %s", REPO)[0][0]
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    broken = _unreadable(before[store.OTHERS][OLDER_KEY])
    _keep(ops, task, {**before, store.OTHERS: {OLDER_KEY: broken}})
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _sweep(ops, now + MINUTE)
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: broken}
    later = now + 2 * MINUTE + failing.UNREAD_WAIT
    _checks(ops, repo, "success", built=later)  # no light check is awaited
    _sweep(ops, later)
    older = machine.State.of(_driver(ops, task)[store.OTHERS][OLDER_KEY])
    assert (older.step, older.order) == ("review_2", None)  # it may be running: it is waited for as well
    assert _counts(ops, task) == {}


def test_an_unreadable_state_of_a_closed_pull_request_ends(ops: Ops) -> None:
    """Red before: the state of a closed pull request stayed unreadable, and `step_failed` with it, for ever."""
    task, _session_id, _second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    broken = _unreadable(before[store.OTHERS][OLDER_KEY])
    _keep(ops, task, {**before, store.OTHERS: {OLDER_KEY: broken}})
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", NUMBER)
    _sweep(ops, now + MINUTE)
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: broken}
    _sweep(ops, now + 2 * MINUTE + failing.UNREAD_WAIT)
    older = machine.State.of(_driver(ops, task)[store.OTHERS][OLDER_KEY])
    assert (older.step, older.order, older.number) == ("closed", None, NUMBER)
    assert _counts(ops, task) == {}


def test_an_unreadable_hand_back_is_given_once_more(ops: Ops, core_org: CoreOrg) -> None:
    """The hub no longer knows whether the session got it, and nothing else continues that pull request."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _not_core(ops, task, session, "created")
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    driver = _driver(ops, task)
    [(key, handed)] = _handed(ops, task).items()
    _keep(ops, task, {**driver, store.OTHERS: {key: _unreadable(handed)}})
    _sweep(ops, now + MINUTE)
    assert _handed(ops, task) == {key: _unreadable(handed)}
    assert _jobs(ops) == []
    _sweep(ops, now + 2 * MINUTE + failing.UNREAD_WAIT)
    [again] = _jobs(ops)
    assert again["id"] != job["id"]
    assert _handed(ops, task)[key]["order"]["id"] == again["id"]
    assert _counts(ops, task) == {}


def test_a_hand_back_given_up_stays_so_while_it_waits_for_another_job(ops: Ops, core_org: CoreOrg) -> None:
    """Its new job waits for the job of another pull request. Red before: its count was lost, so its wait of 15 minutes
    began again with the next pass."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _not_core(ops, task, session, "created")
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    [(key, handed)] = _handed(ops, task).items()
    since = format_time(store.in_ms(now - failing.UNREAD_WAIT))
    failed = {key: {"count": 1, "error": "KeyError", "since": since, "unreadable_since": since}}
    others = {store.OTHERS: {key: _unreadable(handed)}}
    _keep(ops, task, {**_driver(ops, task), **others, failing.FAILED: failed})
    _pull(ops, task)
    _sweep(ops, now + MINUTE)
    [other] = _jobs(ops)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, str(order.id)) == ("review_1", other["id"])
    assert _handed(ops, task) == others[store.OTHERS]
    assert _driver(ops, task)[failing.FAILED] == failed
    assert _post(ops, other["id"], session).status_code == 200
    _turn(ops, session)
    _sweep(ops, now + 2 * MINUTE)
    again = _handed(ops, task)[key]
    assert (again["order"]["kind"], again["order"]["id"] != job["id"]) == (machine.HAND_BACK, True)
    assert _counts(ops, task) == {}


def test_a_report_of_a_job_whose_state_cannot_be_read_is_sent_again(ops: Ops) -> None:
    """Red before: it was answered `delivered` though nothing was kept of it."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    [job] = _jobs(ops)
    before = _driver(ops, task)
    _keep(ops, task, _unreadable(before))
    answer = _post(ops, job["id"], session)
    assert (answer.status_code, answer.headers["Retry-After"]) == (503, "1")
    _keep(ops, task, before)
    assert _post(ops, job["id"], session).json() == {"state": "delivered"}


def test_a_report_of_two_jobs_with_one_unreadable_keeps_the_other_and_is_sent_again(ops: Ops) -> None:
    """Red before: it was answered `delivered`, so the device never reported the job whose state could not be read."""
    task, session, _second = _two(ops)
    _sweep(ops, _now(ops))
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2
    before = _driver(ops, task)
    good, broken = before[store.OTHERS][OLDER_KEY], _unreadable(before[store.OTHERS][OLDER_KEY])
    _keep(ops, task, {**before, store.OTHERS: {OLDER_KEY: broken}})
    for _report in range(2):  # the second one finds the readable job delivered already
        answer = _post(ops, job["id"], session, covers=job["covers"])
        assert (answer.status_code, answer.headers["Retry-After"]) == (503, "1")
        kept = _driver(ops, task)
        assert kept["order"]["delivered_at"] is not None
        assert kept[store.OTHERS] == {OLDER_KEY: broken}
    assert _jobs(ops) == []  # the readable one is not handed over again
    _keep(ops, task, {**kept, store.OTHERS: {OLDER_KEY: good}})
    assert _post(ops, job["id"], session, covers=job["covers"]).json() == {"state": "delivered"}
    after = _driver(ops, task)
    assert after["order"] == kept["order"]
    assert after[store.OTHERS][OLDER_KEY]["order"]["delivered_at"] is not None


def test_the_savepoints_of_a_pass_do_not_grow_with_the_pull_requests(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cost ADR-1417 names: one savepoint (two statements) for the decisions, one for the hand-backs and one for the
    turns of the delivered jobs, and one more for each job that waits for its delivery."""
    task, session, repo = _task(ops, 2)
    now, config, plain = _now(ops), ops.hub.app.state.hub.config, psycopg.Connection.transaction

    def savepoints(at: datetime) -> int:
        found: list[None] = []

        def counted(self: Any, *args: Any, **values: Any) -> Any:
            found.append(None)
            return plain(self, *args, **values)

        with transaction(ops.hub.pool) as connection, monkeypatch.context() as patched:
            patched.setattr(psycopg.Connection, "transaction", counted)
            online = config.device_online_seconds
            store.step(connection, UUID(task), at, config.features, online_seconds=online, effects=Effects())
        return len(found)

    def handed_over() -> None:
        for job in _jobs(ops):
            assert _post(ops, job["id"], session, covers=job["covers"]).status_code == 200
        _turn(ops, session)

    _sweep(ops, now)
    assert savepoints(now + timedelta(seconds=10)) == 2 + 2  # two jobs wait, none was delivered
    handed_over()
    assert savepoints(now + timedelta(seconds=20)) == 3
    for number in range(NUMBER + 2, NUMBER + 5):
        _another(ops, task, repo, number, f"{number:040x}")
    _sweep(ops, now + timedelta(seconds=30))
    assert savepoints(now + timedelta(seconds=40)) == 3 + 3
    handed_over()
    assert savepoints(now + timedelta(seconds=50)) == 3  # five pull requests cost what two did


def test_one_failed_start_ends_the_starts_of_a_pass(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every job of the task would start the same session. Red before: the start was tried again for each waiting pull
    request of the pass. The next pass begins with the one that failed least often."""
    task, session, _second = _two(ops)
    other, _other_session = ops.session()
    ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", other, session)  # the task has no session
    now = _now(ops)
    tried: list[None] = []

    def broken(*_args: Any, **_values: Any) -> Any:
        tried.append(None)
        raise RuntimeError("an invented failure")

    monkeypatch.setattr(openpulls, "start_main", broken)
    for minute, times in enumerate(((1, 0), (1, 1), (2, 1), (2, 2), (3, 2))):
        _sweep(ops, now + minute * MINUTE)
        assert len(tried) == minute + 1
        found = {key: count for key, (count, _error) in _counts(ops, task).items()}
        assert (found[NEWER_KEY], found.get(OLDER_KEY, 0)) == times


def test_the_starts_take_turns_once_all_failed_equally_often(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The counts stop at `LIMIT`. Red before: from then on the start for the newest one was tried in every pass, and
    the other one never got its turn, also when its start would have worked again."""
    task, _session_id, _second = _two(ops)
    now = _now(ops)
    tried: list[int | None] = []

    def broken(_connection: Any, _task: Any, state: machine.State, *_args: Any, **_values: Any) -> Any:
        tried.append(state.number)
        raise RuntimeError("an invented failure")

    monkeypatch.setattr(store, "wake", broken)
    for minute in range(2 * failing.LIMIT + 4):
        _sweep(ops, now + minute * MINUTE)
    assert tried == [NEWER, NUMBER] * (failing.LIMIT + 2)
    assert _counts(ops, task) == dict.fromkeys((NEWER_KEY, OLDER_KEY), (failing.LIMIT, "RuntimeError"))
    assert len(_failed_audits(ops)) == 2  # one row each, however long it lasts


def test_an_untried_start_keeps_no_failure_of_a_state_that_is_readable_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start for the newest one fails, so the older one's is not tried in this pass. Red before: its entry stayed,
    with the wait of a state nobody could read, though this pass had read it."""
    task, _session_id, _second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    since = format_time(store.in_ms(now))
    entry = {"count": 2, "error": "KeyError", "since": since, "unreadable_since": since}
    _keep(ops, task, {**_driver(ops, task), failing.FAILED: {OLDER_KEY: entry}})

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    monkeypatch.setattr(store, "wake", broken)
    _sweep(ops, now + MINUTE)
    assert _counts(ops, task) == {NEWER_KEY: (1, "RuntimeError")}


def test_a_start_that_fails_keeps_the_job_and_is_tried_again(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start of a session for a job raises: the job stays ordered, and the next pass starts the session. Red on the
    old code: the job was rolled back with it."""
    task, session, _second = _two(ops)
    other, _other_session = ops.session()
    ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", other, session)  # the task has no session
    now = _now(ops)

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    with monkeypatch.context() as patched:
        patched.setattr(openpulls, "start_main", broken)
        _sweep(ops, now)
    first = _state(ops, task).order
    assert first is not None
    assert (first.kind, first.woken) == ("review_1", None)
    assert _main_sessions(ops, task) == []
    assert _counts(ops, task)[NEWER_KEY] == (1, "RuntimeError")
    _sweep(ops, now + MINUTE)
    again = _state(ops, task).order
    assert again is not None
    assert again.id == first.id
    assert len(_main_sessions(ops, task)) == 1
    assert _counts(ops, task) == {}


@pytest.mark.usefixtures("comments_decide")  # the reviews are comments: they count while records_decide is off
def test_a_closing_job_is_kept_only_with_its_record(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The closing record of one pull request cannot be written: its job, which names the record, is not kept, and the
    other pull request gets its own job in the same pass."""
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    first = _state(ops, task).order
    assert first is not None
    _post(ops, str(first.id), session)
    _turn(ops, session)
    for run in (1, 2):
        _review(ops, repo, run, "no_defect", comment=970 + run, at=now + MINUTE)
    _checks(ops, repo, "success", built=now + MINUTE)
    _another(ops, task, _second_repo(ops), NEWER, "e" * 40)

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    with monkeypatch.context() as patched:
        patched.setattr(hub_records, "closing", broken)
        _sweep(ops, now + 2 * MINUTE)
    kept = _driver(ops, task)
    assert (kept["number"], kept["order"]["kind"]) == (NEWER, "review_1")
    assert kept[store.OTHERS][OLDER_KEY]["order"]["id"] == str(first.id)  # as it was, without a closing job
    assert _counts(ops, task) == {OLDER_KEY: (1, "RuntimeError")}
    _sweep(ops, now + 3 * MINUTE)
    assert _driver(ops, task)[store.OTHERS][OLDER_KEY]["order"]["kind"] == "closing"
    assert _counts(ops, task) == {}


def test_a_failure_of_the_shared_part_is_counted_shown_and_cleared(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """What all pull requests of the task share raises: the state stays, the failure is counted in a transaction of its
    own. Red on the old code: nothing but a line in the log."""
    task, _session_id, _second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)

    def broken(*_args: Any, **_values: Any) -> Any:
        raise psycopg.errors.QueryCanceled("an invented failure")

    with monkeypatch.context() as patched:
        patched.setattr(store, "newest_main", broken)
        for minute in range(1, 5):
            _sweep(ops, now + minute * MINUTE)
            assert _counts(ops, task) == {failing.SHARED: (min(minute, failing.LIMIT), "QueryCanceled")}
    after = _driver(ops, task)
    assert {key: item for key, item in after.items() if key != failing.FAILED} == before
    row = {"mode": "coordinator", "step": "review_1", "reason": "step_failed", "error": "QueryCanceled"}
    assert _failed_audits(ops) == [row]
    _sweep(ops, now + 5 * MINUTE)
    assert failing.FAILED not in _driver(ops, task)
    # a task whose mode went off meanwhile keeps nothing
    _off(ops, task)
    before = _driver(ops, task)
    with transaction(ops.hub.pool) as connection:
        store.failed(connection, UUID(task), now, RuntimeError("an invented failure"))
    assert _driver(ops, task) == before


def test_a_failure_that_cannot_be_counted_ends_no_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    task, _session_id, _second = _two(ops)

    def broken(*_args: Any, **_values: Any) -> Any:
        raise RuntimeError("an invented failure")

    monkeypatch.setattr(store, "newest_main", broken)
    monkeypatch.setattr(store, "failed", broken)
    assert _sweep(ops, _now(ops)) == 0
    assert f"coordinator.sweep task={task} failure not counted" in caplog.text


@pytest.mark.parametrize(
    ("error", "counted"),
    [
        (psycopg.OperationalError("no connection"), False),
        (psycopg.errors.AdminShutdown("the server ends"), False),
        (psycopg.errors.QueryCanceled("a statement ran into its limit"), True),
    ],
    ids=["no connection", "shutdown", "time limit"],
)
def test_an_outage_of_the_database_is_counted_on_no_task(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, error: Exception, counted: bool
) -> None:
    """Red before: every task of the pass tried a second connection to count its failure."""
    _two(ops)
    found: list[Exception] = []

    def broken(*_args: Any, **_values: Any) -> Any:
        raise error

    monkeypatch.setattr(store, "newest_main", broken)
    monkeypatch.setattr(store, "failed", lambda _connection, _task, _now, failure: found.append(failure))
    assert _sweep(ops, _now(ops)) == 0
    assert found == ([error] if counted else [])


def test_the_carry_over_and_the_scope_leave_out_an_unreadable_state(ops: Ops) -> None:
    """Red on the old code: one unreadable state raised in `carry.due` and ended the pass for every task."""
    task, _session_id, _repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        assert len(carry.due(connection)[0]) == 1
    broken = _unreadable(_driver(ops, task))
    _keep(ops, task, broken)
    found = machine.Scope("full", "b" * 40, 301, store.in_ms(now), reason="wide")
    judged = machine.Carry(1, "carried", "b" * 40, 301, store.in_ms(now))
    with transaction(ops.hub.pool) as connection:
        assert carry.due(connection) == ([], store.FIRST)
        assert carry.due(connection, 1) == ([], UUID(task))  # it was looked at, so the pass goes on behind it
        assert not scope.keep(connection, UUID(task), (REPO, NUMBER, HEAD), found, now)
        # it became unreadable after `due`: red before, the error ended the whole pass of the reader
        assert not carry.keep(connection, UUID(task), (REPO, NUMBER, HEAD), [judged], now)
    assert _driver(ops, task) == broken


@pytest.mark.parametrize("key", ["no number", "#7", f"{REPO}#x", f"{REPO}#9999999999"])
def test_a_malformed_key_costs_its_entry_alone(ops: Ops, key: str) -> None:
    """A state under a key that names no pull request is kept, counted and audited like an unreadable one and dropped
    after the same time. Red before: the decision of the whole task failed in every pass, or, without a repository, the
    entry vanished without a word."""
    task, _session_id, second = _two(ops)
    now = _now(ops)
    _sweep(ops, now)
    before = _driver(ops, task)
    misnamed = machine.State(
        step="checks", repo="invented-org/invented-gone", number=7, head="c" * 40, since=store.in_ms(now)
    ).json(now)
    _keep(ops, task, {**before, store.OTHERS: {**before[store.OTHERS], key: misnamed}})
    _head(ops, second, "d" * 40)
    _sweep(ops, now + MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.head) == ("review_1", "d" * 40)
    others = _driver(ops, task)[store.OTHERS]
    assert others.keys() == {OLDER_KEY, key}
    assert others[key] == misnamed  # kept as it is stored
    assert _counts(ops, task) == {key: (1, "ValueError")}
    for minute in (2, 3):
        _sweep(ops, now + minute * MINUTE)
    row = {"mode": "coordinator", "step": "checks", "reason": "step_failed", "error": "ValueError", "number": 7}
    assert _failed_audits(ops) == [row]
    _sweep(ops, now + 2 * MINUTE + failing.UNREAD_WAIT)
    assert _driver(ops, task)[store.OTHERS].keys() == {OLDER_KEY}
    assert _counts(ops, task) == {}


def _judging(ops: Ops, monkeypatch: pytest.MonkeyPatch, module: Any, broken: Callable[[Any], None]) -> tuple[Any, str]:
    """A due task behind an invented one for whose `keep` `broken` is called, in the pass of the carry-over or of the
    scope (`module`), and the context of that pass; GitHub is not asked."""
    task, _session_id, _repo, now = _observed(ops)
    at, plain = store.in_ms(now), module.keep
    with ops.hub.pool.connection() as connection:
        [item], _after = module.due(connection)
    first = replace(item, task_id=UUID(int=1))
    found: Any = machine.Scope("full", OLD, 301, at, reason="wide")
    if module is carry:
        found = [machine.Carry(1, "changed", OLD, 301, at, "patch_id")]

    async def judged(*_args: Any) -> Any:
        return found

    def keep(connection: Any, task_id: UUID, *args: Any) -> Any:
        if task_id == first.task_id:
            broken(connection)
        return plain(connection, task_id, *args)

    monkeypatch.setattr(module, "due", lambda *_args: ([first, item], store.FIRST))
    monkeypatch.setattr(module, "judge", judged)
    monkeypatch.setattr(module, "keep", keep)
    monkeypatch.setattr(module, "_last", [None])
    monkeypatch.setattr(module, "_after", [store.FIRST])
    return _reading(ops, now, CARRY_ON if module is carry else SCOPE_ON), task


@pytest.mark.parametrize("module", [carry, scope], ids=["carry-over", "scope"])
def test_a_judgement_that_cannot_be_kept_stops_no_other_task(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, module: Any
) -> None:
    """An outage of the database still ends the pass, since it would meet every further task as well. Then a real error
    of PostgreSQL while the judgement of one task is kept. Red before: that ended the reader's pass too, so the task
    behind it got no judgement."""
    outages = [psycopg.OperationalError("no connection")]

    def broken(connection: Any) -> None:
        if outages:
            raise outages.pop()
        connection.execute("SELECT 1 / 0")

    context, task = _judging(ops, monkeypatch, module, broken)
    with pytest.raises(psycopg.OperationalError):
        asyncio.run(module.judge_due(context, cast(Any, None)))
    state = _state(ops, task)
    assert (state.carry, state.scope) == ((), None)
    module._last[0] = None  # the next pass is due
    assert asyncio.run(module.judge_due(context, cast(Any, None))) == 1
    state = _state(ops, task)
    assert (len(state.carry), state.scope is not None) == ((1, False) if module is carry else (0, True))
    assert f"task={UUID(int=1)} failed" in caplog.text


def _failures(connection: Any, kept: object = None) -> failing.Failures:
    now = parse_time("2026-12-31T08:00:00.000Z")
    return failing.Failures.of(connection, UUID(int=1), kept, now)


def test_a_lost_connection_ends_the_pass() -> None:
    """It is no failure of one pull request: the whole decision fails, with one action as with several."""
    for lost in ({"broken": True, "closed": True}, {"broken": False, "closed": True}):
        connection = SimpleNamespace(transaction=nullcontext, **lost)

        def gone() -> None:
            raise psycopg.OperationalError("the connection is lost")

        several: dict[str, Callable[[], None]] = {"a": gone, "b": gone}
        for actions in ({"a": gone}, several):
            failures = _failures(connection)
            with pytest.raises(psycopg.OperationalError):
                failures.each(actions)
            assert failures.found == {}


def test_a_failure_of_the_joint_run_alone_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    """A deadlock or a time limit may hit the joint run and never come again. Red before: it left no trace."""
    failures = _failures(SimpleNamespace(transaction=nullcontext, broken=False, closed=False))
    once = [psycopg.errors.DeadlockDetected("an invented deadlock")]

    def first_fails() -> int:
        if once:
            raise once.pop()
        return 1

    with caplog.at_level("WARNING", logger="agent_hub.coordinator"):
        assert failures.each({"a": first_fails, "b": lambda: 2}) == {"a": 1, "b": 2}
    assert failures.found == {}
    [record] = caplog.records
    assert (record.levelname, UUID(int=1)) == ("WARNING", cast(Any, record.args)[0])
    assert record.exc_info is not None
    assert record.exc_info[0] is psycopg.errors.DeadlockDetected


def test_when_an_unreadable_state_is_given_up() -> None:
    since = parse_time("2026-12-31T08:00:00.000Z") - failing.UNREAD_WAIT
    long = format_time(since - timedelta(milliseconds=1))
    kept: dict[str, dict[str, Any]] = {
        "bound": {"count": 3, "since": long, "unreadable_since": format_time(since)},
        "over": {"count": 3, "since": long, "unreadable_since": long},
        "no time": {"count": 1, "unreadable_since": None},
        "before the key": {"count": 3, "error": "KeyError", "since": long},
    }
    failures = _failures(cast(Any, None), kept)
    assert [failures.over(key) for key in (*kept, "none")] == [False, True, True, False, False]
    # an entry of a hub before the key: the wait begins with this pass, and the count goes on
    assert failures.read({"before the key": {"step": "checks"}}) == {}
    now = format_time(failures.now)
    assert failures.found == {"before the key": {**kept["before the key"], "unreadable_since": now}}


def test_what_is_kept_of_a_failure_and_when_it_is_shown() -> None:
    connection = SimpleNamespace(transaction=nullcontext, broken=False, closed=False)
    kept: object = "no object"  # whatever was written there is read as nothing
    since = None
    for count in (1, 2, 3, 3):
        failures = _failures(connection, kept)
        failures.count("a", type("E" * 80, (Exception,), {})("a text that is never kept"))
        entry = failures.found["a"]
        since = since or entry["since"]
        assert entry == {"count": count, "error": "E" * failing.NAME_MAX, "since": since}
        assert failures.reached == (["a"] if count == 3 and (kept != failures.found) else [])
        shown = failing.shown(failures.found, ("b", "a"))
        assert shown == (failing.Shown("E" * failing.NAME_MAX, since) if count == failing.LIMIT else None)
        kept = failures.found
    # a key that failed before runs in its own savepoint at once, and its success keeps nothing of it
    failures = _failures(connection, kept)
    assert failures.each({"a": lambda: 1, "b": lambda: 2}) == {"a": 1, "b": 2}
    assert failures.found == {}
    assert failing.shown({"a": "no entry", "b": {"count": "3"}}, ("a", "b", "c")) is None
    assert failing.readable(cast(Any, {"step": "checks"})) is None
