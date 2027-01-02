"""The job of the registered operations sources (ADR-4755).

`ops.probe` (every `INTERVAL_SECONDS`): reads the public health routes of every live environment
(`agent_hub.opssources.probe`), stores the results, turns every result whose `stale_at` has passed grey
(`store.expire`), and every one that arrived in what is the future since the clock was set back (`store.withdraw`), and
tells the open pages of the platform admins after the commit whenever it stored or turned one, also a result that says
the same as before (`store.announce`). No connection and no transaction is held while the environments are read, so one
that does not answer holds up nothing but this pass. Without a registered environment the pass reads nothing outside the
hub.

**One source never ends the pass of the others.** A read that fails with an unexpected error and results that cannot
be stored are logged with the ID of the source and the kind of the error alone; its stored results stay and turn grey
in time, and the other sources and the expiry go on. So each source is stored in a transaction of its own.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.opssources import probe, store

LOG = logging.getLogger("agent_hub.opssources")
INTERVAL_SECONDS = 60.0


def _stored(context: Any, source: store.Source, measured: list[store.Result] | Exception) -> int:
    """How many results of one source were stored; an error ends only this source (module docstring)."""
    try:
        if isinstance(measured, Exception):
            raise measured
        with transaction(context.pool) as connection:
            now = context.clock()
            return sum(store.put(connection, source.id, result, now) for result in measured)
    except Exception as failure:  # its text could name the address: only its kind is logged
        LOG.error("ops.probe source=%s failed error=%s", source.id, type(failure).__name__)
        return 0


def run(context: Any) -> bool:
    """One pass of `ops.probe` (module docstring); whether it stored or turned a result."""
    with transaction(context.pool) as connection:
        found = store.environments(connection)
    results = asyncio.run(probe.probe([str(source.origin) for source in found], context.clock)) if found else []
    stored = sum(_stored(context, source, measured) for source, measured in zip(found, results, strict=True))
    with transaction(context.pool) as connection:
        now = context.clock()
        stored += store.withdraw(connection, now) + store.expire(connection, now)
        users = store.readers(connection) if stored else None
    store.announce(users)
    return stored > 0


JOBS = (Job("ops.probe", INTERVAL_SECONDS, run),)
