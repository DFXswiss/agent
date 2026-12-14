"""Jobs of the storage area (ADR-027 section 4; HOT-37, ADR-111).

- `storage.context_retention` (hourly): removes the checkpoints of tasks closed more than
  `AGENT_HUB_CONTEXT_CLOSED_DAYS` ago (`agent_hub.storage.contexts`): a removed object moves to
  `hub.context_object_removed` (rule E-66), its chunks are deleted without a copy (migration
  `20261214104832_drop_unneeded_archives`; whether they go is open, ADR-111 addendum 2026-12-14), at most
  `RETENTION_BATCH` objects per pass, one object per transaction. A pass logs what it
  removed (`storage.context_retention objects=… bytes=…`).
- `storage.textfile` (every minute): writes `agent_hub.prom` with the database size per active task and the data
  volume's size and free bytes for the host's node_exporter (`agent_hub.storage.textfile`), only while
  `AGENT_HUB_TEXTFILE_DIR` is set.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any

from agent_hub.jobs import Job
from agent_hub.storage import contexts, textfile
from agent_hub.storage.counts import Pruned

LOG = logging.getLogger("agent_hub.storage")
RETENTION_INTERVAL_SECONDS = 3600.0
RETENTION_BATCH = 500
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


def write_textfile(context: Any) -> bool:
    """One pass of `storage.textfile` (module docstring); False while `AGENT_HUB_TEXTFILE_DIR` is not set."""
    directory = context.config.textfile_dir
    if directory is None:
        return False
    with context.pool.connection() as connection:
        textfile.write(connection, directory, time.time(), context.config.data_volume_dir)
    return True


JOBS = (
    Job("storage.context_retention", RETENTION_INTERVAL_SECONDS, context_retention, initial_delay_seconds=120.0),
    Job("storage.textfile", TEXTFILE_INTERVAL_SECONDS, write_textfile, initial_delay_seconds=30.0),
)
