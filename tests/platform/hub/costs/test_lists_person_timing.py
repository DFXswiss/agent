"""U-HUB-costs-lists (timing, rule E-87, ADR-1191): the costs of a person responsible for every task, and the overview
beside them, within the maximum at the volume of `lists_volume.py`.
One test per file, so each fits a run of its own.
Marked `timing`: it runs only in a measuring run."""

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


@pytest.mark.timing
def test_a_person_responsible_for_every_task_is_read_within_the_maximum(one_for_all: Value) -> None:
    ask = partial(one_for_all.costs.person, PERSON)
    _slowest(one_for_all, ask, _choices(read.PERSON_PARTS), VOLUME_TASKS)
    _slowest(one_for_all, one_for_all.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
