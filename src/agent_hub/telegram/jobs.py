"""Jobs of the Telegram area (ADR-027 section 4): `telegram.inbox_expire` removes the sealed messages the hub holds for
agents with full access seven days after it stored them (ADR-5556, `agent_hub.telegram.inbox.expire`). Each pass
removes at most one batch in one short transaction, audited with the hub as actor."""

from __future__ import annotations

from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.telegram.inbox import expire

EXPIRE_INTERVAL_SECONDS = 300.0


def expire_inbox(context: Any) -> int:
    """One pass; the number of messages removed."""
    with transaction(context.pool) as connection:
        return expire(connection, context.clock())


JOBS = (Job("telegram.inbox_expire", EXPIRE_INTERVAL_SECONDS, expire_inbox),)
