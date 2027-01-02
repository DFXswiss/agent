"""Fixtures of the merge request suites (ADR-1660): those of the contexts suites (devices with real keys, the tasks
desk, the watch of linked pull requests), and the fail-closed assessor and writer restored after every test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.merging import basetake, basewait, jobs, mergecheck, policy
from tests.platform.hub.automerge.support import hub_keys
from tests.platform.hub.contexts.conftest import (
    checkpoints,
    desk,
    fleet,
    fresh_chains,
    fresh_state,
    outbox,
    published,
    task_signals,
    world,
)


@pytest.fixture(autouse=True)
def fail_closed() -> Iterator[None]:
    """Every test starts and ends with the shipped assessor and writer (`policy.Unassessed`, `policy.Unconfigured`)."""
    policy.configure()
    jobs._Wired.done, jobs._Wired.scope = False, None
    basetake.SENDER[0] = mergecheck.BUILDER[0] = None
    basewait.clear()
    yield
    policy.configure()
    jobs._Wired.done, jobs._Wired.scope = False, None
    basetake.SENDER[0] = mergecheck.BUILDER[0] = None
    basewait.clear()


__all__ = [
    "checkpoints",
    "desk",
    "fail_closed",
    "fleet",
    "fresh_chains",
    "fresh_state",
    "hub_keys",
    "outbox",
    "published",
    "task_signals",
    "world",
]
