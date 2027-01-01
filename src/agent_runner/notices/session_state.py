"""Observer of the guest's `session.state` records for a notice that waits for another prompt (`sessions.extensions`
`OBSERVERS`, ADR-032; `delivery.pending`). It runs in the journal page's transaction:

- `prompt_accepted` and `prompt_refused` of a prompt that keeps a list of jobs send `NOTIFY runner_notices`, so the
  daemon task `notices` fetches at once (`tasks.listen`, rule E-105). PostgreSQL delivers it after the commit, so that
  fetch always reads the acceptance or refusal, and drops it with a transaction rolled back. The runner's store tells
  which prompt may be waited for, not the daemon's memory: a wait can begin while the page commits. It also tells
  whether the record decided the prompt: the refusal of an earlier registration does not
  (`credentials.acting.prompt_refused`, whose observer runs before this one, `extensions.state_observers`).
- Every record tells the waits of the session whether it rests (`delivery.observed`), only once the page is committed
  (`VmJournal.after_commit`): a page rolled back changes no wait.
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
    " AND notice_covers IS NOT NULL AND notice_id IS NULL AND (accepted_at IS NOT NULL OR refused_at IS NOT NULL)"
)
"""Only for a decided prompt of `delivery.COVERS_KEPT` (the primary key): another notice may wait for it, or its report
may be open (`delivery.unreported`); a bound continuation holds no job of another one."""


async def observe(journal: Any, conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    prompt_id, decided = body.get("prompt_id"), None
    if body.get("state") in DECIDED and isinstance(prompt_id, str) and _UUID_RE.fullmatch(prompt_id) is not None:
        cursor = await conn.execute(_NOTIFY, (delivery.CHANNEL, prompt_id, session.id))
        decided = None if await cursor.fetchone() is None else prompt_id
    journal.after_commit(delivery.noted(journal.env.context, session, decided))


OBSERVERS = [StateObserver("notices.prompts", observe)]
