"""U-HUB-coordinator-step-job (ADR-3487 point 5 as amended on 2026-12-31): the coordinator's step in a job of its own -
what an event notes, one decision per task and pass, the reads and locks of a step, and the time of a pass."""

from __future__ import annotations

import math
import threading
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import append_audits
from agent_hub.automerge import hubfacts
from agent_hub.contexts import watch
from agent_hub.coordinator import jobs, machine, noted, passes, store
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from tests.platform.hub.coordinator import test_coordinator as base
from tests.platform.hub.operations.support import Ops

PULLS = 10
"""The pull requests of the task whose facts one push to the base changes."""


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """No note and no wait of another test."""
    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(jobs, "_stepped", {})
    monkeypatch.setattr(jobs, "_waiting", {})
    monkeypatch.setattr(jobs, "_alarm", [math.inf])
    monkeypatch.setattr(jobs, "_unread", [0])
    monkeypatch.setattr(jobs, "_retry", [-math.inf])
    monkeypatch.setattr(passes, "PASSES", passes.Passes())


def _context(ops: Ops, now: datetime) -> Any:
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=ops.hub.app.state.hub.config)


def _task(ops: Ops, pulls: int = 1) -> tuple[str, str, str]:
    """A task in the mode whose session rests, with `pulls` open pull requests from `base.NUMBER` on in one repository:
    the task, its session and the repository."""
    task, session = base._on(ops)
    repo = base._pull(ops, task)
    for number in range(base.NUMBER + 1, base.NUMBER + pulls):
        base._another(ops, task, repo, number, f"{number:040x}")
    base._session(ops, session, "idle")
    return task, session, repo


def _built(repo: str, number: int) -> None:
    """What a build of the pull request's changed facts does for the coordinator."""
    pull = SimpleNamespace(coordinated=True, changed=True, repo_id=UUID(repo), number=number)
    hubfacts._step(cast(Any, SimpleNamespace(pull=pull)), repaired=False)


def _steps(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, datetime]]:
    """Every step from now on: its task and the time it decides at."""
    found: list[tuple[str, datetime]] = []
    plain = store.step

    def step(connection: Any, task_id: UUID, now: datetime, *args: Any, **named: Any) -> Any:
        found.append((str(task_id), now))
        return plain(connection, task_id, now, *args, **named)

    monkeypatch.setattr(store, "step", step)
    return found


def _ready(ops: Ops, repo: str, number: int, head: str, at: datetime) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, 'ready', %s, 'hub', '{}', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        head,
        f"{number:064x}",
        at,
    )


