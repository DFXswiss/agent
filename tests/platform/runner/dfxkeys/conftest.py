"""Fixtures of the KOR-50 DFX key suites: a migrated store of the issuing platform device and one of the org device
(two databases: the devices never share a store)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.platform.runner.storecopy import store_copy


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn


@pytest.fixture
def org_dsn(runner_pg_admin: str, runner_template: str) -> Iterator[str]:
    with store_copy(runner_pg_admin, runner_template) as dsn:
        yield dsn
