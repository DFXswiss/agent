"""Fixtures of the suites of the repairs of a red branch (ADR-4983): those of the operations suites and the scene `red`
in their organization."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub import redrepair
from agent_hub.redrepair import jobs
from agent_hub.workflowruns import catalog
from tests.platform.hub.operations.conftest import (
    desk,
    fleet,
    fresh_budget,
    fresh_chains,
    fresh_state,
    op_signals,
    ops,
    outbox,
    published,
    world,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls import test_core_handoff as handoff
from tests.platform.hub.pulls.redbranch import support as redbranch
from tests.platform.hub.redrepair.support import LIGHT, REPO, Red

__all__ = [
    "desk",
    "fleet",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "world",
]


@pytest.fixture
def red(ops: Ops, writer: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch) -> Red:
    """The repository belongs to the organization of the operations suites."""
    for module in (handoff, redbranch):
        monkeypatch.setattr(module, "ORG", str(ops.desk.org))
    jobs.LEFT.clear()
    redrepair.taken()
    redrepair.freed()
    monkeypatch.setattr(jobs, "TELLS", jobs.Tells())
    return Red(ops, writer)


@pytest.fixture
def listed_light(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewed list names one light workflow of the repository."""
    leads = catalog.Workflow(LIGHT, catalog.LIGHT, (catalog.PULL,), (*catalog.LEADS, catalog.PULL))
    monkeypatch.setattr(catalog, "WORKFLOWS", {REPO: (leads,)})
