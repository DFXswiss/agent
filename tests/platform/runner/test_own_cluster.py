"""The PostgreSQL cluster the runner tests start themselves (`own_cluster` of tests/platform/runner/conftest.py): it
never waits for the disk, except in a run that measures response times."""

from __future__ import annotations

import time
from pathlib import Path

import psycopg
import pytest

from tests.platform.runner.conftest import own_cluster

SETTINGS = ("fsync", "full_page_writes", "synchronous_commit")


def settings(dsn: str) -> list[str]:
    with psycopg.connect(dsn, autocommit=True) as admin:
        rows = [admin.execute("SELECT pg_catalog.current_setting(%s)", (name,)).fetchone() for name in SETTINGS]
    return [str(row[0]) for row in rows if row is not None]


@pytest.mark.parametrize(("measuring", "expected"), [(True, ["on", "on", "on"]), (False, ["off", "off", "on"])])
def test_only_a_measuring_run_waits_for_the_disk(tmp_path: Path, measuring: bool, expected: list[str]) -> None:
    with own_cluster(tmp_path / "pg", measuring=measuring) as dsn:
        until = time.monotonic() + 10
        while settings(dsn) != expected and time.monotonic() < until:  # the server takes a reload in by itself
            time.sleep(0.01)
        assert settings(dsn) == expected
