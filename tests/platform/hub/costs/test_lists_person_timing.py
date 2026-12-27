"""U-HUB-costs-lists (timing, rule E-87, ADR-1191): the costs of a person responsible for every task, and for just below
half of them, within 100 ms at the volume of `lists_volume.py`. Split from `test_lists_timing.py` so each file stays
within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`). Marked `timing`: CI runs it without
coverage tracing."""

from __future__ import annotations

from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.costs import read
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.lists_volume import (
    PERSON,
    VOLUME_TASKS,
    WHOLE,
    _choices,
    _slowest,
    ai,
    many,
)
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.quiet import quiet

__all__ = ["ai", "many"]


@pytest.fixture
def one_for_all(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with `PERSON` responsible for every task."""
    with statement_budget.fixture_setup("one_for_all"):
        owner.execute("UPDATE hub.task SET assignee_id = %s", (PERSON,))
    quiet(migrated_db, "hub.task")
    return many


HALF = 45
"""The per cent of the tasks `PERSON` has in `one_for_half`: just below half, where the fewer tasks are the most."""


@pytest.fixture
def one_for_half(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with `PERSON` responsible for `HALF` per cent of the tasks and a second person for the others."""
    second = PERSON[:-1] + "2"
    with statement_budget.fixture_setup("one_for_half"):
        owner.execute(
            "UPDATE hub.task SET assignee_id = CASE WHEN number %% 100 < %s THEN %s::uuid ELSE %s::uuid END",
            (HALF, PERSON, second),
        )
    quiet(migrated_db, "hub.task")
    return many


@pytest.mark.timing
def test_a_person_responsible_for_every_task_is_read_within_100_ms(one_for_all: Value) -> None:
    ask = partial(one_for_all.costs.person, PERSON)
    _slowest(one_for_all, ask, _choices(read.PERSON_PARTS), VOLUME_TASKS)
    _slowest(one_for_all, one_for_all.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)


@pytest.mark.timing
def test_a_person_responsible_for_half_of_the_tasks_is_read_within_100_ms(one_for_half: Value) -> None:
    """The slowest share of a person: with more tasks than half, the hub takes the others' tasks off the whole."""
    own = sum(number % 100 < HALF for number in range(1, VOLUME_TASKS + 1))
    _slowest(one_for_half, partial(one_for_half.costs.person, PERSON), _choices(read.PERSON_PARTS), own)