def test_one_push_to_the_base_is_one_decision_of_the_task(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: each of the ten builds decided all ten pull requests, inside the worker that built the facts."""
    now = base._now(ops)
    task, _session, repo = _task(ops, PULLS)
    steps = _steps(monkeypatch)
    woken: list[tuple[str, float]] = []
    monkeypatch.setattr(noted, "wake", lambda name, after=0.0: woken.append((name, after)))
    for number in range(base.NUMBER, base.NUMBER + PULLS):
        _built(repo, number)
    assert steps == []  # no build waits for a step
    assert woken == [(noted.JOB, noted.SETTLE_S)]
    assert jobs.step_noted(_context(ops, now)) == 1
    assert steps == [(task, now)]
    orders = [base._state(ops, task), *map(machine.State.of, base._driver(ops, task)[store.OTHERS].values())]
    assert [state.step for state in orders] == ["review_1"] * PULLS
    assert jobs.step_noted(_context(ops, now)) == 0
    assert len(steps) == 1  # the notes are used up


@pytest.mark.parametrize(
    ("gap", "passes_"), [(0.0, 1), (0.08, 2), (1.0, PULLS)], ids=["at once", "one after another", "slowly"]
)
def test_every_build_of_a_push_reaches_a_step_within_a_second(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, gap: float, passes_: int
) -> None:
    """The ten builds of one push end `gap` seconds after each other, on a clock of the test's own: how many decisions
    the task gets, and that none of the builds waits a second for the next one. Red before: ten decisions each time."""
    now = base._now(ops)
    _task_id, _session, repo = _task(ops, PULLS)
    steps, clock, due = _steps(monkeypatch), [0.0], cast(list[float], [])
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    for module in (noted, jobs):
        monkeypatch.setattr(module, "wake", lambda _name, after=0.0: due.append(clock[0] + after))
    builds = [index * gap for index in range(PULLS)]
    left, decided = list(enumerate(builds, base.NUMBER)), cast(list[float], [])
    while left or due:
        if left and (not due or left[0][1] <= min(due)):
            number, clock[0] = left.pop(0)
            _built(repo, number)
            continue
        due.remove(earliest := min(due))
        clock[0] = max(clock[0], earliest)
        before = len(steps)
        jobs.step_noted(_context(ops, now))
        if len(steps) > before:
            decided.append(clock[0])
    assert len(steps) == len(decided) == passes_
    assert all(min(at for at in decided if at >= built) - built < 1 for built in builds)


@pytest.mark.parametrize("gaps", [(0.0,), (0.25,), (0.0, 0.7)], ids=["at once", "a little later", "another meanwhile"])
def test_an_event_during_the_rest_and_the_retry_of_a_step_is_decided_within_a_second(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, gaps: tuple[float, ...]
) -> None:
    """Events `gaps` seconds after a step of the task: the pass they wake finds the task at rest, and the pass after the
    rest finds it held by another transaction. Both waits together, on a clock of the test's own, leave the step of each
    event under a second, also of one that comes while the task is held."""
    now = base._now(ops)
    task, _session, repo = _task(ops)
    steps, clock, due = _steps(monkeypatch), [100.0], cast(list[float], [])
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    for module in (noted, jobs):
        monkeypatch.setattr(module, "wake", lambda _name, after=0.0: due.append(clock[0] + after))
    _built(repo, base.NUMBER)
    jobs.step_noted(_context(ops, now))
    assert len(steps) == 1
    due.clear()  # the timer of the pass that just ran
    events = [clock[0] + gap for gap in gaps]
    rested = clock[0] + jobs.REST_S
    left, ways, decided = list(events), cast(list[str], []), cast(list[float], [])
    while left or due:
        if left and (not due or left[0] <= min(due)):
            clock[0] = left.pop(0)
            _built(repo, base.NUMBER)
            continue
        due.remove(earliest := min(due))
        clock[0] = max(clock[0], earliest + 1e-6)  # here no timer ends early; those that do have a test below
        before = len(steps)
        if clock[0] >= rested and "held" not in ways:
            with transaction(ops.hub.pool) as other:
                other.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
                jobs.step_noted(_context(ops, now))
            assert len(steps) == before
            ways.append("held")
            continue
        jobs.step_noted(_context(ops, now))
        if len(steps) > before:
            decided.append(clock[0])
        ways.append("stepped" if len(steps) > before else "rests" if jobs._waiting else "nothing noted")
    assert ways[:3] == ["rests", "held", "stepped"]
    assert set(ways[3:]) <= {"nothing noted"}  # the timer of an event the retry took along
    assert len(decided) == 1
    assert all(0 < decided[0] - event < 1 for event in events)


def test_no_wait_of_the_job_adds_up_to_a_second() -> None:
    assert noted.SETTLE_S + jobs.REST_S < 1
    assert noted.SETTLE_S + jobs.HELD_S < 1
    assert jobs.REST_S + jobs.HELD_S < 1


def test_a_failed_read_of_the_tasks_loses_no_note(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: the notes were gone with the first failed read, and the task waited for the next sweep."""
    now = base._now(ops)
    task, _session, repo = _task(ops)
    other, other_session = base._on(ops)
    base._session(ops, other_session, "idle")
    steps, again, woken = _steps(monkeypatch), cast(list[float], []), cast(list[float], [])
    clock = [100.0]
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "wake", lambda _name, after=0.0: again.append(after))
    monkeypatch.setattr(noted, "wake", lambda _name, after=0.0: woken.append(after))

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("an invented failure")

    _built(repo, base.NUMBER)
    jobs._waiting[UUID(other)] = 0.0  # one an earlier pass left
    with monkeypatch.context() as patched:
        patched.setattr(jobs, "transaction", broken)
        for _ in range(2):
            assert jobs.step_noted(_context(ops, now)) == 0
            clock[0] = jobs._retry[0]
    assert again == [jobs.HELD_S, 2 * jobs.HELD_S]
    _built(repo, base.NUMBER)
    assert woken == [noted.SETTLE_S] * 2  # a new note waits for no retry
    jobs.step_noted(_context(ops, now))
    assert {found[0] for found in steps} == {task, other}
    assert jobs._unread == [0]


