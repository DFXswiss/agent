"""Observer of the guest's `session.state` records (`sessions.extensions` `OBSERVERS`, ADR-032; ADR-112 section 5): a
session in a final state gives back its session Mac, and the task Mac when no other session of the task is active
(`session_ended`, or `task_closed` when its task was closed). A paused session keeps its Mac: a box cannot be paused
like a VM; idle and expiry decide. The work itself runs in the background (the journal page's transaction)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.mac.service import existing
from agent_runner.sessions.extensions import StateObserver
from agent_runner.sessions.records import FINAL, LocalSession
from agent_runner.workvm.reconcile import closed_tasks

PENDING: set[asyncio.Task[Any]] = set()


async def observe(journal: Any, _conn: AsyncConnection[Any], session: LocalSession, body: Mapping[str, Any]) -> None:
    macs = existing(journal.env.context)
    if macs is None or body.get("state") not in FINAL:
        return
    closed = session.task_id in closed_tasks(getattr(journal.env, "desired", None) or {})
    task = asyncio.ensure_future(macs.session_ended(session, reason="task_closed" if closed else "session_ended"))
    PENDING.add(task)
    task.add_done_callback(PENDING.discard)


OBSERVERS = [StateObserver("mac.session_end", observe)]
