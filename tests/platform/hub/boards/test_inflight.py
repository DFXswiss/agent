"""U-HUB-boards (ADR-906 section 3, "The rank"; work package WM-05): moves and spreads beside creates that have taken
their rank and not committed yet.

The rule: every head (`agent_hub.boards.rank.head` of any value) is a fixed boundary no move
and no spread crosses. A moved task takes a rank right after its lower neighbour and below the next rank of that form
above it (`agent_hub.boards.rank.limit`); a spread re-ranks only moved tasks strictly between two neighbouring ranks of
that form. So a new task - committed or still in flight - stands after every task that stood before it when it took
its value, and a move "to the end" (after the last task the mover sees) stands before a create that commits later.

Each case holds an insert open in a transaction (the previous hub code's insert, ranked by the trigger) and starts the
move through the route in a thread. The insert holds the global audit lock (the trigger `task_core_pull_titles`), which
a move takes after the lock of the ranks and before its rows and its gap (`agent_hub.boards.ranks`, module docstring):
the move is seen waiting for that lock, then the insert commits and the move reads its gap after it (`_beside`). The
model test interleaves random moves with creates, some held open, and compares the final order with a model of the
rule."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial
from typing import Any

import pytest

from agent_hub.boards import rank
from tests.platform.hub.boards.support import capture, move, order, rank_many, rank_of
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

INSERT = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task WHERE id = %s"
    " RETURNING rank"
)
FUTURE = 3_000_000_000_000_000  # microseconds since 1970: in the year 2065, ahead of the database's clock


class Held:
    """An insert of a task, ranked by the trigger, in a transaction that is not committed yet."""

    def __init__(self, desk: Desk, stack: ExitStack, template: str) -> None:
        self.stack = stack
        self.connection = stack.enter_context(desk.hub.pool.connection())
        self.transaction = stack.enter_context(self.connection.transaction())
        self.task = new_id()
        found = self.connection.execute(INSERT, (self.task, template)).fetchone()
        assert found is not None
        self.rank = str(found[0])

    def commit(self) -> None:
        """Commit the insert (its stack closed; closing it again changes nothing)."""
        self.stack.close()


def _waiting(desk: Desk) -> bool:
    """Whether a session waits for an advisory lock (the move, for the audit lock the insert holds)."""
    found = desk.rows(
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
    )
    return int(found[0][0]) > 0


def _beside(desk: Desk, held: Held, request: Callable[[], Any]) -> Any:
    """`request` (a move through the route) in a thread while `held` is in flight: it is seen waiting for the global
    audit lock the insert holds, then the insert commits and the move goes on; the move's answer. A move never runs
    while a create holds its rank uncommitted - both take the audit lock - so it reads the committed create."""
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = request()
        except BaseException as error:
            out["error"] = error

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 10
    while not _waiting(desk):
        assert time.monotonic() < deadline, "the move never waited for the audit lock of the insert"
        time.sleep(0.02)
    held.commit()
    thread.join(30)
    assert not thread.is_alive(), "the move did not end after the insert committed"
    if "error" in out:
        raise out["error"]
    return out["result"]


def _ordered(desk: Desk) -> list[str]:
    return [str(row[0]) for row in desk.rows("SELECT id FROM hub.task WHERE org_id = %s ORDER BY rank", desk.org)]


def _ok(answer: Any) -> None:
    assert answer.status_code == 200, answer.text


def test_a_move_to_the_end_stands_before_a_create_in_flight(desk: Desk) -> None:
    first, last = capture(desk), capture(desk)
    with ExitStack() as stack:
        held = Held(desk, stack, last)
        _ok(_beside(desk, held, lambda: move(desk, first, after=last)))
        assert rank_of(desk, first) < held.rank
    assert _ordered(desk) == [last, first, held.task]


def test_a_move_after_a_moved_last_task_stands_before_a_create_in_flight(desk: Desk) -> None:
    """The first reproduction of the review: t1 moved to the end, a create in flight, X moved after t1."""
    t1, t2, x = capture(desk), capture(desk), capture(desk)
    _ok(move(desk, t1, after=x))
    with ExitStack() as stack:
        held = Held(desk, stack, t1)
        _ok(_beside(desk, held, lambda: move(desk, x, after=t1)))
        assert rank_of(desk, x) < held.rank
    assert _ordered(desk) == [t2, t1, x, held.task]


def test_a_move_of_many_to_the_end_stands_before_a_create_in_flight(desk: Desk) -> None:
    one, two, three = capture(desk), capture(desk), capture(desk)
    with ExitStack() as stack:
        held = Held(desk, stack, three)
        _ok(_beside(desk, held, lambda: rank_many(desk, [one, two], after=three)))
    assert _ordered(desk) == [three, one, two, held.task]


def test_a_spread_of_the_tail_stays_before_a_create_in_flight(desk: Desk) -> None:
    """The second reproduction of the review: tasks packed at the end so that a move into their gap needs a spread; a
    create in flight, which the move waits for; the spread re-ranks only tasks below the next rank of a new task's
    form, so the create stands after all of them."""
    lower = capture(desk)
    base = capture(desk)
    packed = [capture(desk) for _ in range(6)]
    mover, upper = capture(desk), capture(desk)
    head = rank_of(desk, base)
    with desk.hub.pool.connection() as connection, connection.transaction():
        for index, task in enumerate(packed, 1):  # ranks of 40 characters next to each other: no midpoint fits
            connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (head + "x" * 28 + str(index), task))
    assert _ordered(desk)[-9:] == [base, *packed, mover, upper]
    fixed = {task: rank_of(desk, task) for task in (lower, base, upper)}
    with ExitStack() as stack:
        held = Held(desk, stack, base)
        # between two neighbours 40 characters long: a spread
        _ok(_beside(desk, held, lambda: move(desk, mover, before=packed[1])))
        assert all(rank_of(desk, task) < held.rank for task in packed)
    assert len(rank_of(desk, mover)) <= rank.MAX
    assert _ordered(desk)[-1] == held.task
    assert order(desk, [base, *packed, mover]) == [base, packed[0], mover, *packed[1:]]
    # the spread stayed inside the band of its gap: no task holding a rank of a new task's form was re-ranked
    assert {task: rank_of(desk, task) for task in fixed} == fixed


def test_a_spread_packed_against_the_next_head_shifts_down_below_a_create_in_flight(desk: Desk) -> None:
    """The tail packed right below the next head, which a create in flight holds: a move to the end finds no room
    above, so the spread shifts the tail down; the create stands after every task. (The base's head is written ahead
    of the clock, so the create takes the very next value.)"""
    base = capture(desk)
    packed = [capture(desk) for _ in range(6)]
    mover = capture(desk)
    texts = [rank.text(rank.value(rank.head(FUTURE + 1)) - index) for index in range(len(packed), 0, -1)]
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (rank.head(FUTURE), base))
        for task, text in zip(packed, texts, strict=True):
            connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (text, task))
        connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (rank.head(10**6), mover))
    with ExitStack() as stack:
        held = Held(desk, stack, base)
        assert held.rank == rank.head(FUTURE + 1)
        _ok(_beside(desk, held, lambda: move(desk, mover, after=packed[-1])))
        assert rank_of(desk, mover) < held.rank
        assert [rank.value(rank_of(desk, task)) for task in packed] == [rank.value(text) - rank.SHIFT for text in texts]
    assert _ordered(desk)[-9:] == [base, *packed, mover, held.task]


# --------------------------------------------------------------------------------------------------- the model


class Model:
    """The rule as a model: bands keyed by the value of the head of their lower boundary (-1 before the first),
    each the list of its tasks in order - a created task opens the band of its value, a moved task joins its lower
    neighbour's band right after it; the order is the bands by key, each in its list."""

    def __init__(self) -> None:
        self.bands: dict[int, list[str]] = {}
        self.visible: set[str] = set()

    def created(self, task: str, value: str, *, visible: bool) -> None:
        number = rank.number(value)
        assert number is not None
        self.bands.setdefault(number, []).insert(0, task)
        if visible:
            self.visible.add(task)

    def order(self, *, seen: bool = True) -> list[str]:
        found = [task for key in sorted(self.bands) for task in self.bands[key]]
        return [task for task in found if task in self.visible] if seen else found

    def _band(self, task: str) -> int:
        return next(key for key, tasks in self.bands.items() if task in tasks)

    def moved(self, tasks: list[str], anchor: str, *, after: bool) -> None:
        seen = [task for task in self.order() if task not in tasks]
        at = seen.index(anchor)
        lower = anchor if after else (seen[at - 1] if at > 0 else None)
        upper = (seen[at + 1] if at + 1 < len(seen) else None) if after else anchor
        now = self.order()
        if all(task in now for task in tasks):
            places = [now.index(task) for task in tasks]
            start = now.index(lower) + 1 if lower is not None else 0
            end = now.index(upper) if upper is not None else len(now)
            if places == sorted(places) and all(start <= place < end for place in places):
                return  # already there in that order: a repetition changes nothing
        for task in tasks:
            self.bands[self._band(task)].remove(task)
        key = self._band(lower) if lower is not None else -1
        band = self.bands.setdefault(key, [])
        index = band.index(lower) + 1 if lower is not None else 0
        band[index:index] = tasks


