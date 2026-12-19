"""ADR-1191 (violation V9 of `docs/platform/hub-call-inventory.md`): a page of `POST /v1/device/pr-outcomes` whose tasks
complete waits for the database a fixed number of times, whatever the number of its tasks, and the reads the hub sends
together give what they gave one by one.

Most of a completing page's time on a runner was its waits for the database, not the work of its statements
(`agent_hub.tasks.completion.report` in pipeline mode: a read that is fetched waits for every statement sent before it).
The page now sends together what needs no answer in between: the lock of its tasks with the reads under it
(`taskstate.lock_tasks_sent`, `obligations.known_sent`, `completion._outcomes_sent`), the reads of the attention
derivation after its first one (`attention.store.read_inputs_all`), the main sessions with the core repositories
(`obligations.main_sessions_sent`, `obligations.core_repos_sent`), and the derivation of the closes takes the rows the
report locked instead of locking them again (`completion.complete_all`, `locked`). A wait of the pipeline is counted
where the hub times it (`agent_hub.http.timing.TimedConnection._timed_wait`)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import store as attention_store
from agent_hub.http import timing
from agent_hub.sessions import taskstate
from agent_hub.tasks import completion, obligations
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.contexts.test_pr_outcomes import idle

TARGET = "/v1/device/pr-outcomes"
MERGED_AT = "2026-11-30T09:15:00.000Z"
WAITS = 21
"""The waits of a completing page (two items per task), counted on this change's head: before it a page waited 28 times
(the lock and each read under it, the attention derivation's reads one by one, a second lock of the tasks, the main
sessions and the core repositories one after the other)."""


class Waits:
    """The pipeline waits of `completion.report` in the thread that runs it (the hub's worker thread)."""

    def __init__(self) -> None:
        self.inside = threading.local()
        self.count = 0

    def report(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def counted(*args: Any, **kwargs: Any) -> Any:
            self.inside.on = True
            try:
                return original(*args, **kwargs)
            finally:
                self.inside.on = False

        return counted

    def wait(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def counted(connection: Any, *args: Any, **kwargs: Any) -> Any:
            if getattr(self.inside, "on", False):
                self.count += 1
            return original(connection, *args, **kwargs)

        return counted


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Waits:
    found = Waits()
    monkeypatch.setattr(completion, "report", found.report(completion.report))
    monkeypatch.setattr(timing.TimedConnection, "_timed_wait", found.wait(timing.TimedConnection._timed_wait))
    return found


def tag(number: int) -> str:
    """A tag of a link, as the device makes them (43 characters)."""
    return f"w{number:041d}A"


def completing_page(checkpoints: Checkpoints, tasks: int, first: int) -> tuple[list[dict[str, Any]], list[str]]:
    """`tasks` idle tasks with two links each and the items that report every link merged; their task IDs."""
    items: list[dict[str, Any]] = []
    ids: list[str] = []
    for index in range(tasks):
        task, session = checkpoints.outbox.session()
        for number in (first + 2 * index, first + 2 * index + 1):
            assert link(checkpoints, session, tag=tag(number))[0] == 200
            items.append({"session_id": session, "epoch": 1, "tag": tag(number), "outcome": "merged", "at": MERGED_AT})
        idle(checkpoints, task, session)
        ids.append(task)
    return items, ids


@pytest.mark.parametrize("tasks", [3, 12])
def test_a_completing_page_waits_a_fixed_number_of_times(checkpoints: Checkpoints, waits: Waits, tasks: int) -> None:
    items, ids = completing_page(checkpoints, tasks, first=0)
    checkpoints.outbox.hub.clock.advance(1)
    response = checkpoints.client().post(TARGET, json={"items": items}, extensions=NOT_CONTRACT)
    assert response.status_code == 200, response.text
    assert {item["task"]["task_id"]: item["task"]["state"] for item in response.json()["items"]} == dict.fromkeys(
        ids, "completed"
    )
    # the same number for 3 and for 12 tasks: no wait per task, and none more than the count of this change
    assert waits.count == WAITS, waits.count


def test_the_reads_sent_together_answer_what_they_answered_alone(
    checkpoints: Checkpoints, hub_pool: ConnectionPool[psycopg.Connection[Any]]
) -> None:
    """Each read that goes out with others answers what it answers alone, in a pipeline and outside one: the lock of the
    tasks, what is known of their links and the kept outcomes, the attention inputs, the main sessions and the core
    repositories."""
    items, ids = completing_page(checkpoints, 4, first=100)
    tasks = sorted(UUID(task) for task in ids)
    keys = [(UUID(checkpoints.scene.wg), 1, str(item["tag"])) for item in items]
    device = UUID(checkpoints.outbox.device.id)
    orgs = [UUID(checkpoints.scene.org)]
    now = datetime.now(UTC)
    with hub_pool.connection() as connection, connection.transaction():
        locked = taskstate.lock_tasks(connection, tasks)
        alone = (
            obligations.known(connection, keys),
            attention_store.read_inputs_all(connection, tasks, now),
            obligations.main_sessions(connection, tasks, device),
            obligations.core_repos(connection, orgs),
        )
    with hub_pool.connection() as connection, connection.transaction(), connection.pipeline():
        locking = taskstate.lock_tasks_sent(connection, tasks)
        knowing = obligations.known_sent(connection, keys)
        inputs = attention_store.read_inputs_all(connection, tasks, now)
        sessions = obligations.main_sessions_sent(connection, tasks, device)
        core = obligations.core_repos_sent(connection, orgs)
        together = (knowing(), inputs, sessions(), core())
        assert locking() == locked
    assert together == alone
    assert set(locked) == set(tasks)
    assert all(session is not None for session in together[2].values())
