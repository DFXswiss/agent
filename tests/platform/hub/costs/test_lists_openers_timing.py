"""U-HUB-costs-lists (timing, rule E-87, ADR-1191): the reads of tasks without an assignee, whose person is their
opener, within 100 ms at the volume of `lists_volume.py`.
One test per file, so each stays within one part of the job `timing` (`scripts/affected_tests.py`, `TIMING_SECONDS`).
Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

from functools import partial

import pytest

from agent_hub.costs import read, value
from tests.platform.hub.costs.lists_volume import (
    PERSON,
    VOLUME_TASKS,
    WHOLE,
    _choices,
    _slowest,
    ai,
    many,
    without_assignee,
)
from tests.platform.hub.costs.value_support import Value

__all__ = ["ai", "many", "without_assignee"]


@pytest.mark.timing
def test_tasks_without_an_assignee_are_read_within_100_ms(without_assignee: Value) -> None:
    """The person of every task is its opener, which the hub keeps with the task (ADR-1010 section 3): the reads look
    no event up."""
    ai = without_assignee
    _slowest(ai, ai.costs.overview, _choices(read.PARTS, WHOLE), VOLUME_TASKS)
    _slowest(ai, ai.read, _choices(value.PARTS, WHOLE), VOLUME_TASKS)
    own = len(range(1, VOLUME_TASKS + 1, 31))
    _slowest(ai, partial(ai.costs.person, PERSON), _choices(read.PERSON_PARTS), own)
