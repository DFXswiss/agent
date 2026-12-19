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
where the hub times it (`agent_hub.http.timing.TimedConnection._timed_wait`), and every statement outside a pipeline
as one wait (`TimedConnection.wait`)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from threading import local as thread_state
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import store as attention_store
from agent_hub.contexts import jobs, watch
from agent_hub.http import timing
from agent_hub.sessions import taskstate
from agent_hub.tasks import completion, obligations
from agent_hub.urgency import store as urgency
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_merge_obligations_timing import completing
from tests.platform.hub.contexts.test_pr_links import post as link
from tests.platform.hub.contexts.test_pr_outcomes import idle, task_row
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.contexts.test_pulls_done import closed_by_system
from tests.platform.hub.tasks.support import audit_rows

TARGET = "/v1/device/pr-outcomes"
MERGED_AT = "2026-11-30T09:15:00.000Z"
WAITS = 21
"""The waits of a completing page (two items per task), counted on this change's head: before it a page waited 28 times
(the lock and each read under it, the attention derivation's reads one by one, a second lock of the tasks, the main
sessions and the core repositories one after the other). A page whose rule books more than `CLOSE_IN_REQUEST` tasks
waits once more: the `task` frames of the tasks it leaves `completing` are read together
(`contexts.store.mark_frames`). #1737 counts the statements outside the pipeline too (develop a00e28b1: 21 waits of
the pipeline and one statement outside it, 22) and reads the items' links with their kept outcomes in one statement
before the report, which asks for the central certificate only for an item no session of the device links: 21."""


class Waits:
    """The waits for the database of `completion.report` in the thread that runs it (the hub's worker thread), and of
    the request's first step before it, which reads the items' links and their kept outcomes for it
    (`completion.changes_an_outcome`, #1737): every wait of a pipeline (`TimedConnection.wait` while a pipeline is on,
    outside a statement) and every statement or command outside one (`TimedConnection.wait` without a pipeline)."""

    def __init__(self) -> None:
        self.inside = thread_state()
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
            if getattr(self.inside, "on", False) and not (connection.pipeline_on() and connection.inside_statement):
                self.count += 1
            return original(connection, *args, **kwargs)

        return counted


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Waits:
    found = Waits()
    monkeypatch.setattr(completion, "report", found.report(completion.report))
    monkeypatch.setattr(completion, "changes_an_outcome", found.report(completion.changes_an_outcome))
    monkeypatch.setattr(timing.TimedConnection, "wait", found.wait(timing.TimedConnection.wait))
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


@pytest.mark.parametrize("tasks", [3, 5, 12, 20])
def test_a_completing_page_waits_a_fixed_number_of_times(checkpoints: Checkpoints, waits: Waits, tasks: int) -> None:
    items, ids = completing_page(checkpoints, tasks, first=0)
    checkpoints.outbox.hub.clock.advance(1)
    response = checkpoints.client().post(TARGET, json={"items": items}, extensions=NOT_CONTRACT)
    assert response.status_code == 200, response.text
    assert {item["task"]["task_id"]: item["task"] for item in response.json()["items"]} == completing(set(ids))
    # the same number for 3 and 5 tasks, and one more for 12 and 20 (the frames of the tasks left `completing`): no
    # wait per task, and none more than the count of this change
    assert waits.count == WAITS + (tasks > completion.CLOSE_IN_REQUEST), waits.count


def test_the_tasks_beyond_the_requests_share_close_by_the_job_and_answer_closed(checkpoints: Checkpoints) -> None:
    """ADR-1191 section 4 (accept and return): a page whose rule books more than `CLOSE_IN_REQUEST` tasks closes the
    first of them by task ID and answers the others `open` with `waiting` `completing`, their outcomes stored; the job
    `contexts.pulls_done` closes those from the stored rows, each `completed` by the system with its `task.close`
    audit row, and the device's next report of the same page answers them `closed`."""
    tasks = completion.CLOSE_IN_REQUEST + 2
    items, ids = completing_page(checkpoints, tasks, first=200)
    checkpoints.outbox.hub.clock.advance(1)
    client = checkpoints.client()
    response = client.post(TARGET, json={"items": items})
    assert response.status_code == 200, response.text
    first = {item["task"]["task_id"]: item["task"] for item in response.json()["items"]}
    assert first == completing(set(ids))
    deferred = [task for task, found in first.items() if found["state"] == "open"]
    assert len(deferred) == 2
    assert all(task_row(checkpoints, task)["state"] != "closed" for task in deferred)
    assert jobs.pulls_done(context_of(checkpoints)) == 2
    assert all(closed_by_system(checkpoints, task) for task in ids)
    found = audit_rows(checkpoints.outbox.desk, "task.close")
    closes = {str(row[2]): (row[0], row[3]["by"], row[3]["reason"]) for row in found}
    assert {task: closes[task] for task in ids} == dict.fromkeys(ids, ("hub", "system", completion.REASON))
    again = client.post(TARGET, json={"items": items})
    assert again.status_code == 200, again.text
    assert {item["task"]["task_id"]: item["task"]["state"] for item in again.json()["items"]} == dict.fromkeys(
        ids, "closed"
    )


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
    # the two reads of the attention derivation that `read_inputs_all` sends unread, alone and sent: the same answer
    mains = [cast(UUID, session) for session in together[2].values()]
    with hub_pool.connection() as connection:
        assert urgency.held_sessions(connection, mains) == urgency.held_sessions_sent(connection, mains)() == set()
        assert watch.tasks_untold(connection, tasks, now=now) == watch.tasks_untold_sent(connection, tasks, now=now)()
