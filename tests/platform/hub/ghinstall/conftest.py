"""The state the installations keep in the hub process (`observed.OBSERVED`, `figures.FIGURES`, `compare.SETTLING`)
starts empty for each test, as in a new hub process."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_hub.ghinstall import compare, figures, observed


@pytest.fixture(autouse=True)
def fresh_process_state() -> Iterator[None]:
    for state in (observed.OBSERVED, figures.FIGURES, compare.SETTLING):
        state.__init__()  # type: ignore[misc]
    yield
    for state in (observed.OBSERVED, figures.FIGURES, compare.SETTLING):
        state.__init__()  # type: ignore[misc]
