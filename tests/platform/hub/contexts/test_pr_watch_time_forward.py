"""U-HUB-contexts (PR-LIST-OPEN, Review 2 of #5068): the time `checked_at` of a link's kept watch state never moves
back. A writer takes its time before it holds the row's lock, so of two writers the one that locks later may carry the
older time; the frame `pr_watch` carries the stored time, and a page drops a frame whose time is before the one it
holds (`web/src/core/store/slices/pulls.ts`, `applyWatch`).

Red on the old state: every writer overwrote the stored time with its own, so the write that committed later left the
older time in the row and sent a frame the page dropped.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.contexts import linkstates
from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.encoding import parse_time
from agent_hub.db.pool import transaction
from agent_hub.pulls import linked as linked_pulls
from agent_hub.scheduler import signals as scheduler_signals
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts import test_pr_link_pull as named_side
from tests.platform.hub.contexts.support import Checkpoints, error, held_open
from tests.platform.hub.contexts.test_pr_involvement import TAG as NAMED_TAG
from tests.platform.hub.contexts.test_pr_link_pull import CoreOrg, core_org, fresh_budget, fresh_state, ops
from tests.platform.hub.contexts.test_pr_link_states import beside, close, watched
from tests.platform.hub.contexts.test_pr_stale_people import linked
from tests.platform.hub.contexts.test_pr_watch import TARGET, answer, item, report, scene
from tests.platform.hub.operations.support import Ops

__all__ = ["core_org", "fresh_budget", "fresh_state", "ops"]

pytestmark = without_auto_fix

STORED = "SELECT state, checked_at FROM hub.pr_link_watch WHERE tag = %s"


def send(checkpoints: Checkpoints, one: dict[str, Any]) -> tuple[int, Any]:
    """One report at the hub's time as it stands (`report` of `test_pr_watch` moves the clock itself)."""
    found = error(checkpoints.client(None).post(TARGET, json={"items": [one]}))
    scheduler_signals.wait()
    return found


def ahead(checkpoints: Checkpoints, link: str) -> datetime:
    """The link's watch row as a writer with a later time left it: an hour after the hub's time now."""
    later: datetime = checkpoints.outbox.hub.clock() + timedelta(hours=1)
    checkpoints.outbox.desk.execute("UPDATE hub.pr_link_watch SET checked_at = %s WHERE tag = %s", later, link)
    return later


def test_a_report_that_locks_the_row_later_with_the_older_time_leaves_the_newer_time(
    checkpoints: Checkpoints, published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two reports of one link in the reverse order of their times: the first took its time and is held before it locks
    the row, the second took a later time, stored `conflict` and committed. The first then stores `clean`: the row keeps
    the later time, and the frame of this later commit is not older than the one before it, so no page drops it."""
    scene(checkpoints)
    assert report(checkpoints, item("clean")) == (200, {"items": [answer()]})
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    entered, go, guard = threading.Event(), threading.Event(), threading.Lock()
    times: list[datetime] = []
    stored = hub_watch.report

    def held(*args: Any, **options: Any) -> Any:
        with guard:
            times.append(options["now"])
            first = len(times) == 1
        if first:  # the time is taken, no row of the watch is locked yet
            entered.set()
            assert go.wait(timeout=20)
        return stored(*args, **options)

    monkeypatch.setattr(hub_watch, "report", held)
    published.clear()
    with ThreadPoolExecutor(max_workers=1) as worker:
        hub.clock.advance(1)
        older = worker.submit(send, checkpoints, item("clean"))
        try:
            assert entered.wait(timeout=20)
            hub.clock.advance(1)
            assert send(checkpoints, item()) == (200, {"items": [answer()]})
            [(state, newer)] = desk.rows(STORED, item()["tag"])
            assert state == "conflict"
        finally:
            go.set()
        assert older.result(timeout=20) == (200, {"items": [answer()]})
    assert len(times) == 2
    assert times[0] < times[1] == newer  # the report that locked later carried the older time
    assert desk.rows(STORED, item()["tag"]) == [("clean", newer)]
    frames = [entry.data["watch"] for entry in published.items() if entry.frame == hub_watch.FRAME]
    assert [frame["state"] for frame in frames] == ["conflict", "clean"]
    assert parse_time(frames[1]["checked_at"]) >= parse_time(frames[0]["checked_at"])


def test_the_readers_end_of_a_closed_tasks_link_keeps_a_later_time(checkpoints: Checkpoints) -> None:
    """`watch.reader_ended` (job `contexts.pr_watch_outcomes`) opens a kept `closed` again at its own, older time: the
    state is stored, the later time of the row stays."""
    _first, second = beside(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE state <> 'closed'")
    [(repo,)] = desk.rows("SELECT repo_id FROM hub.core_pull WHERE number = 2")
    desk.execute("UPDATE hub.core_repo SET coordinated = true")
    watched(checkpoints, second, "closed")
    desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 2 WHERE tag = %s", repo, second)
    desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), %s, %s, 2, task_id, gen_random_uuid(), 'created', 'operation', now()"
        " FROM hub.pr_link WHERE tag = %s",
        checkpoints.scene.org,
        repo,
        second,
    )
    desk.execute("UPDATE hub.core_pull SET state = 'open', merged_at = NULL, closed_at = NULL WHERE number = 2")
    later = ahead(checkpoints, second)
    with hub.pool.connection() as connection, connection.transaction():
        settled = hub_watch.reader_ended(connection, now=hub.clock())
    assert [link for _org, _wg, _epoch, link in settled] == [second]
    assert desk.rows(STORED, second) == [("checking", later)]


def test_the_end_the_stored_states_settle_keeps_a_later_time(checkpoints: Checkpoints) -> None:
    """`linkstates.settle` (job `contexts.link_states`) stores the end of a closed task's link at its own, older time:
    the state is stored, the later time of the row stays."""
    task, _session = checkpoints.outbox.session()
    link, desk, hub = linked(checkpoints, task, 1), checkpoints.outbox.desk, checkpoints.outbox.hub
    held_open(checkpoints)
    watched(checkpoints, link, "clean")
    desk.execute("UPDATE hub.pr_link_pull SET state = 'merged' WHERE tag = %s", link)
    close(checkpoints, task)
    later = ahead(checkpoints, link)
    with hub.pool.connection() as connection:
        found = linkstates.settle(connection, UUID(checkpoints.scene.wg), {(1, link): "merged"}, hub.clock())
    assert found == [(1, link)]
    assert desk.rows(STORED, link) == [("merged", later)]


def test_the_end_the_named_pull_request_settles_keeps_a_later_time(ops: Ops, core_org: CoreOrg) -> None:
    """`agent_hub.pulls.linked.settle` (job `pulls.linked`) stores the end of a closed task's link at its own, older
    time: the state is stored, the later time of the row stays."""
    named_side.close(ops, named_side.scene(ops, core_org))
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', github_at = now(), read_at = now()")
    later: datetime = ops.hub.clock() + timedelta(hours=1)
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) VALUES (%s, 1, %s, 'clean',"
        " %s, %s) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = 'clean', checked_at = EXCLUDED.checked_at",
        ops.scene.wg,
        NAMED_TAG,
        later,
        later,
    )
    with transaction(ops.hub.pool) as connection:
        settled = linked_pulls.settle(connection, ops.hub.clock())
    assert NAMED_TAG in [row[2] for row in settled]
    assert ops.desk.rows(STORED, NAMED_TAG) == [("merged", later)]
