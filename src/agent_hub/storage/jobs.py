"""Jobs of the storage area (ADR-027 section 4; HOT-37, ADR-111).

- `storage.context_retention` (hourly): moves the checkpoints of tasks closed more than
  `AGENT_HUB_CONTEXT_CLOSED_DAYS` ago out of the live tables into their archives (`agent_hub.storage.contexts`; rule
  E-66), at most `RETENTION_BATCH` objects per pass, one object per transaction. A pass logs what it moved
  (`storage.context_retention objects=… bytes=…`).
- `storage.context_archive` (every ten minutes): removes the chunks that lie in the archive of removed contexts longer
  than 72 hours (`agent_hub.storage.archive`, ADR-3022).
- `storage.event_retention` (every minute): removes the events of the kinds `expired.KINDS` stored more than 14 days
  ago and the contents `expired.CONTENTS` names of operations that ended more than 14 days ago
  (`agent_hub.storage.expired`, ADR-3022), and tells the open pages after each commit (frame `contents_removed`).
- `storage.audit_wait_retention` (every minute): removes the waiting read rows that have had their place in the audit
  chain for a day (`agent_hub.storage.auditwait`, ADR-3022). These three work in short transactions, a bounded number
  per pass, and log what they removed.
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
from agent_hub.storage import archive, auditwait, contexts, expired, textfile
from agent_hub.storage.counts import Pruned

LOG = logging.getLogger("agent_hub.storage")
RETENTION_INTERVAL_SECONDS = 3600.0
RETENTION_BATCH = 500
ARCHIVE_INTERVAL_SECONDS = 600.0
EVENT_INTERVAL_SECONDS = 60.0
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


def context_archive(context: Any) -> Pruned:
    """One pass of `storage.context_archive` (module docstring)."""
    total = archive.prune(context.pool)
    if total.events:
        LOG.info("storage.context_archive chunks=%d bytes=%d", total.events, total.bytes)
    return total


def event_retention(context: Any) -> Pruned:
    """One pass of `storage.event_retention` (module docstring)."""
    now = context.clock()
    total = expired.prune(context.pool, now)
    total += expired.prune_onward(context.pool, now)
    if total.events:
        LOG.info("storage.event_retention events=%d bytes=%d", total.events, total.bytes)
    return total


def audit_wait_retention(context: Any) -> int:
    """One pass of `storage.audit_wait_retention` (module docstring)."""
    total = auditwait.prune(context.pool)
    if total:
        LOG.info("storage.audit_wait_retention rows=%d", total)
    return total


def write_textfile(context: Any) -> bool:
    """One pass of `storage.textfile` (module docstring); False while `AGENT_HUB_TEXTFILE_DIR` is not set."""
    directory = context.config.textfile_dir
    if directory is None:
        return False
    from agent_hub.deliveryledger import ledger  # noqa: PLC0415 - the ledger of ADR-2032 S1 imports the hub's clients

    hooks, expected = ledger.current_hooks(context.config), ledger.expected_hooks(context.config)
    with context.pool.connection() as connection:
        textfile.write(
            connection, directory, time.time(), context.config.data_volume_dir, hooks=hooks, expected=expected
        )
    return True


JOBS = (
    Job("storage.context_retention", RETENTION_INTERVAL_SECONDS, context_retention, initial_delay_seconds=120.0),
    Job("storage.context_archive", ARCHIVE_INTERVAL_SECONDS, context_archive, initial_delay_seconds=180.0),
    Job("storage.event_retention", EVENT_INTERVAL_SECONDS, event_retention, initial_delay_seconds=90.0),
    Job("storage.audit_wait_retention", EVENT_INTERVAL_SECONDS, audit_wait_retention, initial_delay_seconds=100.0),
    Job("storage.textfile", TEXTFILE_INTERVAL_SECONDS, write_textfile, initial_delay_seconds=30.0),
)
