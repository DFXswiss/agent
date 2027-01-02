"""The steps of a job that waits for no lock longer than a moment (`agent_hub.jobs.turns`, ADR-4716 section 7), on a
real PostgreSQL. The jobs that use them are tested in their areas."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK, AuditHeld
from agent_hub.audit.turns import Line
from agent_hub.jobs import turns
from agent_hub.jobs.turns import (
    AGAIN_MAX_S,
    AGAIN_S,
    HOLDING_MS,
    PASS_WAIT_MS,
    PLACES_MS,
    REFUSALS,
    WAITS_MS,
    Turns,
    bound,
)
from tests.platform.hub.held_lock import TAKE, brief, held

KEY = 4_716_000_001
HOLDS = (
    "SELECT count(*) FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted AND pid = pg_backend_pid()"
    " AND classid = 0 AND objid = %s"
)


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The waits after which a job was asked to run again."""
    waits: list[float] = []

    def wake(_name: str, after: float = 0.0) -> bool:
        waits.append(after)
        return True

    monkeypatch.setattr(turns, "wake", wake)
    return waits


def one_pass(found: Turns[int], due: list[int], refused: set[int]) -> list[tuple[int, int]]:
    """One pass over `due` whose steps `refused` meet a held lock; each step with the bound of its waits."""
    seen: list[tuple[int, int]] = []
    with found.round() as pass_:
        for key in pass_.turns(due):
            with pass_.step(key) as wait_ms:
                seen.append((key, wait_ms))
                if key in refused:
                    raise AuditHeld
    return seen


def test_a_step_waits_for_a_lock_only_for_its_bound(hub_pool: Any) -> None:
    def step(connection: Any) -> None:
        with connection.transaction():
            bound(connection, 50)
            connection.execute(TAKE, (KEY,))

    with held(hub_pool, KEY), hub_pool.connection() as connection:
        with pytest.raises(psycopg.errors.LockNotAvailable):
            brief(lambda: step(connection))
        # the bound ends with its transaction: the connection goes back to the pool without one
        assert connection.execute("SHOW lock_timeout").fetchone() == ("0",)


def test_a_pass_ends_after_its_refusals_and_what_is_left_comes_first(woken: list[float]) -> None:
    """The refused steps first and in the order of their refusal, then those the pass did not reach, then the new
    ones; each refusal lengthens the wait of that step's next try."""
    found: Turns[int] = Turns("test.turns")
    assert one_pass(found, [1, 2, 3, 4, 5], {1, 2, 3, 4, 5}) == [(key, WAITS_MS[0]) for key in (1, 2, 3)]
    assert REFUSALS == 3
    assert found.left() == {1: 1, 2: 1, 3: 1, 4: 0, 5: 0}
    seen = one_pass(found, [0, 1, 2, 3, 4, 5], {1})
    assert seen == [(1, WAITS_MS[1]), (2, WAITS_MS[1]), (3, WAITS_MS[1]), (4, WAITS_MS[0]), (5, WAITS_MS[0]), (0, 80)]
    assert found.left() == {1: 2}
    for tries in range(2, 9):
        assert one_pass(found, [1], {1}) == [(1, WAITS_MS[min(tries, len(WAITS_MS) - 1)])]
    assert one_pass(found, [1], set())[0][0] == 1
    assert found.left() == {}


