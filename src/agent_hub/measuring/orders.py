"""What a device reads of the measuring VMs placed on it (ADR-2852).

- `listed`: the field `measuring` of its desired state, the job and the number of the placement alone. A job that is
  listed no more has ended or moved on, and the device ends its VM.
- `order`: what the VM has to do, which the device gets as the answer to its start of the job, once. It names the
  repository's code by GitHub's archive of the commit, which the VM downloads itself, and the rows to renew by their
  names. It carries no command: the repository describes at that commit how a row is measured and entered.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from agent_hub.centralbuilds.store import owners
from agent_hub.measuring import rules, settings, store

ARCHIVE = "https://codeload.github.com/{repo}/tar.gz/{head}"
SECONDS = 5280
"""The time limit of the VM's work, the largest of a test VM (ADR-1849)."""


def listed(connection: store.Connection, device: UUID) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id::text, attempts FROM hub.measuring_job WHERE device_id = %s AND state = 'placed'"
        " ORDER BY placed_at, id",
        (device,),
    ).fetchall()
    return [{"job_id": row[0], "placement": row[1]} for row in rows]


def order(connection: store.Connection, job_id: UUID) -> dict[str, Any] | None:
    """The order of a placed job; None when the organization's task bears no VM any more or the hub does not know the
    repository's name."""
    row = connection.execute(
        "SELECT j.kind, j.cores, j.run_id, j.org_id, m.head, r.full_name FROM hub.measuring_job j"
        " JOIN hub.measuring_run m ON m.id = j.run_id JOIN hub.core_repo r ON r.id = m.repo_id WHERE j.id = %s",
        (job_id,),
    ).fetchone()
    if row is None or row[5] is None:
        return None
    kind, cores, run_id, org_id, head, repo = row
    setting = settings.read(connection, org_id)
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return None
    return {
        **owner,
        "task_id": str(setting.task_id),
        "kind": kind,
        "cpus": cores,
        "timeout_seconds": SECONDS,
        "head": head,
        "url": ARCHIVE.format(repo=repo, head=head),
        "rows": [{"list": name, "entry": entry} for name, entry in store.open_rows(connection, job_id)],
        "results": [{"list": name, "line": line} for name, line in store.results(connection, run_id)]
        if kind == rules.ENTER
        else [],
    }
