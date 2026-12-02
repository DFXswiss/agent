"""Device events and the failure of a session (03-api.md sections 6.1 and 10, 04-crypto.md section 4.3).

- `session_event(conn, outbox, session, kind=..., body=..., ts=..., ref="")`: the outbox draft of a device-authored
  session event (wg scope of the session's workgroup, its task and session in the header, `ref` empty unless the kind
  needs one - `platform.read` names its read target, 04-crypto.md section 4.3 -, a fresh UUIDv7); it is sealed at the
  first push with the current workgroup key and the device key (`sync.seal`).
- `fail(conn, outbox, session_id, reason, at=..., details=...)`: the `failed` transition with its reason and, when it
  was a transition, the `session.status` event `{state: "failed", reason, details?}` so the chat shows how the session
  ended and - with `details` (`sessions.failure`) - why the guest refused it. Every failure path (start, journal,
  interrupted start, unreachable VM) uses it. A failed start (`START_FAILURES`) of a session that started from a
  checkpoint and never ran marks that checkpoint (`contexts.store.mark_restore_failed`), whichever path noticed it -
  also a guest that refused the request before it made a session, which writes no journal record: the next start of
  the task takes the reported emergency path instead of the same checkpoint (`contexts.restore`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts import store as contexts
from agent_runner.crypto.ids import uuid7
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession, Outbox
from agent_runner.sync.outbox import event_draft


async def session_event(
    conn: AsyncConnection[Any],
    outbox: Outbox,
    session: LocalSession,
    *,
    kind: str,
    body: Mapping[str, Any],
    ts: str,
    ref: str = "",
) -> None:
    draft = event_draft(
        id=uuid7(),
        org=session.org_id,
        scope="wg",
        scope_id=session.wg_id,
        wg=session.wg_id,
        task=session.task_id,
        session=session.id,
        kind=kind,
        ts=ts,
        body=body,
        ref=ref,
    )
    await outbox.enqueue(conn, "event", draft)


async def fail(
    conn: AsyncConnection[Any],
    outbox: Outbox,
    session_id: str,
    reason: str,
    *,
    at: str,
    fields: Mapping[str, object] | None = None,
    details: Mapping[str, object] | None = None,
) -> LocalSession | None:
    """`failed` with `reason` plus its `session.status` event; None when the session had already ended."""
    moved = await records.advance(conn, outbox, session_id, "failed", at=at, reason=reason, fields=fields)
    if moved is not None:
        status: dict[str, Any] = {"state": "failed", "reason": reason}
        if details:
            status["details"] = dict(details)
        await session_event(conn, outbox, moved, kind="session.status", body=status, ts=at)
        if reason in START_FAILURES and moved.depth == 0:
            await contexts.mark_restore_failed(conn, session_id)
    return moved


START_FAILURES = frozenset({"agent_start_failed", "sandbox_failed"})
"""Failures of a start that a checkpoint it restored may have caused (`contexts.restore.FAILED_START_REASONS`)."""
