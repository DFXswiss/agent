"""Inbox consumers of the operation area (ADR-039): verified `settings.workgroup` and `operation.result` events.

The inbox checked E1-E5 (the author's right at `lh`: `wg:write` for settings, the author device assigned to the
workgroup for results) and decrypted the event. The consumers check the body shape (`settings.parse`,
`results.valid`) - a failure is refused and audited like every failed inbound check (`runner.inbound_rejected`,
source `setting` / `event`) - and keep the event as received with the author's signing key from the verified log at
`lh`. A duplicate that waits for its original finds a stored result at its next poll.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.operations import records, results, settings
from agent_runner.operations.register import TYPE_MAX, TYPE_RE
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
    await results.keep(
        conn,
        operation_id=str(event.header["ref"]),
        event_id=event.event_id,
        org_id=event.org_id,
        wg_id=event.scope_id,
        author_sig=_author_sig(context, event),
        sealed=event.sealed,
    )


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PARAMS_INVALID = "params_event_invalid"


def params_valid(header: Mapping[str, object], body: Mapping[str, Any]) -> bool:
    """An `operation.params` body names the operation of the header's `ref` and a well-formed type; the header names
    the task (`register.params_draft`; a header without a task carries `""`, which would fail the uuid column and
    stall the scope, so it is refused here)."""
    ref, task, op_type = header.get("ref"), header.get("task"), body.get("type")
    return (
        isinstance(ref, str)
        and _UUID_RE.fullmatch(ref) is not None
        and body.get("operation_id") == ref
        and isinstance(task, str)
        and _UUID_RE.fullmatch(task) is not None
        and isinstance(op_type, str)
        and len(op_type) <= TYPE_MAX
        and TYPE_RE.fullmatch(op_type) is not None
    )


async def keep_params(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    """Index the operation by task and type (`records.task_commits`); the parameters themselves are not kept."""
    if not params_valid(event.header, event.body):
        await _reject(context, conn, event, "event", PARAMS_INVALID)
        return
    await records.keep_task_operation(
        conn,
        operation_id=str(event.header["ref"]),
        event_id=event.event_id,
        org_id=event.org_id,
        wg_id=event.scope_id,
        task_id=str(event.header["task"]),
        op_type=str(event.body["type"]),
    )


CONSUMERS = [
    Consumer("operations.settings", frozenset({"settings.workgroup"}), keep_settings),
    Consumer("operations.results", frozenset({"operation.result"}), keep_result),
    Consumer("operations.params", frozenset({"operation.params"}), keep_params),
]
