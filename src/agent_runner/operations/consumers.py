"""Inbox consumers of the operation area (ADR-039): verified `settings.workgroup` and `operation.result` events.

The inbox checked E1-E5 (the author's right at `lh`: `wg:write` for settings, the author device assigned to the
workgroup for results) and decrypted the event. The consumers check the signed time of settings
(`settings.signed_in_time`, `time_skew`) and the body shape (`settings.parse`, `results.valid`) - a failure is
refused and audited like every failed inbound check (`runner.inbound_rejected`, source `setting` / `event`) - and keep
the event as received with the author's signing key from the verified log at `lh`. A duplicate that waits for its
original finds a stored result at its next poll. The result of a `github.push` also saves the commits it names for the
sessions of its task on this device (`contexts.gittree.record_push_of_task`): the task may have moved to another device
before it pushed what it made here. Once that is committed the export loop asks those sessions again (`result_kept`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.contexts import gittree
from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.operations import results, settings
from agent_runner.orgs import audit
from agent_runner.orgs.book import book_for
from agent_runner.sync.runtime import runtime


def _author_sig(context: Any, event: VerifiedEvent) -> str:
    log = book_for(context).log(event.org_id)
    lh = event.header["lh"]
    assert log is not None
    assert isinstance(lh, int)
    return log.states[lh].principals[event.author].sig


async def _reject(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent, source: str, code: str) -> None:
    await audit.reject(
        context,
        cast(Any, runtime(context)),
        conn,
        source=source,
        code=code,
        target_kind="event",
        target_id=event.event_id,
    )


async def keep_settings(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    if not settings.signed_in_time(event.header["ts"], event.received_at):
        await _reject(context, conn, event, "setting", settings.TIME_SKEW)
        return
    try:
        settings.parse(event.body)
    except settings.SettingsInvalid:
        await _reject(context, conn, event, "setting", settings.INVALID)
        return
    await settings.keep(
        conn,
        org_id=event.org_id,
        wg_id=event.scope_id,
        event_id=event.event_id,
        scope_seq=event.scope_seq,
        author_sig=_author_sig(context, event),
        sealed=event.sealed,
    )


async def keep_result(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    if not results.valid(event.header, event.body):
        await _reject(context, conn, event, "event", results.INVALID)
        return
    kept = await results.keep(
        conn,
        operation_id=str(event.header["ref"]),
        event_id=event.event_id,
        org_id=event.org_id,
        wg_id=event.scope_id,
        author_sig=_author_sig(context, event),
        sealed=event.sealed,
    )
    found = results.pushed(event.header, event.body) if kept else None
    if found is not None:
        now = datetime.now(UTC)
        await gittree.record_push_of_task(
            conn, found.task_id, found.branch, found.commits, wg_id=event.scope_id, at=now
        )


def result_kept(context: Any, event: VerifiedEvent) -> None:
    """The result of a push is kept: the sessions here whose commits it saved are asked now (`gittree.saved`). A push of
    a task without a session here costs one round that finds nothing."""
    if results.valid(event.header, event.body) and results.pushed(event.header, event.body) is not None:
        gittree.saved(context)


CONSUMERS = [
    Consumer("operations.settings", frozenset({"settings.workgroup"}), keep_settings),
    Consumer("operations.results", frozenset({"operation.result"}), keep_result, committed=result_kept),
]
