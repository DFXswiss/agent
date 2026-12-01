"""Inbox consumer of the text messages the starter of a local session writes in the browser (`session.input`, ADR-308
sections 6 and 7).
Only verified events arrive here (E1-E5: a user with write access to the workgroup at `lh`); `LocalSessions.type_input`
decides the rest."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.localsessions.adopt import manager_for


async def typed(context: Any, _conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    manager = manager_for(context)
    if manager is not None:
        await manager.type_input(event)


CONSUMERS = [Consumer("local-input", frozenset({"session.input"}), typed)]