def test_the_failed_reads_of_an_outage_share_one_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """New notes wake further passes during an outage. Red before: each of them set a retry of its own, so the timers
    piled up."""
    clock, again = [100.0], cast(list[float], [])
    context: Any = SimpleNamespace(pool=None)

    def broken(*_args: Any, **_named: Any) -> None:
        raise psycopg.OperationalError("no connection")

    monkeypatch.setattr(jobs, "transaction", broken)
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "wake", lambda _name, after=0.0: again.append(after))

    def read() -> None:
        noted.note_task(UUID(int=1))
        assert jobs.step_noted(context) == 0

    for passed in (0.0, 0.05, 0.1, 0.15):
        clock[0] = 100.0 + passed
        read()
    assert again == [jobs.HELD_S]
    clock[0] = math.nextafter(jobs._retry[0], 0.0)  # the retry itself, a rounding step early: it sets the next one
    read()
    read()
    assert again == [jobs.HELD_S, 2 * jobs.HELD_S]
    # a read in between worked, so the next failure waits the short time again: the later retry does not stand for it
    jobs._unread[0] = 0
    read()
    assert again == [jobs.HELD_S, 2 * jobs.HELD_S, jobs.HELD_S]
    assert set(noted.NOTED.take()[1]) == {UUID(int=1)}  # no note is lost


def test_a_task_just_decided_waits_and_is_not_forgotten(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The builds of one push end one after another: a further one within `REST_S` joins the pass after it."""
    now = base._now(ops)
    task, _session, repo = _task(ops)
    steps, clock, woken = _steps(monkeypatch), [100.0], cast(list[float], [])
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "wake", lambda _name, after=0.0: woken.append(after))
    _built(repo, base.NUMBER)
    jobs.step_noted(_context(ops, now))
    clock[0] += noted.SETTLE_S
    _built(repo, base.NUMBER)
    jobs.step_noted(_context(ops, now))
    assert len(steps) == 1
    assert woken == [pytest.approx(jobs.REST_S - noted.SETTLE_S)]
    clock[0] = 100.0 + jobs.REST_S
    jobs.step_noted(_context(ops, now))
    assert [found[0] for found in steps] == [task, task]


def test_a_task_another_transaction_holds_is_tried_again_only_when_it_is_due(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events of another task and of the held one itself wake the job in between. Red before: each of these passes tried
    the held task again and asked for one more wake."""
    now = base._now(ops)
    task, _session, repo = _task(ops)
    other, other_session = base._on(ops)
    base._session(ops, other_session, "idle")
    clock, woken, tried = [100.0], cast(list[float], []), cast(list[tuple[str, float]], [])
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "wake", lambda _name, after=0.0: woken.append(after))
    plain = jobs._step

    def step(context: Any, job: str, task_id: UUID, *args: Any, **named: Any) -> bool:
        tried.append((str(task_id), clock[0]))
        return plain(context, job, task_id, *args, **named)

    monkeypatch.setattr(jobs, "_step", step)
    _built(repo, base.NUMBER)
    due = [100.0, 100.0 + jobs.HELD_S, 100.0 + jobs.HELD_S + jobs.HELD_S]
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
        assert jobs.step_noted(_context(ops, now)) == 0
        for between in (0.05, 0.1, 0.15):
            clock[0] = 100.0 + between
            noted.note_task(UUID(other))
            _built(repo, base.NUMBER)
            jobs.step_noted(_context(ops, now))
        assert [at for found, at in tried if found == task] == due[:1]
        assert [at for found, at in tried if found == other] == [100.05]  # the other one is decided meanwhile
        assert woken == [pytest.approx(jobs.HELD_S)]
        clock[0] = due[1]
        jobs.step_noted(_context(ops, now))
        assert [at for found, at in tried if found == task] == due[:2]
        assert woken == [pytest.approx(jobs.HELD_S)] * 2
    clock[0] = due[1] + 0.1
    assert jobs.step_noted(_context(ops, now)) == 0  # free by now, but not due
    clock[0] = due[2]
    assert jobs.step_noted(_context(ops, now)) == 1
    assert [at for found, at in tried if found == task] == due


