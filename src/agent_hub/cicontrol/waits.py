"""The checks of the hub's own queue that wait for a device, for the CI tab of their task
(contracts/changes/CI-WAITS.md).

The check run of such a check is public and says nothing about the devices (CONTRIBUTING.md, "Which machines exist is
data of the hub"). The reason of each device stands here, for signed-in readers of the workgroup alone: `of_task` reads
what the job of the placements keeps (`agent_hub.ciplace.store`, "Why one of them waits").

`tell` sends the live frame `ci_waits` (03-api.md section 5) for each task whose list changed, after the commit of the
change (KONZEPT E-105): a check comes into the queue or its head ends (`agent_hub.cicontrol.jobs.plan`), a round places
it or keeps another reason (`agent_hub.ciplace.jobs`), its device refuses it (`agent_hub.ciplace.routes`). The frame has
no content, the page reads the list again."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.cicontrol")
FRAME = "ci_waits"
WAITING_MAX = 40
"""The most checks one answer names, the first of the queue; the answer says how many there are."""

_OF_TASK = (
    # the predicate of `ci_placement_open` named as it stands, so a generic plan uses that index as well
    "SELECT h.id::text, r.full_name, h.number, h.head_sha, c.name, p.cpus, p.created_at, p.waits, count(*) OVER ()"
    " FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id JOIN hub.ci_head h ON h.id = c.head_id"
    " JOIN hub.core_repo r ON r.id = h.repo_id"
    " WHERE p.state IN ('requested', 'placed', 'running') AND p.state = 'requested'"
    " AND h.task_id = %s AND h.wg_id = %s ORDER BY p.priority, p.created_at, p.id LIMIT %s"
)
_TASKS = (
    "SELECT DISTINCT org_id, wg_id, task_id FROM hub.ci_head WHERE id IN (SELECT unnest(%(heads)s::uuid[])"
    " UNION ALL SELECT c.head_id FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
    " WHERE p.id = ANY(%(placements)s::uuid[]))"
)


def of_task(connection: psycopg.Connection[Any], task: UUID, wg: UUID) -> dict[str, Any]:
    """The checks of the task that wait for a device, in the order of the queue, and how many there are."""
    rows = connection.execute(_OF_TASK, (task, wg, WAITING_MAX)).fetchall()
    return {"waiting": [_waiting(row) for row in rows], "waiting_total": int(rows[0][-1]) if rows else 0}


def _waiting(row: tuple[Any, ...]) -> dict[str, Any]:
    run, repo, number, sha, check, cpus, asked_at, waits, _total = row
    kept: Mapping[str, Any] = waits or {}
    since = kept.get("since")
    return {
        "run": run,
        "repo": repo,
        "number": number,
        "head_sha": sha,
        "check": check,
        "cpus": cpus,
        "asked_at": format_time(asked_at),
        "why": kept.get("why"),
        "since": None if since is None else format_time(datetime.fromisoformat(since)),
        "devices": [
            {"device_id": device, "reason": reason} for device, reason in sorted(kept.get("devices", {}).items())
        ],
    }


def tell(pool: Any, *, heads: Collection[UUID] = (), placements: Collection[str] = ()) -> None:
    """One frame for each task of these heads and placements. A failure is logged and never fails what was committed:
    a page also reads the list again after each reconnect."""
    if not heads and not placements:
        return
    try:
        with transaction(pool) as connection:
            found = connection.execute(_TASKS, {"heads": list(heads), "placements": list(placements)}).fetchall()
        for org, wg, task in found:
            publish(
                Audience("org", org), FRAME, {"org_id": str(org), "wg_id": str(wg), "task_id": str(task)}, wg_id=wg
            )
    except Exception:
        LOG.exception("cicontrol.waits not told")
