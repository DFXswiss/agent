"""The steps of a job that waits for no lock longer than a moment (`agent_hub.jobs.turns`, ADR-4716 section 7), on a
real PostgreSQL. The jobs that use them are tested in their areas."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AuditHeld
from agent_hub.jobs import turns
from agent_hub.jobs.turns import AGAIN_MAX_S, AGAIN_S, REFUSALS, WAITS_MS, Turns, bound
from tests.platform.hub.held_lock import brief, held

KEY = 4_716_000_001
TAKE = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"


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
    for tries in range(2, 6):
        assert one_pass(found, [1], {1}) == [(1, WAITS_MS[min(tries, len(WAITS_MS) - 1)])]
    assert one_pass(found, [1], set())[0][0] == 1
    assert found.left() == {}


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
