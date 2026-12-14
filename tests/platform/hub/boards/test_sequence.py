"""U-HUB-boards (ADR-906 section 3, "The rank"; work package WM-05): the sequence of new ranks stays above every rank of
a new task's form that is stored, whoever writes it - a restore (`tests/platform/hub/backup/test_roundtrip.py`), a
statement with an explicit rank on insert or on update -, so the next create is answered 200 and stands after it; and a
rank a concurrent writer took first is `409 conflict` (`rank`), never a failure."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub.boards import rank, ranks
from agent_hub.errors import HubError
from tests.platform.hub.boards.support import capture, rank_of, refusal
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

VALUES = [
    "0000000i",
    "0000100i",
    "zzzzzzzi",
    "zzzzzzzz0000000i",
    "z" * 39 + "i",
    "",
    "0000100",
    "0000100r",
    "0000100s",
    "zzzzzzzy0000000i",
    "0000100ii",
    "ABCDEFGi",
    "0000_00i",
]


def create(desk: Desk) -> Any:
    """`POST /v1/tasks` of a task without a topic: the answer."""
    task, by = new_id(), desk.scene.writer
    events = [desk.scene.wg_event(by, "task.meta", task=task, scope_id=desk.wg, wg=desk.wg)]
    return by.browser.post("/v1/tasks", json={"task_id": task, "wg_id": desk.wg, "events": events})


def test_the_sql_twin_of_the_number_of_a_rank(desk: Desk) -> None:
    for value in VALUES:
        assert desk.rows("SELECT hub.rank_value(%s)", value) == [(rank.number(value),)], value
    assert desk.rows("SELECT hub.rank_value(NULL)") == [(None,)]


def _explicit(desk: Desk, value: str, *, update: bool) -> str:
    """A task with the explicit rank `value`: inserted with it, or updated to it."""
    template = capture(desk)
    with desk.hub.pool.connection() as connection, connection.transaction():
        if update:
            connection.execute("UPDATE hub.task SET rank = %s WHERE id = %s", (value, template))
            return template
        task = new_id()
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, rank)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, %s FROM hub.task"
            " WHERE id = %s",
            (task, value, template),
        )
    return task


@pytest.mark.parametrize("update", [False, True])
def test_a_create_after_an_explicit_high_rank_stands_after_it(desk: Desk, update: bool) -> None:
    high = rank.inserted(3 * rank.HEADS + 1234)
    written = _explicit(desk, high, update=update)
    answer = create(desk)
    assert answer.status_code == 200, answer.text
    task = answer.json()["task"]["task_id"]
    assert rank_of(desk, task) > rank_of(desk, written) == high
    assert rank_of(desk, task) == rank.inserted(3 * rank.HEADS + 1234 + rank.INSERT_STEP)


@switched_off
def test_switched_off_a_create_after_an_explicit_high_rank_stands_after_it(desk: Desk) -> None:
    high = rank.inserted(2 * rank.HEADS)
    written = _explicit(desk, high, update=False)
    created = capture(desk)
    assert rank_of(desk, created) > rank_of(desk, written)


def test_an_explicit_low_rank_leaves_the_sequence_alone(desk: Desk) -> None:
    first = capture(desk)
    _explicit(desk, rank.inserted(1), update=False)
    _explicit(desk, "0000000s", update=True)  # no rank of a new task's form: nothing to do
    later = capture(desk)
    start = rank.number(rank_of(desk, first))
    assert start is not None
    assert rank.number(rank_of(desk, later)) == start + 3 * rank.INSERT_STEP


def test_a_rank_taken_first_by_another_writer_is_a_conflict(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The sequence set back below a stored rank (as no writer of the hub does): the create that draws that value is
    `409 conflict` (`rank`) and stores nothing; the next one draws the following value and is created."""
    taken = capture(desk)
    value = rank.number(rank_of(desk, taken))
    owner.execute("SELECT setval('hub.task_rank_seq', %s, false)", (value,))
    before = desk.rows("SELECT count(*) FROM hub.task")
    assert refusal(create(desk)) == (409, "conflict", {"reason": "rank"})
    assert desk.rows("SELECT count(*) FROM hub.task") == before
    answer = create(desk)
    assert answer.status_code == 200, answer.text


class _Unique(psycopg.errors.UniqueViolation):
    def __init__(self, constraint: str) -> None:
        super().__init__("duplicate")
        self.constraint = constraint

    @property
    def diag(self) -> Any:
        return SimpleNamespace(constraint_name=self.constraint)


def test_a_duplicate_rank_of_a_move_is_a_conflict_and_another_duplicate_stays() -> None:
    with pytest.raises(HubError) as refused, ranks.concurrent():
        raise _Unique(ranks.UNIQUE)
    assert (refused.value.code, refused.value.detail) == ("conflict", {"reason": "rank"})
    with pytest.raises(psycopg.errors.UniqueViolation), ranks.concurrent():
        raise _Unique("task_pkey")
    with pytest.raises(psycopg.errors.UniqueViolation), ranks.inserting():
        raise _Unique("task_pkey")
