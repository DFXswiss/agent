"""Outbox item `job_memory` (MEMORY-HEALTH; 03-api.md section 6.1, 08-monitoring.md section 4.1): one row
`hub.job_memory` per ended job of a work VM, with the memory timeline its job helper sampled in the VM.

The job's session must run on the pushing device (`device:session`; an unknown session is `404 not_found`, a session of
another device `403 forbidden`). The same job reported twice by the same device keeps its first row. The row is
plaintext monitoring data (IDs, times, byte counts, ratios), kept 90 days like the rollups
(`agent_hub.monitoring.rollup`).
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import JobMemoryBody

INSERT = (
    "INSERT INTO hub.job_memory (device_id, job_id, run_id, workvm_id, session_id, started_at, ended_at, interval_ms,"
    " step_ms, peak_bytes, oom_kills, samples) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, job_id) DO NOTHING"
)


def handle(item: ItemContext, body: JobMemoryBody) -> None:
    """Store the timeline (module docstring)."""
    session_on_device(item, body.session_id)
    item.connection.execute(
        INSERT,
        (
            item.device,
            body.job_id,
            body.run_id,
            body.workvm_id,
            body.session_id,
            moment(body.started_at),
            moment(body.ended_at),
            body.interval_ms,
            body.step_ms,
            body.peak_bytes,
            body.oom_kills,
            Jsonb([list(point) for point in body.samples]),
        ),
    )
