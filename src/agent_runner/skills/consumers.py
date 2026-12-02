"""Inbox consumer of the skills area (ADR-433 section 1): verified `settings.skills` events.

The inbox checked E1-E5 (the author is an admin of the organization at `lh`) and decrypted the event. The consumer
checks the body (`manifest.source_of`) and the target in `ref` (the organization or one of its workgroups is all the
hub lets through; anything that is not a UUID is refused) - a failure is refused and audited like every failed inbound
check (`runner.inbound_rejected`, source `setting`, code `settings_invalid`) - and keeps the event as received
(`skills.settings.keep`).
"""

from __future__ import annotations

import re
from typing import Any

from psycopg import AsyncConnection

from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.operations.consumers import _author_sig, _reject
from agent_runner.skills import settings
from agent_runner.skills.manifest import SkillError, source_of

INVALID = "settings_invalid"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


async def keep_skills(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    target = event.header.get("ref")
    try:
        source_of(event.body)
    except SkillError:
        target = None
    if not isinstance(target, str) or not _UUID_RE.fullmatch(target):
        await _reject(context, conn, event, "setting", INVALID)
        return
    await settings.keep(
        conn,
        org_id=event.org_id,
        target_id=target,
        event_id=event.event_id,
        scope_seq=event.scope_seq,
        author_sig=_author_sig(context, event),
        sealed=event.sealed,
    )


CONSUMERS = [Consumer("skills.settings", frozenset({"settings.skills"}), keep_skills)]
