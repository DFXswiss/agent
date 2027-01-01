"""U-HUB-dfx-app (timing, ADR-2842, ADR-1191 section 6): the statement by which the background job `dfx_app.verify` and
the scope's read learn the organization's further installations (`binding.FURTHER_BOUND`) stays within the maximum on
every run, on a real PostgreSQL with 50,000 company records of other organizations that hold the App and name the most
further installations. Synthetic data only."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.dfx_app.binding import FURTHER_BOUND, Binding, further_of
from agent_hub.github.identities import MAX_FURTHER
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.conftest import desk, fresh_state, published
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_installation_timing import APP, VOLUME, _record
from tests.platform.hub.quiet import quiet

__all__ = ["desk", "fresh_state", "published"]

RUNS = 200
FURTHER_VOLUME = """
UPDATE hub.github_app SET further_installations = (
  SELECT jsonb_agg(jsonb_build_object('installation_id', installation_id + 500000 + n, 'account_id',
    account_id + 500000 + n) ORDER BY n) FROM generate_series(1, %(most)s) n) WHERE installation_id IS NOT NULL;
ANALYZE hub.github_app
"""


@pytest.mark.timing
def test_the_read_of_the_further_installations_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    studio = Studio(desk)
    record = _record(studio)
    values = {
        "now": studio.hub.clock(),
        "app": APP["app_id"],
        "slug": APP["slug"],
        "admin": studio.scene.admin.id,
        "most": MAX_FURTHER,
    }
    for statement in (VOLUME + ";" + FURTHER_VOLUME).split(";"):
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.credential", "hub.github_app")
    named = [{"installation_id": 7373, "account_id": 3003}, {"installation_id": 8484, "account_id": 4004}]
    chosen = {"installation_id": 4242, "account_id": 1001, "further": named}
    answer = studio.scene.admin.browser.put(f"/v1/github-identities/{record}/installation", json=chosen)
    assert answer.status_code == 200, answer.text
    durations = []
    with studio.hub.pool.connection() as connection:
        for _ in range(RUNS):
            start = time.perf_counter()
            rows = connection.execute(FURTHER_BOUND, (studio.org, APP["app_id"])).fetchall()
            durations.append(time.perf_counter() - start)
            assert further_of(rows) == (Binding(7373, 3003), Binding(8484, 4004))
    print("statement ms max/p99/median", [round(value, 2) for value in figures(durations)])
    assert [value for value in durations if value >= BOUND_SECONDS] == []
