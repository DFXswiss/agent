"""ADR-1191 section 6 for ADR-1316 P5 (`agent_hub.automerge.reads`): the link reads of
`GET /v1/workgroups/{wg}/pr-links`, all and the open ones, answer every single request within the maximum at a volume
like production's. The volume, the measured link and the measurement are those of
`tests/platform/hub/automerge/reasons_timing.py` (its module docstring); each route is measured on its own seed. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from tests.platform.hub.automerge.reasons_timing import LINKS, measured_route
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints


@pytest.mark.timing
@pytest.mark.parametrize("route", LINKS)
def test_the_link_reads_with_the_reasons_stay_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    measured_route(checkpoints, owner, monkeypatch, route, migrated_db)
