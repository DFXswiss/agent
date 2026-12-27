"""Outbox item `job_memory` (JOB-TIMELINE; 03-api.md section 6.1, 08-monitoring.md section 4.1): one row
`hub.job_memory` per ended job of a work VM, with the memory timeline its job helper sampled in the VM
and, from a helper that measures it, what the VM's disks did meanwhile (`disk`, JOB-DISK; NULL else).

The job's session is the one a work VM sample may name (`handlers_metrics.session_of_workvm`): it runs on the pushing
device, or - for the job of a CI check, which runs on the controller's device under the session that created the pull
request, wherever that session runs (spec 16 section 18.6) - it is a session of a workgroup the device is assigned to
that registered a pull-request link. An unknown session is `404 not_found`, any other `403 forbidden`. The same job
reported twice by the same device keeps its first row. The row is
plaintext monitoring data (IDs, times, byte counts, ratios), kept (E-66: the hub deletes no timeline).
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from agent_hub.outbox.base import ItemContext, moment
from agent_hub.outbox.bodies import JobMemoryBody
from agent_hub.outbox.handlers_metrics import session_of_workvm

INSERT = (
    "INSERT INTO hub.job_memory (device_id, job_id, run_id, workvm_id, session_id, started_at, ended_at, interval_ms,"
    " step_ms, peak_bytes, oom_kills, samples, disk)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, job_id) DO NOTHING"
)


def handle(item: ItemContext, body: JobMemoryBody) -> None:
    """Store the timeline (module docstring)."""
    session_of_workvm(item, str(body.session_id))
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
            None if body.disk is None else Jsonb(body.disk.model_dump()),
        ),
    )
