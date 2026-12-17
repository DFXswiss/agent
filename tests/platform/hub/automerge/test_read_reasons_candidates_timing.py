"""ADR-1191 section 6 for ADR-1316 P5 (`agent_hub.automerge.reads`): the report of `CANDIDATES` links of
`POST /v1/device/pr-watch` costs less than `PER_LINK_SECONDS` per link (the median) at a volume like production's. The
volume, the measured link and the measurement are those of `tests/platform/hub/automerge/reasons_timing.py` (its
module docstring); each route is measured on its own seed. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.automerge.reasons_timing import MANY, measured_route
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints


@pytest.mark.timing
@pytest.mark.parametrize("route", [MANY])
def test_the_report_of_many_candidates_stays_within_its_cost_per_link(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    measured_route(checkpoints, owner, monkeypatch, route, migrated_db)
