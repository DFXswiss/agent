"""The shortcuts of a test hub's start (`tests/platform/hub/hub_start.py`) end where the hub's own start ends."""

from __future__ import annotations

import importlib
import sys
import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub import registry
from agent_hub.config import HubConfig
from agent_hub.db.pool import transaction
from agent_hub.jobs import runner
from agent_hub.subscriptions import jobs, usagehours
from tests.platform.hub import hub_start
from tests.platform.hub.conftest import FixedClock, HubDatabase, start_hub

Pool = ConnectionPool[psycopg.Connection[Any]]
MARK = "SELECT id, filled_from, filled_to FROM hub.subscription_usage_hour_fill"
SUMS = "SELECT count(*) FROM hub.subscription_usage_hour"
USE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT i, i, i, i, i, %s, 1, 1, 1, 0, 0 FROM (SELECT gen_random_uuid() AS i) one"
)


def _rows(pool: Pool, statement: str) -> list[Any]:
    with transaction(pool) as connection:
        return connection.execute(statement).fetchall()


def _shortcut(pool: Pool, clock: FixedClock) -> bool:
    with transaction(pool) as connection:
        return hub_start.no_hours_left(connection, clock())


def test_without_use_the_mark_is_the_one_the_back_fill_leaves(
    migrated_db: HubDatabase, hub_pool: Pool, clock: FixedClock
) -> None:
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 8 * 24
    filled = _rows(hub_pool, MARK)
    assert len(filled) == 1
    assert _shortcut(hub_pool, clock) is False  # a mark stays as it is
    assert _rows(hub_pool, MARK) == filled
    with migrated_db.admin() as admin:  # the hub has no right to delete it
        admin.execute("DELETE FROM hub.subscription_usage_hour_fill")
    assert _shortcut(hub_pool, clock) is True
    assert _rows(hub_pool, MARK) == filled
    assert _rows(hub_pool, SUMS) == [(0,)]
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 0


def test_stored_use_is_left_to_the_hubs_own_back_fill(
    migrated_db: HubDatabase, hub_pool: Pool, clock: FixedClock
) -> None:
    with migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")  # no record of a subscription is needed here
        admin.execute(USE, (clock(),))
    assert _shortcut(hub_pool, clock) is False
    assert _rows(hub_pool, MARK) == []
    assert jobs.fill_usage_hours(SimpleNamespace(pool=hub_pool, clock=clock)) == 8 * 24


@dataclass
class Work:
    """What the process really did: the packages whose areas were read, the numbers of jobs whose offsets were computed
    and the steps of the back-fill."""

    read: list[str] = field(default_factory=list)
    spread: list[int] = field(default_factory=list)
    filled: list[bool] = field(default_factory=list)

    def taken(self) -> tuple[list[str], list[int], list[bool]]:
        """The work since the last call."""
        found = (self.read[:], self.spread[:], self.filled[:])
        for done in (self.read, self.spread, self.filled):
            done.clear()
        return found


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> Work:
    """The work from here on, in a process that remembers nothing yet."""
    done = Work()
    read_areas, spread, fill = hub_start.read_areas, hub_start.spread, usagehours.fill

    def reading(package: str = registry.ROOT_PACKAGE) -> list[str]:
        done.read.append(package)
        return read_areas(package)

    def spreading(found: Sequence[runner.Job]) -> tuple[float, dict[str, float]]:
        done.spread.append(len(found))
        return spread(found)

    def filling(connection: psycopg.Connection[Any]) -> bool:
        done.filled.append(fill(connection))
        return done.filled[-1]

    monkeypatch.setattr(hub_start, "_AREAS", {})
    monkeypatch.setattr(hub_start, "_OFFSETS", {})
    monkeypatch.setattr(hub_start, "read_areas", reading)
    monkeypatch.setattr(hub_start, "spread", spreading)
    monkeypatch.setattr(usagehours, "fill", filling)
    return done


def test_the_areas_and_the_offsets_are_those_of_the_hub() -> None:
    found = registry.concat_sequences(registry.JOBS)
    with hub_start.once_per_process():
        for _ in range(2):  # computed, then remembered
            assert registry.areas() == hub_start.read_areas() != []
            assert runner._spread(found) == hub_start.spread(found)
        registry.areas().clear()
        runner._spread(found)[1].clear()  # a caller's change of its answer reaches no other caller
        assert registry.areas() == hub_start.read_areas()
        assert runner._spread(found) == hub_start.spread(found)


