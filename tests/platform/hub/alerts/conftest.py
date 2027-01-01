"""Fixtures of the suites of the alert rules (ADR-4754): those of the monitoring suites, and figures of their own."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.alerts import jobs
from agent_hub.storage import textfile
from tests.platform.hub.monitoring.conftest import desk, fleet, fresh_state, published, watch, world

__all__ = ["desk", "fleet", "fresh_figures", "fresh_state", "published", "watch", "world"]


@pytest.fixture(autouse=True)
def fresh_figures() -> Iterator[None]:
    """No figures and no event of another test: `textfile.LATEST` and `jobs._TOLD` belong to the process."""
    kept = dict(textfile.LATEST)
    textfile.LATEST.clear()
    jobs._TOLD.clear()
    yield
    jobs._TOLD.clear()
    textfile.LATEST.clear()
    textfile.LATEST.update(kept)
