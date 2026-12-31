"""The job of the registered operations sources (ADR-4755).

`ops.probe` (every `INTERVAL_SECONDS`): reads the public health routes of every live environment
(`agent_hub.opssources.probe`), stores the results, turns every result whose `stale_at` has passed grey
(`store.expire`) and, only when the news of a row changed, tells the open pages of the people with a platform role
after the commit. No connection and no transaction is held while the environments are read, so one that does not
answer holds up nothing but this pass. Without a registered environment the pass reads nothing outside the hub.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.opssources import probe, store

INTERVAL_SECONDS = 60.0


def run(context: Any) -> bool:
    """One pass of `ops.probe` (module docstring); whether the news of a row changed."""
    with transaction(context.pool) as connection:
        found = store.environments(connection)
    results = asyncio.run(probe.probe([str(source.origin) for source in found], context.clock)) if found else []
    with transaction(context.pool) as connection:
        now = context.clock()
        changed = 0
        for source, measured in zip(found, results, strict=True):
            changed += sum(store.put(connection, source.id, result, now) is True for result in measured)
        changed += store.expire(connection, now)
        users = store.readers(connection) if changed else []
    store.announce(users)
    return changed > 0


JOBS = (Job("ops.probe", INTERVAL_SECONDS, run),)
