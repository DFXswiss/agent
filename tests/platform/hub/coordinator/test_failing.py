"""U-HUB-coordinator-failing (ADR-1417, addendum "One failing pull request stops no other"): one pull request of a task
whose decision raises - an unreadable kept state, a statement that ran into its time limit, a hand-back, a closing
record or the start of a session that fails - keeps its old state while the others of the task go on; three failures in
a row are kept, audited once and shown, and the first success clears them; a failure of what all pull requests share is
counted as well. Every other reader of the kept states goes on past one it cannot read."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from datetime import timedelta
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
from tests.platform.hub.coordinator.test_carry import _observed
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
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
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["comments_decide"]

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


def test_the_carry_over_and_the_scope_leave_out_an_unreadable_state(ops: Ops) -> None:
    """Red on the old code: one unreadable state raised in `carry.due` and ended the pass for every task."""
    task, _session_id, _repo, now = _observed(ops)
    with ops.hub.pool.connection() as connection:
        assert len(carry.due(connection)[0]) == 1
    broken = _unreadable(_driver(ops, task))
    _keep(ops, task, broken)
    found = machine.Scope("full", "b" * 40, 301, store.in_ms(now), reason="wide")
    with transaction(ops.hub.pool) as connection:
        assert carry.due(connection) == ([], store.FIRST)
        assert carry.due(connection, 1) == ([], UUID(task))  # it was looked at, so the pass goes on behind it
        assert not scope.keep(connection, UUID(task), HEAD, found, now)
    assert _driver(ops, task) == broken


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
