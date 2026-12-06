"""PostgreSQL for the migration tests: the runner's series uses the runner suites' server (`runner_pg_admin` of
`tests/platform/runner/conftest.py`: `AGENT_RUNNER_TEST_PG`, otherwise one ephemeral cluster per session). The hub's
series uses the hub's own databases (`tests.platform.hub.backup.support.fresh_database`, `AGENT_HUB_TEST_POSTGRES`)."""

from __future__ import annotations

from tests.platform.runner.conftest import runner_pg_admin

__all__ = ["runner_pg_admin"]
