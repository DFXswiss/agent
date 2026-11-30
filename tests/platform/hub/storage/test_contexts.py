"""U-HUB-storage (checkpoints): the retention of closed tasks and the superseded checkpoints of the backlog
(HOT-37, ADR-111 section 1)."""

from __future__ import annotations

import logging
from dataclasses import replace
from uuid import UUID

import pytest

from agent_hub.storage import contexts, jobs
from agent_hub.storage.counts import Pruned
from tests.platform.hub.storage.support import Store


def superseded(store: Store, keep: int = 1, batch: int = 100) -> set[UUID]:
    with store.hub.pool.connection() as connection:
        return set(contexts.superseded(connection, keep, batch))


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
    session = store.session()
    objects = [store.checkpoint(session, size=size) for size in (10, 30)]
    assert contexts.delete(store.hub.pool, objects) == Pruned(2, 40)
    assert contexts.delete(store.hub.pool, objects) == Pruned()  # gone meanwhile: nothing to count
    assert store.count("context_chunk") == 0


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
