"""Device events and the failure of a session (03-api.md sections 6.1 and 10, 04-crypto.md section 4.3).

- `session_event(conn, outbox, session, kind=..., body=..., ts=..., ref="")`: the outbox draft of a device-authored
  session event (wg scope of the session's workgroup, its task and session in the header, `ref` empty unless the kind
  needs one - `platform.read` names its read target, 04-crypto.md section 4.3 -, a fresh UUIDv7); it is sealed at the
  first push with the current workgroup key and the device key (`sync.seal`).
- `fail(conn, outbox, session_id, reason, at=..., details=...)`: the `failed` transition with its reason and, when it
  was a transition, the `session.status` event `{state: "failed", reason, details?}` so the chat shows how the session
  ended and - with `details` (`sessions.failure`) - why the guest refused it. Every failure path (start, journal,
  interrupted start, unreachable VM) uses it. A failed start (`contexts.store.START_FAILURES`) of a session that
  started from a checkpoint and never ran marks that checkpoint (`contexts.store.mark_restore_failed`), whichever path
  noticed it - also a guest that refused the request before it made a session, which writes no journal record: the
  next start of the task takes the reported emergency path instead of the same checkpoint (`contexts.restore`). To a
  hub that reads it (`reports_restore`) the `failed` transition of such a start names that checkpoint
  (`restored_object`), so the hub keeps the same rule on every device of the workgroup. A failure decided at the
  session's model (`failure.model_step`: the VM's golden lacks the guest change of its model, or the hub named no
  decision the model needs) does neither: it comes before the request reaches the guest, also when an earlier
  attempt of the same start restored the checkpoint (decisions/CLI-355.md decision 9, amendment of 2026-12-23).
  A failure with `model_not_allowed` (ADR-791: served across provider families - at a renewal, a start or a resume)
  marks the session `model_crossed`. The failure keeps its reason and, for a start refused for capacity, the refused
  resource (`details.capacity`) with the session (`failure_reason`, `failure_detail`): a parent's
  `get_subagent_result` names them (`subagents.retries`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts import store as contexts
from agent_runner.crypto.ids import uuid7
from agent_runner.sessions import failure, records
from agent_runner.sessions.records import LocalSession, Outbox
from agent_runner.sync.outbox import event_draft

CROSSED_REASON = "model_not_allowed"
"""A session served across provider families (ADR-791): its failure marks it (`runner.session.model_crossed`), so no
cached checkpoint of it is restored again (`contexts.store.crossed`), on whichever path it failed."""
DETAIL_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""The form of `runner.session.failure_detail` (migration `20261215151501_subagent_retry`)."""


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
    report_restore: bool = False,
) -> LocalSession | None:
    """`failed` with `reason` plus its `session.status` event; None when the session had already ended.
    `report_restore` (`reports_restore`): the hub reads `restored_object` of the transition."""
    extra: dict[str, object] = {}
    if reason == CROSSED_REASON:
        fields = {**(fields or {}), "model_crossed": True}
    # a failure decided at the session's model is no failed start from its checkpoint (`failure.model_step`)
    restore_failed = reason in contexts.START_FAILURES and not failure.model_step(details)
    if report_restore and restore_failed:
        restored = await contexts.unstarted_restore(conn, session_id)
        if restored is not None:
            extra["restored_object"] = restored
    moved = await records.advance(conn, outbox, session_id, "failed", at=at, reason=reason, fields=fields, extra=extra)
    if moved is not None:
        # the reason and the refused resource stay with the session: a parent's `get_subagent_result` names them
        # (`subagents.retries`); only with the transition, so an ended session keeps how it ended
        found = (details or {}).get("capacity")
        detail = found if isinstance(found, str) and DETAIL_RE.fullmatch(found) else None
        await conn.execute(
            "UPDATE runner.session SET failure_reason = %s, failure_detail = %s WHERE id = %s",
            (reason, detail, session_id),
        )
        moved = replace(moved, failure_reason=reason, failure_detail=detail)
        status: dict[str, Any] = {"state": "failed", "reason": reason}
        if details:
            status["details"] = dict(details)
        await session_event(conn, outbox, moved, kind="session.status", body=status, ts=at)
        if restore_failed and moved.depth == 0:
            await contexts.mark_restore_failed(conn, session_id)
    return moved


def reports_restore(env: Any) -> bool:
    """Whether the hub of the last desired state reads `restored_object` of a failed transition: a hub that sends
    `restore_reports: true` does (`agent_hub.contexts.start_failures`); an older hub would refuse the field."""
    return _announced(env, "restore_reports")


def reports_prompts(env: Any) -> bool:
    """Whether the hub of the last desired state reads `platform_prompt_id` of the transition with which a platform
    prompt begins a turn (`platform_prompt_reports: true`): it then knows that the session took the prompt, also when
    the notice's own report is lost."""
    return _announced(env, "platform_prompt_reports")


def _announced(env: Any, name: str) -> bool:
    desired = getattr(env, "desired", None)
    return isinstance(desired, Mapping) and desired.get(name) is True
