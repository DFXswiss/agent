"""What a device reads of the measuring VMs placed on it (ADR-2852).

- `listed`: the field `measuring` of its desired state, the job and the number of the placement alone. A job that is
  listed no more has ended or moved on, and the device ends its VM.
- `order`: what the VM has to do, which the device gets as the answer to its start of the job, once. It names the task
  and session the placement was made for, the measured commit, whose source the device asks for once its VM is there
  (`agent_hub.measuring.sources`), and the rows to renew by their names. It carries no command: the repository describes
  at that commit how a row is measured and entered.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.db import kept
from agent_hub.measuring import rules, store

SECONDS = 5280
"""The time limit of the VM's work, the largest of a test VM (ADR-1849)."""


def listed_read(device: UUID) -> kept.Read:
    """The read of `listed`."""
    return kept.Read(
        "SELECT id::text, attempts FROM hub.measuring_job WHERE device_id = %s AND state = 'placed'"
        " ORDER BY placed_at, id",
        (device,),
    )


def listed(connection: store.Connection, device: UUID) -> list[dict[str, Any]]:
    return [{"job_id": row[0], "placement": row[1]} for row in kept.rows(connection, listed_read(device))]


def order(connection: store.Connection, job_id: UUID, *, first: bool) -> dict[str, Any] | None:
    """The order of a placed job, for the session its placement was made for: the device was chosen among those that
    serve its workgroup. A repeated start gets the same order. None when the hub does not know the repository's name,
    or when at the `first` start the organization's VMs belong to another task by now or to none: then the job is placed
    again."""
    row = connection.execute(
        "SELECT j.kind, j.cores, m.head, r.full_name, j.org_id::text, s.wg_id::text, s.task_id::text,"
        " s.id::text, b.task_id::text FROM hub.measuring_job j JOIN hub.measuring_run m ON m.id = j.run_id"
        " JOIN hub.core_repo r ON r.id = m.repo_id JOIN hub.session s ON s.id = j.session_id"
        " LEFT JOIN hub.measuring_setting b ON b.org_id = j.org_id WHERE j.id = %s",
        (job_id,),
    ).fetchone()
    if row is None or row[3] is None:
        return None
    kind, cores, head, _repo, org_id, wg_id, task_id, session_id, set_task = row
    if first and set_task != task_id:
        return None
    return {
        "org_id": org_id,
        "wg_id": wg_id,
        "task_id": task_id,
        "session_id": session_id,
        "kind": kind,
        "cpus": cores,
        "timeout_seconds": SECONDS,
        "head": head,
        "rows": [{"list": name, "entry": entry} for name, entry in store.open_rows(connection, job_id)],
        "results": [{"list": name, "line": line} for name, line in store.results(connection, job_id)]
        if kind == rules.ENTER
        else [],
    }
