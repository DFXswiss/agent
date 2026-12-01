"""Inbox consumer of the text messages the starter of a local session writes in the browser (`session.input`, ADR-308
sections 6 and 7).
Only verified events arrive here (E1-E5: a user with write access to the workgroup at `lh`); `LocalSessions.type_input`
decides the rest. The person of the event is its author, or the user of an agent author at `lh` (ADR-082,
`OrgState.acting`): the starter's own-identity agent writes to the local session as the starter does (an agent is
never more and never less than its user, 11-agent-access.md section 6)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.localsessions.adopt import manager_for
from agent_runner.orgs.book import book_for


def acting_author(context: Any, event: VerifiedEvent) -> str:
    """The person of a verified event: the user of an agent author in the org's log at the event's `lh`, else the
    author."""
    lh = event.header.get("lh")
    state = book_for(context).state_at(event.org_id, lh) if isinstance(lh, int) else None
    return event.author if state is None else state.acting(event.author)


async def typed(context: Any, _conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    manager = manager_for(context)
    if manager is not None:
        await manager.type_input(event, acting_author(context, event))


CONSUMERS = [Consumer("local-input", frozenset({"session.input"}), typed)]
