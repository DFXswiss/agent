"""Each statement of the jobs `contexts.link_states` and `contexts.link_states_fill` (`agent_hub.contexts.linkstates`)
at the volume of the largest organization (`test_pr_links_timing.seed`: 6,000 links of one workgroup, 400 of them open):
the first fill after the deployment, which works out every link, a pass that finds nothing to change, and one in which
every open pull request crosses an age bound. The slowest statement is the row `WORK contexts.link_states`
(`measured-work.csv`). Beside a fill, members link, assign and unlink pull requests: each of these transactions, with
its wait for the job's locks, stays below 100 ms (ADR-1191)."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.contexts import linkstates, store
from agent_hub.contexts.linkstates import LinkStates
from agent_hub.db.pool import transaction
from tests.platform.hub import statement_budget
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links_timing import LINKS, OPEN_EVERY, TASKS, seed
from tests.platform.hub.contexts.test_pr_stale_people import BODY, tag
from tests.platform.hub.measured import measured

CONFIG = SimpleNamespace(device_online_seconds=90)
BOUND_SECONDS = 0.1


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
def large(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> int:
    """`seed` as marked fixture setup, then its links as the migration leaves them: without a row and without a figure;
    the number of open links."""
    tasks = [checkpoints.outbox.session()[0] for _ in range(TASKS)]  # requests: never inside the marker
    with statement_budget.fixture_setup("large"):
        opened = seed(checkpoints, tasks)
        owner.execute("DELETE FROM hub.pr_link_state")
        owner.execute("DELETE FROM hub.pr_link_figure")
    return opened


def stored(checkpoints: Checkpoints, age: int) -> list[tuple[Any, ...]]:
    query = "SELECT max(links) FROM hub.pr_link_figure WHERE figure = 'open' AND age_hours = %s"
    return checkpoints.outbox.desk.rows(query, age)


def test_the_statements_of_a_pass_over_a_large_workgroup(checkpoints: Checkpoints, large: int) -> None:
    opened, hub = large, checkpoints.outbox.hub
    now = datetime.now(UTC)  # the seed's links are made at the database's time

    def run(job: Any, what: str, hours: int = 0) -> int:
        pool, began = Pool(hub.pool), time.perf_counter()
        changed = job(SimpleNamespace(pool=pool, clock=lambda: now + timedelta(hours=hours), config=CONFIG))
        print(f"{what}: {time.perf_counter() - began:.1f} s for {changed} links")
        measured("contexts.link_states", max(pool.taken), f"{what}: the slowest of {len(pool.taken)} statements")
        return int(changed)

    assert run(linkstates.fill, "the first fill") == LINKS
    assert stored(checkpoints, 0) == [(LINKS // OPEN_EVERY,)] == [(opened,)]
    a_pass = LinkStates()
    assert run(a_pass, "nothing changed") == 0
    assert run(a_pass, "every open pull request crosses a bound", 200) >= opened
    assert stored(checkpoints, 168) == [(opened,)]


def test_members_write_beside_the_fill(checkpoints: Checkpoints, large: int) -> None:
    """While the fill of 6,000 links runs, a member links a pull request, assigns its person and removes it again, one
    after the other: no transaction takes longer than the bound, and the figures are right at the end."""
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    wg, user, now = UUID(scene.wg), UUID(scene.writer.id), datetime.now(UTC)
    task = checkpoints.outbox.session()[0]
    failed: list[BaseException] = []

    def fill() -> None:
        try:
            linkstates.fill(SimpleNamespace(pool=hub.pool, clock=lambda: now, config=CONFIG))
        except BaseException as error:  # told by the test's own thread
            failed.append(error)

    taken: dict[str, list[float]] = {"link": [], "assign": [], "unlink": []}
    thread = threading.Thread(target=fill)
    thread.start()
    number = LINKS * 10
    while thread.is_alive():
        number += 1
        mine = tag(number)
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.link_by_user(connection, user, wg, epoch=1, tag=mine, sealed=BODY, task_id=task, now=now)
        linked = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.set_assignee(connection, user, wg, epoch=1, tag=mine, assignee=user, now=now)
        assigned = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.unlink(connection, user, wg, epoch=1, tag=mine, now=now)
        taken["link"].append(linked - began)
        taken["assign"].append(assigned - linked)
        taken["unlink"].append(time.perf_counter() - assigned)
        time.sleep(0.02)
    thread.join()
    assert failed == []
    for what, durations in taken.items():
        durations.sort()
        median, slowest = durations[len(durations) // 2] * 1000, durations[-1] * 1000
        print(f"{what} beside the fill: {len(durations)} writes, median {median:.1f} ms, slowest {slowest:.1f} ms")
    assert stored(checkpoints, 0) == [(large,)]
    assert max(max(durations) for durations in taken.values()) < BOUND_SECONDS