@pytest.mark.parametrize("early", [0.0, 0.0015], ids=["one float step", "the rounding of the event loop"])
def test_an_early_wake_leaves_no_task_without_its_step(ops: Ops, monkeypatch: pytest.MonkeyPatch, early: float) -> None:
    """The wake for a held task and the one for a task just decided each come before their time: one float step, or as
    far as a loop that counts whole milliseconds rounds. Red before: the pass took nothing and asked for no further
    wake, so the task waited for another event or the interval of the job."""
    now = base._now(ops)
    task, _session, _repo = _task(ops)
    steps, clock, woken = _steps(monkeypatch), [100.0], cast(list[float], [])
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(jobs, "wake", lambda _name, after=0.0: woken.append(after))
    noted.note_task(UUID(task))
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
        jobs.step_noted(_context(ops, now))
    assert (len(steps), len(woken)) == (0, 1)
    clock[0] = math.nextafter(jobs._waiting[UUID(task)] - early, 0.0)
    jobs.step_noted(_context(ops, now))
    assert (len(steps), len(woken)) == (1, 1)
    noted.note_task(UUID(task))
    jobs.step_noted(_context(ops, now))
    assert (len(steps), len(woken)) == (1, 2)  # it rests after its decision
    clock[0] = math.nextafter(jobs._waiting[UUID(task)] - early, 0.0)
    jobs.step_noted(_context(ops, now))
    assert (len(steps), len(woken)) == (2, 2)
    assert (jobs._waiting, jobs._alarm) == ({}, [math.inf])