def test_a_step_with_a_bound_of_its_own_keeps_it_however_often_it_is_refused(
    woken: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusals still count, so the step waits by them as soon as the bound no longer holds for it. Until then it
    asks for no place in the line of the device calls."""
    places: list[int] = []

    @contextmanager
    def in_line(wait_ms: int) -> Iterator[None]:
        places.append(wait_ms)
        yield

    monkeypatch.setattr(turns, "in_line", in_line)
    found: Turns[int] = Turns("test.turns")
    waits = []
    for _ in range(6):
        with found.round() as pass_, pass_.step(1, most_ms=HOLDING_MS) as wait_ms:
            waits.append(wait_ms)
            raise AuditHeld
    assert waits == [80, 80, 160, 320, 320, 320]
    assert places == [0] * 6
    assert found.left() == {1: 6}
    assert one_pass(found, [1], set()) == [(1, WAITS_MS[-1])]
    assert places[-1] == PLACES_MS[6]


def test_long_waits_end_a_pass_before_its_third_refusal(woken: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    """Steps that were refused often also wait for a place in the line, so fewer of them fit into a pass: it ends once
    their waits reach `PASS_WAIT_MS` together."""
    now = [0.0]
    places: list[int] = []

    @contextmanager
    def in_line(wait_ms: int) -> Iterator[None]:
        places.append(wait_ms)
        now[0] += wait_ms / 1000  # no place comes in that time
        yield

    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    monkeypatch.setattr(turns, "in_line", in_line)
    found: Turns[int] = Turns("test.turns")
    due, sizes = [1, 2, 3], []
    for _ in range(12):
        places.clear()
        waits = [wait_ms for _key, wait_ms in one_pass(found, due, set(due))]
        longest = [max(wait, place) for wait, place in zip(waits, places, strict=True)]
        assert sum(longest[:-1]) < PASS_WAIT_MS
        assert len(waits) == REFUSALS or sum(longest) >= PASS_WAIT_MS
        sizes.append(len(waits))
    assert sizes[:4] == [3, 3, 3, 3]
    assert sizes[4] == 2  # 640 ms each for a place
    assert sizes[-1] == 1
    assert set(found.left()) == set(due)


def test_no_statement_of_a_step_waits_as_long_as_a_request_may_take() -> None:
    """ADR-4525: whatever is longer is waited for in the line, before the transaction and without a lock request."""
    assert max(WAITS_MS) < 500
    assert max(WAITS_MS) > HOLDING_MS
    assert len(PLACES_MS) > len(WAITS_MS)


def test_a_step_refused_often_runs_with_a_place_and_without_one_when_none_comes(
    woken: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    line = Line(1)
    monkeypatch.setattr(turns, "LINE", line)
    monkeypatch.setattr(turns, "PLACES_MS", (0, 20))
    found: Turns[int] = Turns("test.turns")
    busy: list[int] = []

    def look(fail: bool) -> None:
        with found.round() as pass_, pass_.step(1):
            busy.append(line._busy)
            if fail:
                raise AuditHeld

    look(fail=True)
    look(fail=True)
    with line.within(0):  # another writer has the only place
        look(fail=True)
    assert line._busy == 0
    look(fail=False)
    assert busy == [0, 1, 1, 1]
    assert (found.left(), line._busy) == ({}, 0)


def test_only_the_audit_lock_is_waited_for_long_and_first(hub_pool: Any) -> None:
    """A step refused several times takes the global audit lock before every other lock; its later waits are short
    again, so it holds no row for long while it waits."""
    timeout = "SHOW lock_timeout"
    with hub_pool.connection() as connection:
        with connection.transaction():
            bound(connection, HOLDING_MS)
            assert connection.execute(timeout).fetchone() == (f"{HOLDING_MS}ms",)
            assert connection.execute(HOLDS, (AUDIT_LOCK,)).fetchone() == (0,)
        with connection.transaction():
            bound(connection, WAITS_MS[-1])
            assert connection.execute(timeout).fetchone() == (f"{HOLDING_MS}ms",)
            assert connection.execute(HOLDS, (AUDIT_LOCK,)).fetchone() == (1,)


def test_the_job_runs_again_soon_while_steps_are_left(woken: list[float]) -> None:
    """The pause doubles with each pass in a row that left a step over, up to a bound, and begins anew after a whole
    pass, which asks for none."""
    found: Turns[int] = Turns("test.turns")
    for _ in range(5):
        one_pass(found, [1], {1})
    assert woken == [AGAIN_S, 2.0, 4.0, AGAIN_MAX_S, AGAIN_MAX_S]
    one_pass(found, [1], set())
    assert len(woken) == 5
    one_pass(found, [1], {1})
    assert woken[-1] == AGAIN_S
    found.clear()
    assert found.left() == {}
    one_pass(found, [1], {1})
    assert woken[-1] == AGAIN_S


def test_a_pass_that_finished_a_step_is_followed_soon(woken: list[float]) -> None:
    """Only passes that finish nothing are put off longer and longer: a job that gets on keeps its short pause."""
    found: Turns[int] = Turns("test.turns")
    for _ in range(3):
        one_pass(found, [1, 2], {1, 2})
    for _ in range(2):
        one_pass(found, [1, 2], {1})
    assert woken == [AGAIN_S, 2.0, 4.0, AGAIN_S, AGAIN_S]
    one_pass(found, [1, 2], {1, 2})
    assert woken[-1] == 2.0


def test_a_step_that_got_its_lock_late_counts_towards_the_end_of_its_pass(
    woken: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Steps refused before take their time also when they get the lock: a pass begins no further one after
    `PASS_WAIT_MS` of them, while steps at the first wait run to the end of the pass."""
    now = [0.0]
    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    found: Turns[int] = Turns("test.turns")

    def slow_pass(due: list[int]) -> list[int]:
        with found.round() as pass_:
            for key in pass_.turns(due):
                with pass_.step(key):
                    now[0] += 0.6
        return [key for key in due if key not in found.left()]

    for _ in range(2):  # the first two tries wait the same short time
        one_pass(found, [1, 2, 3], {1, 2, 3})
    assert slow_pass([1, 2, 3]) == [1, 2]
    assert (found.left(), woken) == ({3: 2}, [AGAIN_S, 2.0, AGAIN_S])
    assert slow_pass([3, 4, 5, 6]) == [3, 4, 5, 6]
    assert len(woken) == 3


def test_a_step_of_several_transactions_stops_between_two_of_them(
    woken: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its parts together end the pass like steps do; it keeps its place and its wait, and nothing counts as refused.
    At the first wait it runs to its end."""
    now = [0.0]
    monkeypatch.setattr(turns, "monotonic", lambda: now[0])
    found: Turns[int] = Turns("test.turns")

    def parts() -> tuple[int, int]:
        count = 0
        with found.round() as pass_:
            for key in pass_.turns([1]):
                with pass_.step(key):
                    for _ in range(5):
                        if count:
                            pass_.pause()
                        now[0] += 0.6
                        count += 1
        return count, pass_.refusals

    assert parts() == (5, 0)
    for _ in range(2):
        one_pass(found, [1], {1})
    assert parts() == (2, 0)
    assert (found.left(), woken) == ({1: 2}, [AGAIN_S, 2.0, AGAIN_S])


def test_a_repeated_step_keeps_its_longer_wait_until_no_work_is_left(woken: list[float]) -> None:
    found: Turns[int] = Turns("test.turns")
    for _ in range(3):
        one_pass(found, [1], {1})
    waits = []
    with found.round() as pass_:
        for _ in range(2):
            with pass_.step(1, repeats=True) as wait_ms:
                waits.append(wait_ms)
        assert found.left() == {1: 3}
        pass_.done(1)
        with pass_.step(1, repeats=True) as wait_ms:
            waits.append(wait_ms)
    assert waits == [WAITS_MS[3], WAITS_MS[3], WAITS_MS[0]]
    assert (found.left(), len(woken)) == ({}, 3)


def test_a_step_that_is_no_longer_due_loses_its_place_unless_the_keys_are_a_part(woken: list[float]) -> None:
    found: Turns[int] = Turns("test.turns")
    one_pass(found, [1, 2], {1, 2})
    with found.round() as pass_:
        assert list(pass_.turns([2, 3], whole=False)) == [2, 3]
    assert found.left() == {1: 1, 2: 1}
    assert [key for key, _wait in one_pass(found, [2, 3], set())] == [2, 3]
    assert found.left() == {}


def test_another_failure_of_a_step_is_raised_and_keeps_the_places(woken: list[float]) -> None:
    """The job's next pass finds what is due; the steps refused before the failure run again soon all the same."""
    found: Turns[int] = Turns("test.turns")

    def failing() -> None:
        with found.round() as pass_:
            for key in pass_.turns([1, 2]):
                with pass_.step(key):
                    raise AuditHeld if key == 1 else RuntimeError("another failure")

    with pytest.raises(RuntimeError):
        failing()
    assert found.left() == {1: 1}
    assert woken == [AGAIN_S]


def test_the_places_are_bounded(woken: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(turns, "KEPT_MAX", 2)
    found: Turns[int] = Turns("test.turns")
    one_pass(found, [1, 2, 3, 4], {1, 2, 3, 4})
    assert found.left() == {1: 1, 2: 1}
    monkeypatch.setattr(turns, "KEPT_MAX", 3)
    one_pass(found, [1, 2, 3, 4, 5, 6], {1, 2, 3, 4, 5, 6})
    assert len(found.left()) == 3


def test_no_step_starves_while_a_lock_is_hardly_ever_free(hub_pool: Any, woken: list[float]) -> None:
    """Another writer takes the lock again right after each commit and holds it for 150 ms, longer than the first
    waits: every step gets its turn all the same, since a longer wait outlasts the hold and PostgreSQL grants a lock in
    the order of the waits."""
    ended = threading.Event()

    def busy() -> None:
        with hub_pool.connection() as connection:
            while not ended.is_set():
                with connection.transaction():
                    connection.execute(TAKE, (KEY,))
                    time.sleep(0.15)

    other = threading.Thread(target=busy, daemon=True)
    other.start()
    found: Turns[int] = Turns("test.turns")
    due = set(range(8))
    passes = 0
    try:
        while due:
            passes += 1
            assert passes <= 40, f"steps {sorted(due)} starve"
            with hub_pool.connection() as connection, found.round() as pass_:
                for key in pass_.turns(sorted(due)):
                    with pass_.step(key) as wait_ms:
                        with connection.transaction():
                            bound(connection, wait_ms)
                            connection.execute(TAKE, (KEY,))
                        due.discard(key)
    finally:
        ended.set()
        other.join(10)
    assert found.left() == {}
