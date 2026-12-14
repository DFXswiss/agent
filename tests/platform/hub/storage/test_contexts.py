"""U-HUB-storage (checkpoints): the retention of closed tasks; the delete repeats its condition, so an object that no
longer meets it between the selection and the delete stays (HOT-37, ADR-111 section 1); a removed object moves to its
archive (rule E-66, migration 20261210092541_removed_archives) with its size, its chunks are deleted (owner's decision
of 2026-12-14, migration 20261214104832_drop_unneeded_archives)."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from uuid import UUID

import pytest

from agent_hub.storage import contexts, jobs
from agent_hub.storage.counts import Pruned
from tests.platform.hub.storage.support import Store


def closed(store: Store, days: int = 30) -> list[UUID]:
    with store.hub.pool.connection() as connection:
        return contexts.find(connection, contexts.closed(store.now() - timedelta(days=days)), 100)


def archived(store: Store) -> tuple[set[UUID], int]:
    """The archived objects and the sizes they name; their chunks are kept nowhere (no `hub.context_chunk_removed`)."""
    objects = {row[0] for row in store.rows("SELECT id FROM hub.context_object_removed")}
    sizes = store.rows("SELECT COALESCE(sum(size), 0) FROM hub.context_object_removed")
    assert store.rows("SELECT to_regclass('hub.context_chunk_removed')") == [(None,)]
    return objects, int(sizes[0][0])


def test_delete_counts_objects_and_bytes(store: Store) -> None:
    session = store.session(store.task(closed_days=40))
    objects = [store.checkpoint(session, size=size) for size in (10, 30)]
    rule = contexts.closed(store.now() - timedelta(days=30))
    assert contexts.delete(store.hub.pool, rule, objects) == Pruned(2, 40)
    assert contexts.delete(store.hub.pool, rule, objects) == Pruned()  # gone meanwhile: nothing to count
    assert store.count("context_chunk") == 0
    # rule E-66: both objects moved to their archive with their sizes; the chunks went by cascade, without a copy
    assert archived(store) == (set(objects), 40)


def test_a_task_reopened_between_the_selection_and_the_delete_keeps_its_checkpoint(store: Store) -> None:
    """Review HOT-37 no. 3: the delete checks "closed before the cutoff" again in the same statement."""
    task = store.task(closed_days=40)
    kept = store.checkpoint(store.session(task))
    gone = store.checkpoint(store.session(store.task(closed_days=40)))
    rule = contexts.closed(store.now() - timedelta(days=30))
    found = closed(store)
    assert set(found) == {kept, gone}
    store.execute("UPDATE hub.task SET state = 'working', closed_at = NULL WHERE id = %s", task)  # a prompt reopens it
    assert contexts.delete(store.hub.pool, rule, found) == Pruned(1, 40)
    assert store.objects() == {kept}
    assert archived(store) == ({gone}, 40)


def test_the_logs_of_a_closed_task_go_with_its_checkpoints(store: Store) -> None:
    """HOT-37 part 2: the full outputs of test runs and work VM jobs follow the task's retention."""
    session = store.session(store.task(closed_days=40))
    log = store.checkpoint(session, kind="log", size=70)
    open_log = store.checkpoint(store.session(), kind="log")
    assert closed(store) == [log]
    assert contexts.delete(store.hub.pool, contexts.closed(store.now() - timedelta(days=30)), [log]) == Pruned(1, 70)
    assert store.objects() == {open_log}
    assert store.rows("SELECT kind, size FROM hub.context_object_removed") == [("log", 70)]


def test_closed_tasks_lose_their_checkpoints_after_the_retention(
    store: Store, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert context.config.context_closed_days == 30
    long_closed = store.session(store.task(closed_days=31))
    store.checkpoint(long_closed, size=7)
    store.checkpoint(long_closed, state="uploading", size=0)
    recently = store.checkpoint(store.session(store.task(closed_days=29)))
    kept = {
        recently,
        store.checkpoint(store.session(store.task(state="idle"))),
        store.checkpoint(store.session(store.task(state="failed"))),
    }
    # one batch per pass: the complete checkpoint first (the older ID), then the abandoned upload
    monkeypatch.setattr(jobs, "RETENTION_BATCH", 1)
    assert jobs.context_retention(context) == Pruned(1, 7)
    assert jobs.context_retention(context) == Pruned(1, 0)
    assert store.objects() == kept
    assert caplog.messages == [
        "storage.context_retention objects=1 bytes=7",
        "storage.context_retention objects=1 bytes=0",
    ]
    caplog.clear()
    assert jobs.context_retention(context) == Pruned()
    assert caplog.messages == []
    # the setting moves the cut
    shorter = replace(context, config=replace(context.config, context_closed_days=1))
    assert jobs.context_retention(shorter) == Pruned(1, 40)
    assert store.objects() == kept - {recently}
    # rule E-66: the job is a move - all three objects are in the archive, in the order they went
    moved = store.rows("SELECT state, size FROM hub.context_object_removed ORDER BY removed_seq")
    assert moved == [("complete", 7), ("uploading", 0), ("complete", 40)]
