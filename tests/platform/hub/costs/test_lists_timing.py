"""U-HUB-costs-lists (timing, rule E-87, ADR-1191): every request of the cost monitoring, of a person's costs and of the
AI value overview within 100 ms at volume, with an assignee on every task and with none. The volume and the measurement
are those of `lists_volume.py`; `test_lists_person_timing.py` holds the people with many tasks, so each file stays
within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`). Marked `timing`: CI runs it without
coverage tracing."""

from __future__ import annotations

from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.costs import openers, pages, read, value
from agent_hub.crypto.encoding import format_time
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.lists_volume import (
    PERSON,
    VOLUME_HOURS,
    VOLUME_SUBSCRIPTIONS,
    VOLUME_TASKS,
    WHOLE,
    H,
    _choices,
    _slowest,
    ai,
    many,
)
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.quiet import quiet

__all__ = ["ai", "many"]


@pytest.fixture
def without_assignee(many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> Value:
    """`many` with no assignee at all: one `task.meta` event per task by the person who was its assignee, and every
    opener entered by the job (`costs.openers`), as the hub writes it with a new task."""
    with statement_budget.fixture_setup("without_assignee"):
        owner.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, author_id, author_kind,"
            " kind, ref, epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT t.wg_id, s.last + t.number,"
            " ('01930000-0000-7000-9005-' || lpad(to_hex(t.number), 12, '0'))::uuid, 'wg', t.org_id, t.wg_id, t.id,"
            " coalesce(t.assignee_id, t.owner_id), 'user', 'task.meta', '', 1, t.created_at, 0, '{}',"
            " '\\x00'::bytea, %s, 1, t.created_at FROM hub.task t CROSS JOIN"
            " (SELECT coalesce(max(e.scope_seq), 0) AS last FROM hub.event e) s WHERE t.number > 100000",
            (bytes(64),),
        )
        owner.execute("UPDATE hub.task SET assignee_id = NULL")
        openers.run(many.costs.hub.app.state.hub, sleep=lambda _seconds: None)
        entered = owner.execute("SELECT count(opener_id) FROM hub.task WHERE number > 100000").fetchone()
        assert entered == (2 * VOLUME_TASKS,)
    quiet(migrated_db, "hub.task", "hub.event")
    return many


@pytest.mark.timing
def test_every_request_at_volume_stays_within_100_ms(many: Value) -> None:
    """The three routes whole, with a limit, with every person and task, and the first and a later page of each of their
    lists. A statement over 100 ms fails the test as well (`tests/platform/hub/statement_budget.py`)."""
    span = {"period": "range", "from": format_time(many.hour() - VOLUME_HOURS * H), "to": format_time(many.hour())}
    listed = [many.read(part=part, limit="1", **span)["total"] for part in value.PARTS]
    assert listed == [pages.TOTAL_MAX + 1, 31, 61, VOLUME_SUBSCRIPTIONS]
    _slowest(many, many.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(many, many.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(many, partial(many.costs.person, PERSON), _choices(read.PERSON_PARTS), own)


@pytest.mark.timing
def test_tasks_without_an_assignee_are_read_within_100_ms(without_assignee: Value) -> None:
    """The person of every task is its opener, which the hub keeps with the task (ADR-1010 section 3): the reads look
    no event up."""
    ai = without_assignee
    _slowest(ai, ai.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(ai, ai.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(ai, partial(ai.costs.person, PERSON), _choices(read.PERSON_PARTS), own)