def test_other_jobs_and_another_delay_are_computed_anew(work: Work) -> None:
    found = [runner.Job(f"core.test_hub_start_{n}", 60, lambda _context: None) for n in range(3)]
    delayed = [*found[:2], replace(found[2], initial_delay_seconds=2.0)]
    often = [*found[:2], replace(found[2], interval_seconds=1)]
    renamed = [*found[:2], replace(found[2], name="core.test_hub_start_other")]
    with hub_start.once_per_process():
        answers = [runner._spread(jobs_of_a_hub) for jobs_of_a_hub in (found, delayed, often, renamed)]
        assert work.taken()[1] == [3, 3, 3, 3]
        assert [runner._spread(jobs_of_a_hub) for jobs_of_a_hub in (found, delayed, often, renamed)] == answers
        assert work.taken()[1] == []
    assert answers == [hub_start.spread(jobs_of_a_hub) for jobs_of_a_hub in (found, delayed, often, renamed)]
    assert answers[0] != answers[1]


def test_another_path_of_a_package_is_read_anew(
    work: Work, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for folder in ("one/hub_start_sample", "one/hub_start_sample/alpha", "two/beta"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path / "one"))
    package = importlib.import_module("hub_start_sample")
    try:
        with hub_start.once_per_process():
            assert [registry.areas("hub_start_sample") for _ in range(2)] == [["alpha"]] * 2
            package.__path__.append(str(tmp_path / "two"))
            assert [registry.areas("hub_start_sample") for _ in range(2)] == [["alpha", "beta"]] * 2
        assert work.taken()[0] == ["hub_start_sample"] * 2
    finally:
        del sys.modules["hub_start_sample"]


def test_a_second_hub_starts_without_the_work_of_the_first(
    work: Work, hub_config: HubConfig, hub_pool: Pool, clock: FixedClock
) -> None:
    with contextmanager(start_hub)(hub_config, hub_pool, clock):
        read, spread, filled = work.taken()
        assert read == [registry.ROOT_PACKAGE]
        assert len(spread) > 0
        assert True not in filled  # the back-fill of an empty database has nothing to do
        registry.areas()  # the running hub and its test take the hub's own functions
        registry.areas()
        runner._spread([])
        assert work.taken() == ([registry.ROOT_PACKAGE] * 2, [0], [])
    work.taken()
    with contextmanager(start_hub)(hub_config, hub_pool, clock):
        read, spread, filled = work.taken()
        assert (read, spread) == ([], [])
        assert True not in filled


def test_a_hub_with_jobs_of_its_own_gets_no_mark(hub_config: HubConfig, hub_pool: Pool, clock: FixedClock) -> None:
    with contextmanager(start_hub)(hub_config, hub_pool, clock, jobs=[]):
        assert _rows(hub_pool, MARK) == []
    with contextmanager(start_hub)(hub_config, hub_pool, clock):
        assert len(_rows(hub_pool, MARK)) == 1


def test_a_failed_start_remembers_nothing_further(work: Work) -> None:
    with pytest.raises(RuntimeError, match="no start"), hub_start.once_per_process():
        registry.areas()
        raise RuntimeError("no start")
    work.taken()
    registry.areas()
    registry.areas()
    assert work.taken()[0] == [registry.ROOT_PACKAGE] * 2


def test_starts_beside_each_other_end_in_any_order(work: Work) -> None:
    """Two starts in threads of their own, the first to begin ends first; a caller that belongs to neither."""
    begun, ended = threading.Barrier(3, timeout=30), threading.Event()

    def reads() -> int:
        before = len(work.read)
        registry.areas()
        return len(work.read) - before

    def first() -> int:
        with hub_start.once_per_process():
            registry.areas()
            begun.wait()
            begun.wait()
        found = reads()  # its start has ended, the other one runs on
        ended.set()
        return found

    def second() -> int:
        with hub_start.once_per_process():
            registry.areas()
            begun.wait()
            begun.wait()
            assert ended.wait(30)
            return reads()

    with ThreadPoolExecutor(2) as threads:
        both = threads.submit(first), threads.submit(second)
        begun.wait()
        assert reads() == 1  # both starts run, and this caller is in neither
        begun.wait()
        assert [one.result(timeout=30) for one in both] == [1, 0]
    assert reads() == 1
