"""Each statement of the job `contexts.link_states` (`agent_hub.contexts.linkstates`) at the volume of the largest
organization (`test_pr_links_timing.seed`: 6,000 links of one workgroup, 400 of them open): the first pass after the
deployment, which works out every link, a pass that finds nothing to change, and one in which every open pull request
crosses an age bound. The slowest statement is the row `WORK contexts.link_states` (`measured-work.csv`)."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.contexts.linkstates import LinkStates
from tests.platform.hub import statement_budget
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links_timing import LINKS, OPEN_EVERY, TASKS, seed
from tests.platform.hub.measured import measured


class Timed:
    """A connection of the job, each statement timed."""

    def __init__(self, connection: Any, taken: list[float]) -> None:
        self._connection, self._taken = connection, taken

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def execute(self, *values: Any, **named: Any) -> Any:
        began = time.perf_counter()
        answer = self._connection.execute(*values, **named)
        self._taken.append(time.perf_counter() - began)
        return answer


class Pool:
    """The hub's pool, whose connections are `Timed`."""

    def __init__(self, pool: Any) -> None:
        self._pool, self.taken = pool, list[float]()

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as connection:
            yield Timed(connection, self.taken)


@pytest.fixture
def large(checkpoints: Checkpoints) -> int:
    """`seed` as marked fixture setup, then its rows as the migration leaves them: no state known and no figure; the
    number of open links."""
    tasks = [checkpoints.outbox.session()[0] for _ in range(TASKS)]  # requests: never inside the marker
    desk = checkpoints.outbox.desk
    with statement_budget.fixture_setup("large"):
        opened = seed(checkpoints, tasks)
        desk.execute(
            "UPDATE hub.pr_link_state SET state = 'unknown', reason = 'not_tied', counted = false, kept = NULL,"
            " untold = false, auto = NULL"
        )
        desk.execute("UPDATE hub.pr_link_figure SET links = 0")
    return opened


def test_the_statements_of_a_pass_over_a_large_workgroup(checkpoints: Checkpoints, large: int) -> None:
    opened, hub, desk = large, checkpoints.outbox.hub, checkpoints.outbox.desk
    job, now = LinkStates(), datetime.now(UTC)  # the seed's links are made at the database's time

    def a_pass(what: str, hours: int = 0) -> int:
        pool = Pool(hub.pool)
        changed = job(SimpleNamespace(pool=pool, clock=lambda: now + timedelta(hours=hours)))
        measured("contexts.link_states", max(pool.taken), f"{what}: the slowest of {len(pool.taken)} statements")
        return changed

    def stored(age: int) -> list[tuple[Any, ...]]:
        return desk.rows("SELECT max(links) FROM hub.pr_link_figure WHERE figure = 'open' AND age_hours = %s", age)

    assert a_pass("the first pass") == LINKS
    assert stored(0) == [(LINKS // OPEN_EVERY,)] == [(opened,)]
    assert a_pass("nothing changed") == 0
    assert a_pass("every open pull request crosses a bound", 200) >= opened
    assert stored(168) == [(opened,)]
