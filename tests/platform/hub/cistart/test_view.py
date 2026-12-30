"""The answer form of one start (`agent_hub.cistart.store.view`) from its row alone; no database."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from agent_hub.cistart import store

NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
IDENT = UUID("01a2c56f-1ed4-782b-a090-2f1dff737a6c")
HEAD = "a" * 40


@pytest.mark.parametrize(("stored", "shown"), [("head_not_synced",) * 2, ("archive_not_synced", None), (None, None)])
def test_a_reason_the_contract_took_back_is_not_shown(stored: str | None, shown: str | None) -> None:
    """A row may still hold what a controller of the first form of ADR-4463 reported; the answer's contract knows it no
    more, so the start reads as one nothing is known to be missing for."""
    start = (IDENT, IDENT, IDENT, "example-org/example-repo", 7, HEAD, ["unit"], IDENT, "open", None, NOW, None, None)
    facts = ("open", HEAD, False, True, False, stored)
    assert store.view((*start, *facts), NOW)["waiting"] == shown
