"""Background jobs of the audit area (ADR-027 section 4): the hourly signed checkpoint of the audit head
(02-data-model.md section 2.9, `agent_hub.audit.checkpoint`), the summary rows of the events of `BATCHED_KINDS`
(`agent_hub.audit.eventbatch`, ADR-063 section 4) and the stored verification of the chain that
`GET /v1/orgs/{org}/audit/verify` answers (`agent_hub.audit.verification`, ADR-1191 section 4) and the kept counts
per workgroup (`agent_hub.audit.counts`, V54), first after one interval: until then the reads take the rows behind the
cursor from the audit itself.

The first runs every `CHECK_SECONDS` and writes a checkpoint of the current head when the newest checkpoint of the hub
key is at least `CHECKPOINT_INTERVAL` (one hour) old by the hub clock, or when there is none; a head that a checkpoint
already covers gets none (`write_checkpoint`). Checking often instead of sleeping an hour keeps the rhythm across
restarts: a hub that was down longer than an hour writes the missed checkpoint at its first check. Passes of several
hub processes are serialised by the advisory lock `CHECKPOINT_LOCK`, so one hour gets one checkpoint.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_core.signing import HubSigner
from agent_hub.audit import counts, verification
from agent_hub.audit.checkpoint import AuditCheckpoint, newest_checkpoint, write_checkpoint
from agent_hub.audit.eventbatch import INTERVAL_SECONDS, run_summary
from agent_hub.jobs import Job

CHECKPOINT_INTERVAL = timedelta(hours=1)
CHECK_SECONDS = 60.0
CHECKPOINT_LOCK = 742180103
"""Advisory lock of the checkpoint job (next to the migration, audit and platform-log locks 742180100-742180102)."""


def hourly_checkpoint(connection: psycopg.Connection[Any], signer: HubSigner, now: datetime) -> AuditCheckpoint | None:
    """Write the checkpoint that is due (module docstring); None when none is due or the head is covered."""
    with connection.transaction():
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (CHECKPOINT_LOCK,))
        newest = newest_checkpoint(connection, signer.key_id)
        if newest is not None and now - newest.published_at < CHECKPOINT_INTERVAL:
            return None
        return write_checkpoint(connection, signer, now)


def run_checkpoint(context: Any) -> AuditCheckpoint | None:
    """One pass of the job on the hub clock."""
    with context.pool.connection() as connection:
        return hourly_checkpoint(connection, context.signer, context.clock())


JOBS = [
    Job("audit.checkpoint", CHECK_SECONDS, run_checkpoint, initial_delay_seconds=CHECK_SECONDS),
    Job("audit.event_batch", INTERVAL_SECONDS, run_summary, initial_delay_seconds=INTERVAL_SECONDS),
    Job("audit.verify", verification.CHECK_SECONDS, verification.run_verify, initial_delay_seconds=CHECK_SECONDS),
    Job("audit.counts", counts.FOLD_SECONDS, counts.run_fold, initial_delay_seconds=counts.FOLD_SECONDS),
]
