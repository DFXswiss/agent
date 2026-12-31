"""The answer form of one start (`agent_hub.cistart.store.view`) from its row alone; no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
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


@pytest.mark.parametrize(
    ("passed", "age"),
    [
        (timedelta(0), 0),
        (timedelta(microseconds=1), 1),
        (timedelta(milliseconds=5), 5),
        (timedelta(milliseconds=5, microseconds=1), 6),
        (timedelta(hours=1), 3_600_000),
        (timedelta(microseconds=-1), None),
        (timedelta(hours=-1), None),
    ],
)
def test_the_age_of_a_start_is_never_said_too_low(passed: timedelta, age: int | None) -> None:
    """A CI controller takes a start for one given after a closure by it, so a part of a millisecond counts as a whole
    one, and where the hub's clock was set back behind the start there is none."""
    assert store.age_ms(NOW, NOW + passed) == age
