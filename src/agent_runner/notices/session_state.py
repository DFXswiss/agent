"""Observer of the guest's `session.state` records for a notice that waits for another prompt (`sessions.extensions`
`OBSERVERS`, ADR-032; `delivery.pending`). It runs in the journal page's transaction:

- `prompt_accepted` and `prompt_refused` of a prompt that keeps a list of jobs send `NOTIFY runner_notices`, so the
  daemon task `notices` fetches at once (`tasks.listen`, rule E-105). PostgreSQL delivers it after the commit, so that
  fetch always reads the acceptance or refusal, and drops it with a transaction rolled back. The runner's store tells
  which prompt may be waited for, not the daemon's memory: a wait can begin while the page commits.
- Every record tells the waits of the session whether it rests (`delivery.observed`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.notices import delivery
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import LocalSession

DECIDED = frozenset({"prompt_accepted", "prompt_refused"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_NOTIFY = (
    "SELECT pg_notify(%s, '') FROM runner.platform_prompt WHERE prompt_id = %s AND session_id = %s"
    " AND notice_covers IS NOT NULL AND notice_id IS NULL"
)
"""Only for a prompt of `delivery.COVERS_KEPT` (the primary key); a bound continuation holds no job of another one."""


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    prompt_id = body.get("prompt_id")
    decided = body.get("state") in DECIDED and isinstance(prompt_id, str) and _UUID_RE.fullmatch(prompt_id) is not None
    delivery.observed(journal.env.context, session, str(prompt_id) if decided else None)
    if decided:
        await conn.execute(_NOTIFY, (delivery.CHANNEL, prompt_id, session.id))


OBSERVERS = [StateObserver("notices.prompts", observe)]
