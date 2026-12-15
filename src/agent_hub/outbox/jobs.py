"""Jobs of the outbox area (ADR-027 section 4): pruning of old outbox receipts (ADR-030; HOT-37, ADR-111 section 3).

A receipt only answers a resend of its item: the runner resends only what it has not seen acknowledged, and the
acknowledged position of a device is `device_stream.last_origin_seq`. `outbox.prune_receipts` runs every 10 minutes
and deletes the receipts older than `RECEIPT_RETENTION` (1 h; 7 days before HOT-37) below that position - the receipt
at the position stays - in batches of `PRUNE_BATCH`, each its own short transaction. A resend of a pruned `origin_seq`
is answered `replayed` (`agent_hub.outbox.process`). A pruned receipt is deleted without a copy: the resend check reads
only the live table (owner's decision B of 2026-12-14, migration `20261214164822_narrow_archives` dropped the copy
trigger); `hub.outbox_receipt_removed` keeps the receipts archived before (`20261215011719_empty_six_archives`
emptied it on 2026-12-15, #1256, the owner's decision of 2026-12-15) until the class `receipt-archive` removes them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.jobs import Job

RECEIPT_RETENTION = timedelta(hours=1)
PRUNE_INTERVAL_SECONDS = 600.0
PRUNE_BATCH = 10_000


def prune_batch(connection: psycopg.Connection[Any], cutoff: datetime, batch: int) -> int:
    """Delete at most `batch` receipts older than `cutoff` below their device's position; how many."""
    return int(
        connection.execute(
            "DELETE FROM hub.outbox_receipt WHERE ctid IN (SELECT r.ctid FROM hub.outbox_receipt r"
            " JOIN hub.device_stream s ON s.device_id = r.device_id"
            " WHERE r.received_at < %s AND r.origin_seq < s.last_origin_seq LIMIT %s)",
            (cutoff, batch),
        ).rowcount
    )


def prune_receipts(context: Any, batch: int = PRUNE_BATCH) -> int:
    """Delete the old receipts batch by batch; returns how many were deleted."""
    cutoff = context.clock() - RECEIPT_RETENTION
    total = 0
    while True:
        with context.pool.connection() as connection, connection.transaction():
            deleted = prune_batch(connection, cutoff, batch)
        total += deleted
        if deleted < batch:
            return total


JOBS = (Job("outbox.prune_receipts", PRUNE_INTERVAL_SECONDS, prune_receipts, initial_delay_seconds=60.0),)
