"""Jobs of the storage area (ADR-027 section 4; HOT-37, ADR-111).

- `storage.context_retention` (hourly): deletes the checkpoints of tasks closed more than
  `AGENT_HUB_CONTEXT_CLOSED_DAYS` ago (`agent_hub.storage.contexts`), at most `RETENTION_BATCH` objects per pass, one
  object per transaction. A pass logs what it removed (`storage.context_retention objects=… bytes=…`).
- `storage.terminal_retention` (every 10 minutes): removes every stored terminal event the audit job has summarised
  (`agent_hub.storage.terminal`, rule E-46), logged as `storage.terminal_retention events=… bytes=…`.
- `storage.textfile` (every minute): writes `agent_hub.prom` with the database size per active task for the host's
  node_exporter (`agent_hub.storage.textfile`), only while `AGENT_HUB_TEXTFILE_DIR` is set.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from agent_hub.jobs import Job
from agent_hub.storage import contexts, terminal, textfile
from agent_hub.storage.counts import Pruned

LOG = logging.getLogger("agent_hub.storage")
RETENTION_INTERVAL_SECONDS = 3600.0
RETENTION_BATCH = 500
TERMINAL_INTERVAL_SECONDS = 600.0
TEXTFILE_INTERVAL_SECONDS = 60.0


def context_retention(context: Any) -> Pruned:
    """One pass of `storage.context_retention` (module docstring)."""
    rule = contexts.closed(context.clock() - timedelta(days=context.config.context_closed_days))
    with context.pool.connection() as connection:
        found = contexts.find(connection, rule, RETENTION_BATCH)
    total = contexts.delete(context.pool, rule, found)
    if total.events:
        LOG.info("storage.context_retention objects=%d bytes=%d", total.events, total.bytes)
    return total


def terminal_retention(context: Any) -> Pruned:
    """One pass of `storage.terminal_retention` (module docstring)."""
    total = terminal.prune_all(context.pool, context.clock())
    if total.events:
        LOG.info("storage.terminal_retention events=%d bytes=%d", total.events, total.bytes)
    return total


def write_textfile(context: Any) -> bool:
    """One pass of `storage.textfile` (module docstring); False while `AGENT_HUB_TEXTFILE_DIR` is not set."""
    directory = context.config.textfile_dir
    if directory is None:
        return False
    with context.pool.connection() as connection:
        textfile.write(connection, directory, time.time())
    return True


JOBS = (
    Job("storage.context_retention", RETENTION_INTERVAL_SECONDS, context_retention, initial_delay_seconds=120.0),
    Job("storage.terminal_retention", TERMINAL_INTERVAL_SECONDS, terminal_retention, initial_delay_seconds=180.0),
    Job("storage.textfile", TEXTFILE_INTERVAL_SECONDS, write_textfile, initial_delay_seconds=30.0),
)
