"""What this device proves about a main session at rest (ADR-4681 section 8): whether git holds every file of it, and
whether a person's terminal is attached to it.

The hub closes a task by itself only when a close loses nothing: it stops the sessions, and the device then removes
their files. So for each main session whose turn ended (`context_session.turn_ended`) the export loop sends the outbox
audit `session.rest {workspace, terminal}` once per rest and again when an answer changes:

- `workspace`: the newest answer of this rest (`context_session.workspace_state`). `git` when git holds everything (also
  an empty workspace), `git_unsaved` when there are files or commits git does not hold, `unknown` when no request of
  this rest answered it. A checkpoint answers it, and so does a guest that refuses the export for its conversation
  alone (none, no complete turn, over its limit; `checkpoint.WORKSPACE_CAUSES`). A later request without an answer (the
  VM is gone) takes none away. While the first request of the rest is due nothing is sent, and one that was `dropped`
  without an answer is made again every `AGAIN`;
- `terminal`: whether a terminal is attached now or was since the round before (`terminal.attached`). An attached one is
  reported at once, also while a checkpoint is due (`workspace` is `unknown` then). When it is gone a new checkpoint is
  due, because the person may have changed files, and the report after it says so. The last report is kept in the store,
  so a terminal that a restart of the daemon ended is noticed as well.

`context_session.rest_reported` keeps the last report. The end of a turn and the prompt that opens the next one clear it
(`store.turn_ended`, `store.working_since`). A session that rested before this runner has none, so it is reported in the
first rounds after the update. Only the newest main session of a task on this device is reported, at most `LIMIT` in one
round, the latest first. The report goes only to a hub that names `contexts.api` of at least `REST_API`: an older one
would reject it, and the session would never be reported again.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts import store
from agent_runner.contexts.env import ContextEnv, audit_body
from agent_runner.terminal import attached

ACTION = "session.rest"
REST_API = 3
"""The `contexts.api` of the desired state from which a hub takes `session.rest`."""
LIMIT = 32
GIT, UNSAVED, UNKNOWN = "git", "git_unsaved", "unknown"
TERMINAL = "+terminal"
"""The end of a kept report (`rest_reported`) that named an attached terminal."""
AGAIN = timedelta(hours=1)
"""How long after a request that was dropped without an answer the next one is made (`store.mark_unanswered`)."""
_STATE = f"COALESCE(c.workspace_state, '{UNKNOWN}')"
_RESTING = (
    f"SELECT c.session_id::text, c.task_id::text, c.org_id::text, c.wg_id::text, c.due_at IS NOT NULL, {_STATE},"
    " c.rest_reported FROM runner.context_session c JOIN runner.session s ON s.id = c.session_id"
    " WHERE c.turn_ended AND s.depth = 0 AND s.state IN ('idle', 'suspended', 'stopped', 'failed')"
    " AND (((c.due_at IS NULL OR c.workspace_state IS NOT NULL)"
    f" AND c.rest_reported IS DISTINCT FROM {_STATE})"
    " OR s.id = ANY(%(attached)s::uuid[]))"
    " AND s.id = (SELECT n.id FROM runner.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
    " ORDER BY c.last_at DESC NULLS LAST, c.session_id LIMIT %(limit)s"
)
"""The resting sessions with something to report: one whose answer differs from the last report (a report with a
terminal always does), and every one with a terminal attached."""


@dataclass(frozen=True)
class Resting:
    """One row of `_RESTING`."""

    session_id: str
    task_id: str
    org_id: str
    wg_id: str
    due: bool
    workspace: str
    reported: str | None


def takes(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub names `contexts.api` of at least `REST_API` in its desired state."""
    found = None if desired is None else desired.get("contexts")
    api = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(api, int) and not isinstance(api, bool) and api >= REST_API


async def resting(conn: AsyncConnection[Any], attached_now: frozenset[str]) -> list[Resting]:
    """The sessions this round looks at (`_RESTING`)."""
    cur = await conn.execute(_RESTING, {"attached": sorted(attached_now), "limit": LIMIT})
    return [Resting(*row) for row in await cur.fetchall()]


async def _keep(conn: AsyncConnection[Any], session_id: str, reported: str) -> None:
    await conn.execute(
        "UPDATE runner.context_session SET rest_reported = %s WHERE session_id = %s", (reported, session_id)
    )


async def round(env: ContextEnv) -> int:
    """Report the resting sessions whose answer changed (module docstring); returns how many reports were enqueued."""
    if not takes(env.sessions.desired):
        return 0
    seen = attached.touched(attached.CONTEXTS)
    sent = 0
    async with env.sessions.transaction() as conn:
        for row in await resting(conn, seen):
            terminal = row.session_id in seen
            if not terminal and row.reported is not None and row.reported.endswith(TERMINAL):
                # the terminal is gone: what the person did there is in no checkpoint yet
                at = env.now()
                await store.forget_rest(conn, row.session_id)
                await store.mark_due(
                    conn, session_id=row.session_id, task_id=row.task_id, org_id=row.org_id, wg_id=row.wg_id, at=at
                )
                env.wake.set()
                continue
            report = row.workspace + (TERMINAL if terminal else "")
            if report == row.reported:
                continue
            body = audit_body(
                action=ACTION,
                result="ok",
                task_id=row.task_id,
                session_id=row.session_id,
                detail={"workspace": row.workspace, "terminal": terminal},
            )
            await env.sessions.outbox.enqueue(conn, "audit", body)
            await _keep(conn, row.session_id, report)
            sent += 1
        if await store.mark_unanswered(conn, at=env.now(), after=AGAIN):
            env.wake.set()
    return sent
