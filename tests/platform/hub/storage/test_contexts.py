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


def closed(store: Store, days: int = 30, kind: contexts.Kind = "context") -> list[UUID]:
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


def test_the_logs_and_the_checkpoints_of_a_closed_task_have_a_rule_each(store: Store) -> None:
    """HOT-37 part 2: the full outputs of test runs and work VM jobs follow the task's retention; since 2026-12-08
    (ADR-111 addendum) with their own days, so the rule of one kind never deletes an object of the other."""
    session = store.session(store.task(closed_days=40))
    log = store.checkpoint(session, kind="log", size=70)
    checkpoint = store.checkpoint(session, size=20)
    open_log = store.checkpoint(store.session(), kind="log")
    assert closed(store, kind="log") == [log]
    assert closed(store) == [checkpoint]
    rule = contexts.closed(store.now() - timedelta(days=30), "log")
    assert contexts.delete(store.hub.pool, rule, [log, checkpoint]) == Pruned(1, 70)
    assert store.objects() == {checkpoint, open_log}


def test_closed_tasks_lose_their_checkpoints_at_once_and_their_logs_after_the_retention(
    store: Store, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-111 addendum 2026-12-08, rule E-67: a closed task's checkpoints go with the next pass
    (`AGENT_HUB_CONTEXT_CLOSED_DAYS` 0), its logs after `AGENT_HUB_LOG_CLOSED_DAYS` (30) as before."""
    caplog.set_level(logging.INFO, logger="agent_hub.storage")
    context = store.hub.app.state.hub
    assert (context.config.context_closed_days, context.config.log_closed_days) == (0, 30)
    just_closed = store.session(store.task(closed_days=0.01))
    store.checkpoint(just_closed, size=7)
    store.checkpoint(just_closed, state="uploading", size=0)
    recent_log = store.checkpoint(just_closed, kind="log", size=5)
    store.checkpoint(store.session(store.task(closed_days=31)), kind="log", size=9)
    store.checkpoint(store.session(store.task(closed_days=2)), size=11)
    kept = {
        recent_log,
        store.checkpoint(store.session(store.task(state="idle"))),
        store.checkpoint(store.session(store.task(state="failed"))),
        store.checkpoint(store.session(store.task(state="working")), kind="log"),
    }
    everything = store.objects()
    # the settings move the cuts: with more days than the tasks are closed nothing goes
    waiting = replace(context, config=replace(context.config, context_closed_days=3, log_closed_days=40))
    assert jobs.context_retention(waiting) == Pruned()
    assert store.objects() == everything
    assert caplog.messages == []
    # one batch per kind and pass: the complete checkpoint first (the older ID) and the old log, then the abandoned
    # upload, then the checkpoint of the task closed two days ago
    monkeypatch.setattr(jobs, "RETENTION_BATCH", 1)
    assert jobs.context_retention(context) == Pruned(2, 16)
    assert jobs.context_retention(context) == Pruned(1, 0)
    assert jobs.context_retention(context) == Pruned(1, 11)
    assert store.objects() == kept
    assert caplog.messages == [
        "storage.context_retention kind=context objects=1 bytes=7",
        "storage.context_retention kind=log objects=1 bytes=9",
        "storage.context_retention kind=context objects=1 bytes=0",
        "storage.context_retention kind=context objects=1 bytes=11",
    ]
    caplog.clear()
    assert jobs.context_retention(context) == Pruned()
    assert caplog.messages == []
