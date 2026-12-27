"""U-HUB-costs-lists (timing, rule E-87, ADR-1191): every request of the cost monitoring, of a person's costs and of the
AI value overview within 100 ms at the volume of `lists_volume.py`. The people with many tasks and the tasks without an
assignee are in `test_lists_person_timing.py`, `test_lists_half_timing.py` and `test_lists_openers_timing.py`.
One test per file, so each stays within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.costs import pages, read, value
from agent_hub.crypto.encoding import format_time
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

__all__ = ["ai", "many"]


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