def _moved(desk: Desk, model: Model, held: list[tuple[Held, ExitStack]], request: Callable[[], Any]) -> Any:
    """A move of the model test, beside the insert in flight when there is one (`_beside`: the move waits for it, so it
    commits first and the model sees it before the move), else at once; the move's answer."""
    if not held:
        return request()
    one, _stack = held.pop()
    answer = _beside(desk, one, request)
    model.visible.add(one.task)
    return answer


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_moves_beside_creates_in_flight_follow_the_model(desk: Desk, seed: int) -> None:
    chooser = random.Random(seed)
    model = Model()
    tasks = [capture(desk) for _ in range(4)]
    for task in tasks:
        model.created(task, rank_of(desk, task), visible=True)
    with ExitStack() as outer:
        held: list[tuple[Held, ExitStack]] = []
        for _step in range(60):
            kind = chooser.random()
            seen = model.order()
            # one insert in flight at a time, and no create beside it: a second insert of the organization waits for
            # the first one's row of the task counter until it commits (as on develop)
            if kind < 0.2 and not held:
                task = capture(desk)
                model.created(task, rank_of(desk, task), visible=True)
            elif kind < 0.35 and not held:
                stack = outer.enter_context(ExitStack())
                one = Held(desk, stack, seen[0])
                model.created(one.task, one.rank, visible=False)
                held.append((one, stack))
            elif kind < 0.45 and held:
                one, stack = held.pop(chooser.randrange(len(held)))
                stack.close()
                model.visible.add(one.task)
            elif kind < 0.6 and len(seen) > 3:
                anchor = chooser.choice(seen)
                moved = chooser.sample([task for task in seen if task != anchor], 2)
                after = chooser.random() < 0.5
                many = (
                    partial(rank_many, desk, moved, after=anchor)
                    if after
                    else partial(rank_many, desk, moved, before=anchor)
                )
                _ok(_moved(desk, model, held, many))
                model.moved(moved, anchor, after=after)
            else:
                task, anchor = chooser.sample(seen, 2)
                after = chooser.random() < 0.5
                one_move = partial(move, desk, task, after=anchor) if after else partial(move, desk, task, before=anchor)
                _ok(_moved(desk, model, held, one_move))
                model.moved([task], anchor, after=after)
            assert [task for task in _ordered(desk) if task in model.visible] == model.order()
        for one, stack in held:
            stack.close()
            model.visible.add(one.task)
    assert _ordered(desk) == model.order(seen=False)
