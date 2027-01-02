"""The PostgreSQL server of the runner tests (`pg_admin` of tests/platform/runner/conftest.py): the one the environment
names, untouched, else a cluster of the run's own, whose `fsync` and `full_page_writes` are off except in a run that
measures response times."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace
from typing import cast

import psycopg
import pytest

from tests.platform import timing_guard
from tests.platform.runner import conftest
from tests.platform.runner.conftest import TEST_PG_ENV, pg_admin

SETTINGS = ("fsync", "full_page_writes", "synchronous_commit")
WAITS = ["on", "on", "on"]
THROWAWAY = ["off", "off", "on"]


def settings(dsn: str) -> list[str]:
    with psycopg.connect(dsn, autocommit=True) as admin:
        rows = [admin.execute("SELECT pg_catalog.current_setting(%s)", (name,)).fetchone() for name in SETTINGS]
    return [str(row[0]) for row in rows if row is not None]


def settled(dsn: str, expected: list[str]) -> list[str]:
    """The settings of the server once they are the `expected` ones, or after 10 s: it takes a reload in by itself."""
    until = time.monotonic() + 10
    while settings(dsn) != expected and time.monotonic() < until:
        time.sleep(0.01)
    return settings(dsn)


def run_of(*plugins: str) -> pytest.Config:
    """The configuration of a run with these plugins, as far as `timing_guard.measuring` reads it."""
    return cast(pytest.Config, SimpleNamespace(pluginmanager=SimpleNamespace(has_plugin=lambda name: name in plugins)))


@pytest.mark.parametrize(("plugins", "expected"), [((timing_guard.MEASURING_PLUGIN,), WAITS), ((), THROWAWAY)])
def test_only_a_measuring_run_waits_for_the_disk(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    plugins: tuple[str, ...],
    expected: list[str],
) -> None:
    monkeypatch.delenv(TEST_PG_ENV, raising=False)
    with pg_admin(run_of(*plugins), tmp_path_factory) as dsn:
        assert settled(dsn, expected) == expected


@pytest.mark.parametrize("plugins", [(timing_guard.MEASURING_PLUGIN,), ()])
def test_a_server_the_environment_names_is_taken_as_it_is(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, plugins: tuple[str, ...]
) -> None:
    """Nothing is started and nothing is set there: the server belongs to whoever named it."""
    named = "postgresql://somebody@127.0.0.1:1/postgres"  # nothing listens there, so a connection would fail
    monkeypatch.setenv(TEST_PG_ENV, named)
    monkeypatch.setattr(conftest, "own_cluster", lambda *_args, **_options: pytest.fail("started a cluster"))
    with pg_admin(run_of(*plugins), tmp_path_factory) as dsn:
        assert dsn == named


def test_the_session_has_the_server_of_its_own_run(pytestconfig: pytest.Config, runner_pg_admin: str) -> None:
    """The fixture every test of a database uses: the named server, else one set up for what this very run is."""
    named = os.environ.get(TEST_PG_ENV)
    if named:
        assert runner_pg_admin == named
        return
    expected = WAITS if timing_guard.measuring(pytestconfig) else THROWAWAY
    assert settled(runner_pg_admin, expected) == expected
