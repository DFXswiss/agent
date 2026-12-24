"""Fixtures of the auto-merge suites (ADR-695): those of the contexts suites (devices with real keys, the tasks desk,
the watch of linked pull requests)."""

from __future__ import annotations

import pytest

from agent_hub.automerge import review_columns
from tests.platform.hub.automerge.support import hub_keys
from tests.platform.hub.contexts.conftest import (
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.outbox.support import Outbox

__all__ = [
    "checkpoints",
    "desk",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "outbox",
    "published",
    "task_signals",
    "world",
]


@pytest.fixture
def checkpoints(outbox: Outbox) -> Checkpoints:
    """The contexts suites' helper, with the process switch `records_decide` off after the test hub bound it
    (`review_columns.bind`, every feature on in the test hub's environment): the kept facts of these suites carry the
    reviews the build parsed from the comments, as before the records decide. The suites of the switch pin it
    themselves (`_BOUND` in `test_hubfacts_lifecycle.py`) or pass their own switches to the decision and the assessor
    and do not read the binding (`test_merge_blockers_lifecycle.py`). The pin is in place, so the autouse
    `records_switch_unbound` restores the binding after the test."""
    review_columns._BOUND[0] = False
    return Checkpoints(outbox)