def test_only_completed_decisions_of_a_task_are_counted(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: a task held twice and decided then counted three decisions, and a failed one counted too."""
    now = base._now(ops)
    task, _session, _repo = _task(ops)
    clock = [100.0]
    monkeypatch.setattr(jobs, "_monotonic", lambda: clock[0])

    def counted(name: str) -> int:
        start = f'agent_hub_coordinator_pass_{name}{{job="{noted.JOB}"}} '
        [line] = [line for line in passes.PASSES.lines() if line.startswith(start)]
        return int(line.removeprefix(start))

    def broken(*_args: Any, **_named: Any) -> None:
        raise RuntimeError("an invented failure")

    noted.note_task(UUID(task))
    with transaction(ops.hub.pool) as holder:
        holder.execute("SELECT 1 FROM hub.task_mode WHERE task_id = %s FOR UPDATE", (task,))
        for _ in range(2):
            jobs.step_noted(_context(ops, now))
            clock[0] += jobs.HELD_S
    assert (counted("tasks_total"), counted("seconds_count")) == (0, 2)
    assert jobs.step_noted(_context(ops, now)) == 1
    assert (counted("tasks_total"), counted("seconds_count")) == (1, 3)
    clock[0] += jobs.REST_S
    noted.note_task(UUID(task))
    with monkeypatch.context() as patched:
        patched.setattr(store, "newest_main", broken)
        jobs.step_noted(_context(ops, now))
    assert (counted("tasks_total"), counted("seconds_count")) == (1, 4)


def test_a_ready_of_the_hub_is_left_alone_beside_other_pull_requests(ops: Ops) -> None:
    """Of the pull requests of one pass exactly those whose Ready the hub just recorded stay undecided, the newest one
    and an older one alike; the sweep decides them."""
    now = base._now(ops)
    task, _session, repo = _task(ops, 3)
    newest = base.NUMBER + 2
    _ready(ops, repo, base.NUMBER, base.HEAD, now - timedelta(seconds=1))
    _ready(ops, repo, newest, f"{newest:040x}", now - timedelta(seconds=1))
    noted.note_task(UUID(task))
    assert jobs.step_noted(_context(ops, now)) == 1
    assert base._state(ops, task).order is None
    assert set(base._driver(ops, task)[store.OTHERS]) == {store.key_of(base.REPO, base.NUMBER + 1)}
    base._sweep(ops, now + timedelta(seconds=1))
    assert base._state(ops, task).order is not None
    assert len(base._driver(ops, task)[store.OTHERS]) == 2


def test_a_task_without_the_mode_is_not_stepped(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    now = base._now(ops)
    task, _session = ops.session()
    steps = _steps(monkeypatch)
    noted.note_task(UUID(task))
    assert jobs.step_noted(_context(ops, now)) == 0
    assert steps == []


def test_the_notes_have_a_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(noted, "NOTES_MAX", 2)
    kept, tasks = noted.Noted(), [UUID(int=number) for number in (1, 2, 3)]
    assert [kept.task(task) for task in tasks] == [True, False, False]
    assert kept.take() == ([], tasks[1:])
    assert kept.pull((tasks[0], 7))  # the first note after a pass took them wakes the job again
    kept.take()
    kept.task(tasks[2])
    kept.back([], tasks[:2])
    assert kept.take() == ([], tasks[1:])  # what is put back counts as older than a note since
    kept.back([(tasks[0], 7)], [])
    assert kept.pull((tasks[0], 8))  # and the next note still wakes the job


@pytest.mark.parametrize("queue", [0, 1], ids=["pull requests", "tasks"])
def test_at_the_bound_no_note_put_back_drops_a_fresh_one(monkeypatch: pytest.MonkeyPatch, queue: int) -> None:
    """Red before: one noted again kept the old place of the note put back, so the bound dropped it first."""
    monkeypatch.setattr(noted, "NOTES_MAX", 3)
    kept = noted.Noted()
    ids = [UUID(int=number) for number in range(1, 5)]
    items: list[Any] = [(found, 7) for found in ids] if queue == 0 else [*ids]
    note = cast(Any, (kept.pull, kept.task)[queue])
    first, second, third, fourth = items

    def back(found: list[Any]) -> None:
        kept.back(*((found, []) if queue == 0 else ([], found)))

    for item in (third, first, second):
        note(item)
    taken = kept.take()[queue]
    assert taken == [third, first, second]  # in the order they were noted
    note(fourth)
    note(third)
    back(taken)
    assert kept.take()[queue] == [second, fourth, third]
    back(taken)
    note(third)
    note(fourth)
    assert kept.take()[queue] == [second, third, fourth]


class _Overtaken:
    """A lock whose first taker is overtaken: `meanwhile` runs whole, under the same lock, before it gets the lock."""

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        self._lock = threading.Lock()
        self._meanwhile = [meanwhile]

    def __enter__(self) -> None:
        while self._meanwhile:
            self._meanwhile.pop()()
        self._lock.acquire()

    def __exit__(self, *_raised: object) -> None:
        self._lock.release()


@pytest.mark.parametrize("queue", [0, 1], ids=["pull requests", "tasks"])
def test_a_note_made_while_others_are_put_back_is_not_lost(queue: int) -> None:
    """Review 2 of #4822: a pass puts its notes back between the begin of a new note and its lock. Red before: the new
    note went into the dictionary `back` had just replaced, and its task waited for the sweep."""
    kept = noted.Noted()
    ids = [UUID(int=number) for number in (1, 2)]
    items: list[Any] = [(found, 7) for found in ids] if queue == 0 else [*ids]
    note = cast(Any, (kept.pull, kept.task)[queue])
    older, newer = items
    note(older)
    taken = kept.take()
    kept._lock = cast(Any, _Overtaken(lambda: kept.back(*taken)))
    assert note(newer)  # still the first note since the pass: it wakes the job
    assert kept.take()[queue] == [older, newer]


def test_every_task_of_a_pass_is_decided_at_its_own_time(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: one time for the whole pass, also for the task decided a minute after its begin."""
    began = base._now(ops)
    for _ in range(2):
        _task_id, session = base._on(ops)
        base._session(ops, session, "idle")
    steps, calls = _steps(monkeypatch), iter(range(1000))
    context = _context(ops, began)
    context.clock = lambda: began + timedelta(seconds=next(calls))
    jobs.sweep(context)
    assert len(steps) == 2
    assert steps[0][1] < steps[1][1]


def _statements(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The text of every statement from now on."""
    found: list[str] = []
    plain = psycopg.Cursor.execute

    def execute(self: Any, query: Any, *args: Any, **named: Any) -> Any:
        found.append(str(query))
        return plain(self, query, *args, **named)

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    return found


def test_the_statements_of_a_pass_do_not_grow_with_the_closed_pull_requests(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: one statement per closed pull request in every pass."""
    now = base._now(ops)
    task, _session, repo = _task(ops, 8)
    base._sweep(ops, now)
    found = _statements(monkeypatch)

    def closed(first: int, last: int) -> int:
        """The statements of a pass once the older pull requests `first` to `last` are closed and decided so."""
        ops.desk.execute(
            "UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s AND number BETWEEN %s AND %s",
            repo,
            first,
            last,
        )
        base._sweep(ops, now + timedelta(seconds=1))
        found.clear()
        base._sweep(ops, now + timedelta(seconds=2))
        states = [machine.State.of(value) for value in base._driver(ops, task)[store.OTHERS].values()]
        assert sum(state.step == "closed" for state in states) == last - base.NUMBER + 1
        return sum(statement in (store._STATES, store._ONE) for statement in found)

    assert closed(base.NUMBER, base.NUMBER) == 1
    assert closed(base.NUMBER + 1, base.NUMBER + 6) == 1


@pytest.mark.parametrize(("days", "carried", "whole"), [(6, False, True), (8, False, False), (8, True, True)])
def test_of_a_pull_request_closed_long_ago_only_the_marker_stays(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, days: int, carried: bool, whole: bool
) -> None:
    """One closed for longer than `store.CLOSED_KEPT` is read no more and keeps its marker alone; one whose reviews the
    hub carried over keeps its state, because its merged head counts them. Red before: every closed one was read for
    ever."""
    now = base._now(ops)
    task, _session, repo = _task(ops, 2)
    base._sweep(ops, now)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s AND number = %s", repo, base.NUMBER)
    at = store.in_ms(now - timedelta(days=days))
    carry = (machine.Carry(1, "carried", "a" * 40, 301, at, "tree", "1" * 40),) if carried else ()
    ended = machine.State(
        step="closed", repo=base.REPO, number=base.NUMBER, head=base.HEAD, since=at, closed_head=True, carry=carry
    )
    key = store.key_of(base.REPO, base.NUMBER)
    driver = {**base._driver(ops, task), store.OTHERS: {key: ended.json(now)}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(driver), task)
    found = _statements(monkeypatch)
    base._sweep(ops, now)
    marker = machine.State(step="closed", repo=base.REPO, number=base.NUMBER, head=base.HEAD, since=at)
    assert machine.State.of(base._driver(ops, task)[store.OTHERS][key]) == (ended if whole else marker)
    assert (store._STATES in found) == (days < store.CLOSED_KEPT.days)


def test_the_facts_of_the_task_are_read_once_per_step(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: once per pull request, and the newest main session once more for the step itself."""
    now = base._now(ops)
    _task(ops, 3)
    reads: Counter[str] = Counter()

    def counted(name: str) -> None:
        plain = getattr(store, name)

        def read(*args: Any) -> Any:
            reads[name] += 1
            return plain(*args)

        monkeypatch.setattr(store, name, read)

    for name in ("newest_main", "helpers_of", "operating"):
        counted(name)
    base._sweep(ops, now)
    assert reads == {"newest_main": 1, "helpers_of": 1, "operating": 1}


def test_a_step_takes_no_lock_while_no_start_is_due_and_writes_its_rows_together(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the wake took the task's row, and with it the global audit lock, before it read whether a start is
    due at all, and every audit row was appended on its own."""
    now = base._now(ops)
    task, _session, _repo = _task(ops, 3)
    locked: list[Any] = []
    written: list[int] = []
    plain_free, plain_append = watch._task_free, append_audits

    def free(*args: Any, **named: Any) -> Any:
        locked.append(args[1])
        return plain_free(*args, **named)

    def append(connection: Any, rows: Any) -> Any:
        written.append(len(rows))
        return plain_append(connection, rows)

    monkeypatch.setattr(watch, "_task_free", free)
    monkeypatch.setattr(store, "append_audits", append)
    base._sweep(ops, now)
    assert base._state(ops, task).order is not None  # each of the three waits for its delivery beside a resting session
    assert (locked, written) == ([], [3])


def test_a_pass_records_its_time_its_tasks_and_its_pull_requests(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    now = base._now(ops)
    clock = iter([100.0, 161.0])
    monkeypatch.setattr(jobs, "_monotonic", lambda: next(clock))
    caplog.set_level("INFO", logger="agent_hub.coordinator")
    _task(ops, 3)
    base._sweep(ops, now)
    lines = passes.PASSES.lines()
    for line in (
        '_seconds_bucket{job="coordinator.sweep",le="60.0"} 0',
        '_seconds_bucket{job="coordinator.sweep",le="120.0"} 1',
        '_seconds_sum{job="coordinator.sweep"} 61.0',
        '_seconds_count{job="coordinator.step"} 0',
        '_tasks_total{job="coordinator.sweep"} 1',
        '_pulls_total{job="coordinator.sweep"} 3',
        '_pulls_total{job="coordinator.step"} 0',
    ):
        assert f"agent_hub_coordinator_pass{line}" in lines
    assert "coordinator.sweep pass seconds=61.000 tasks=1 pulls=3" in caplog.text


def test_a_pass_without_a_task_is_not_counted() -> None:
    figures = passes.Passes()
    figures.ended(passes.SWEEP, 1.0, tried=0, tasks=0, pulls=0)
    assert f'{passes.SECONDS_NAME}_count{{job="{passes.SWEEP}"}} 0' in figures.lines()
