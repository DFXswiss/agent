"""U-HUB-storage (checkpoints): the retention of closed tasks and the superseded checkpoints of the backlog; the delete
repeats its condition, so an object that no longer meets it between the selection and the delete stays (HOT-37,
ADR-111 section 1)."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.storage import contexts, jobs
from agent_hub.storage.counts import Pruned
from tests.platform.hub.storage.support import Store


def superseded(store: Store, keep: int = 1, batch: int = 100) -> set[UUID]:
    with store.hub.pool.connection() as connection:
        return set(contexts.find(connection, contexts.superseded(keep), batch))


def closed(store: Store, days: int = 30, kind: str = "context") -> list[UUID]:
    with store.hub.pool.connection() as connection:
        return contexts.find(connection, contexts.closed(store.now() - timedelta(days=days), kind), 100)


def test_the_superseded_checkpoints_of_the_backlog(store: Store) -> None:
    task = store.task()
    first = store.session(task, age=120)
    second = store.session(task, age=60)
    old_one, old_two = store.checkpoint(first), store.checkpoint(first)
    newest = store.checkpoint(second)
    uploading = store.checkpoint(second, state="uploading")
    log = store.checkpoint(second, kind="log")
    alone = store.checkpoint(store.session())
    # the task keeps `keep` over its sessions, newest session first, within a session the newest object
    assert superseded(store, keep=1) == {old_one, old_two}
    assert superseded(store, keep=2) == {old_one}
    assert superseded(store, keep=3) == set()
    assert len(superseded(store, keep=1, batch=1)) == 1
    assert {newest, uploading, log, alone}.isdisjoint(superseded(store, keep=1))
    # a checkpoint pinned for a successor without its own stays (ADR-087 section 3)
    successor = store.session(task)
    store.execute("UPDATE hub.session SET restore_object = %s WHERE id = %s", old_two, successor)
    assert superseded(store, keep=1) == {old_one}
    store.checkpoint(successor)
    assert superseded(store, keep=1) == {old_one, old_two, newest}


def test_delete_counts_objects_and_bytes(store: Store) -> None:
    session = store.session(store.task(closed_days=40))
    objects = [store.checkpoint(session, size=size) for size in (10, 30)]
    rule = contexts.closed(store.now() - timedelta(days=30), "context")
    assert contexts.delete(store.hub.pool, rule, objects) == Pruned(2, 40)
    assert contexts.delete(store.hub.pool, rule, objects) == Pruned()  # gone meanwhile: nothing to count
    assert store.count("context_chunk") == 0


def test_a_task_reopened_between_the_selection_and_the_delete_keeps_its_checkpoint(store: Store) -> None:
    """Review HOT-37 no. 3: the delete checks "closed before the cutoff" again in the same statement."""
    task = store.task(closed_days=40)
    kept = store.checkpoint(store.session(task))
    gone = store.checkpoint(store.session(store.task(closed_days=40)))
    rule = contexts.closed(store.now() - timedelta(days=30), "context")
    found = closed(store)
    assert set(found) == {kept, gone}
    store.execute("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %s", task)  # a prompt reopens it
    assert contexts.delete(store.hub.pool, rule, found) == Pruned(1, 40)
    assert store.objects() == {kept}


def test_a_checkpoint_pinned_or_no_longer_superseded_before_the_delete_stays(store: Store) -> None:
    """Review HOT-37 no. 3: the superseded rule with `UNPINNED` is checked again in the delete."""
    task = store.task()
    session = store.session(task, age=60)
    first, second, third, fourth = (store.checkpoint(session) for _ in range(4))
    rule = contexts.superseded(2)
    found = sorted(superseded(store, keep=2))
    assert found == [first, second]
    successor = store.session(task)
    store.execute("UPDATE hub.session SET restore_object = %s WHERE id = %s", first, successor)  # pinned meanwhile
    store.execute("DELETE FROM hub.context_object WHERE id = %s", fourth)  # `second` is within the newest 2 now
    assert contexts.delete(store.hub.pool, rule, found) == Pruned()
    assert store.objects() == {first, second, third}
    store.execute("UPDATE hub.session SET restore_object = NULL WHERE id = %s", successor)
    assert contexts.delete(store.hub.pool, rule, found) == Pruned(1, 40)  # unpinned: `first` goes
    assert store.objects() == {second, third}


def test_the_logs_of_a_closed_task_go_after_30_days_whatever_the_checkpoints(store: Store) -> None:
    """HOT-37 part 2: the full outputs of test runs and work VM jobs go 30 days after closing; the addendum of
    2026-12-07 shortens only the checkpoints' window, and each rule names its own kind."""
    session = store.session(store.task(closed_days=40))
    log = store.checkpoint(session, kind="log", size=70)
    checkpoint = store.checkpoint(session, size=5)
    open_log = store.checkpoint(store.session(), kind="log")
    recent_log = store.checkpoint(store.session(store.task(closed_days=10)), kind="log")
    assert closed(store, kind="log") == [log]
    assert closed(store, kind="context") == [checkpoint]
    context_rule, log_rule = contexts.retention(store.now(), 7)
    assert log_rule == contexts.closed(store.now() - timedelta(days=contexts.LOG_CLOSED_DAYS), "log")
    assert context_rule == contexts.closed(store.now() - timedelta(days=7), "context")
    assert contexts.delete(store.hub.pool, context_rule, [log]) == Pruned()  # a log never meets the checkpoint rule
    assert contexts.delete(store.hub.pool, log_rule, [log, checkpoint]) == Pruned(1, 70)
    assert store.objects() == {open_log, recent_log, checkpoint}


def test_closed_tasks_lose_their_checkpoints_after_the_retention(
    store: Store, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert context.config.context_closed_days == 7
    long_closed = store.session(store.task(closed_days=8))
    store.checkpoint(long_closed, size=7)
    store.checkpoint(long_closed, state="uploading", size=0)
    log_kept = store.checkpoint(long_closed, kind="log", size=3)  # logs keep 30 days
    recently = store.checkpoint(store.session(store.task(closed_days=6)))
    old_log = store.checkpoint(store.session(store.task(closed_days=31)), kind="log", size=11)
    kept = {
        recently,
        log_kept,
        store.checkpoint(store.session(store.task(state="idle"))),
        store.checkpoint(store.session(store.task(state="failed"))),
    }
    # one batch per rule and pass: the complete checkpoint first (the older ID) with the old log, then the abandoned
    # upload
    monkeypatch.setattr(jobs, "RETENTION_BATCH", 1)
    assert jobs.context_retention(context) == Pruned(2, 18)
    assert old_log not in store.objects()
    assert jobs.context_retention(context) == Pruned(1, 0)
    assert store.objects() == kept
    assert caplog.messages == [
        "storage.context_retention objects=2 bytes=18",
        "storage.context_retention objects=1 bytes=0",
    ]
    caplog.clear()
    assert jobs.context_retention(context) == Pruned()
    assert caplog.messages == []
    # the setting moves the cut of the checkpoints, not of the logs
    shorter = replace(context, config=replace(context.config, context_closed_days=1))
    assert jobs.context_retention(shorter) == Pruned(1, 40)
    assert store.objects() == kept - {recently}
