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
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.stream.publish import Audience, publish

LOG = logging.getLogger("agent_hub.cicontrol")
FRAME = "ci_waits"
WAITING_PAGE = 10
"""The checks of one page; the answer says where the next one goes on."""

_PLACE = (
    "SELECT p.priority, p.created_at FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
    " JOIN hub.ci_head h ON h.id = c.head_id WHERE p.id = %(before)s AND h.task_id = %(task)s AND h.wg_id = %(wg)s"
)
"""Where the check a page goes on behind stands in the queue, also once it has a device or is over. Its head says whose
it is: a placement that had ended before migration `20270101185500_ci_placement_task` names no task itself."""
_COLUMNS = "SELECT p.id, p.check_id, p.priority, p.created_at, p.cpus, p.waits FROM"
_OF_TASK = f"{_COLUMNS} hub.ci_placement p WHERE p.task_id = %(task)s AND p.wg_id = %(wg)s AND p.state = 'requested'"
_OF_RUN = (
    f"{_COLUMNS} hub.ci_head h JOIN hub.ci_check c ON c.head_id = h.id JOIN hub.ci_placement p ON p.check_id = c.id"
    " WHERE h.id = %(run)s AND h.task_id = %(task)s AND h.wg_id = %(wg)s"
    # the predicates of `ci_check_open` and `ci_placement_check` named as they stand
    " AND c.state IN ('queued', 'running') AND p.check_id IS NOT NULL AND p.state = 'requested'"
)
_BEHIND = " AND (p.priority, p.created_at, p.id) > (%(priority)s::smallint, %(asked_at)s::timestamptz, %(before)s)"


def _page(rows: str) -> str:
    return (
        f"WITH page AS MATERIALIZED ({rows} ORDER BY p.priority, p.created_at, p.id LIMIT %(count)s)"
        " SELECT page.id, h.id::text, r.full_name, h.number, h.head_sha, c.name, page.cpus, page.created_at, page.waits"
        " FROM page JOIN hub.ci_check c ON c.id = page.check_id JOIN hub.ci_head h ON h.id = c.head_id"
        " JOIN hub.core_repo r ON r.id = h.repo_id ORDER BY page.priority, page.created_at, page.id"
    )


_FIRST, _NEXT = _page(_OF_TASK), _page(_OF_TASK + _BEHIND)
"""A page begins at its place in `ci_placement_waiting`, the waiting checks of the task in the order of the queue, and
reads its own rows alone: neither the queue of the hub nor the other checks of the task make it longer
(`tests/platform/hub/contexts/test_lists_timing.py`). Each page is a statement of its own, since a condition that only
may hold (`before IS NULL OR …`) cannot be the start in an index. A check that waits has an open head: the end of a head
ends its placements (`store.end_head`)."""
_RUN_FIRST, _RUN_NEXT = _page(_OF_RUN), _page(_OF_RUN + _BEHIND)
"""The checks of one run are found by their head, and there are as few as its definition has."""
_TASKS = (
    "SELECT DISTINCT org_id, wg_id, task_id FROM hub.ci_head WHERE id IN (SELECT unnest(%(heads)s::uuid[])"
    " UNION ALL SELECT c.head_id FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
    " WHERE p.id = ANY(%(placements)s::uuid[]))"
)


@dataclass(frozen=True)
class Asked:
    """What a reader asks for: the checks of one `run` alone, and those behind the one with the ID `before`, the
    `waiting_next_before` of the page before."""

    run: UUID | None = None
    before: UUID | None = None


def of_task(connection: psycopg.Connection[Any], task: UUID, wg: UUID, asked: Asked) -> dict[str, Any]:
    """One page of the checks of the task that wait for a device, in the order of the queue. It names no number of them
    all: none is stored, and a request counts nothing for a page (KONZEPT E-101)."""
    given: dict[str, Any] = {"task": task, "wg": wg, "run": asked.run, "count": WAITING_PAGE + 1}
    statement = _FIRST if asked.run is None else _RUN_FIRST
    if asked.before is not None:
        given["before"] = asked.before
        found = connection.execute(_PLACE, given).fetchone()
        if found is None:
            raise HubError("request_invalid", detail={"pointers": ["/waiting_before"]})
        given |= {"priority": found[0], "asked_at": found[1]}
        statement = _NEXT if asked.run is None else _RUN_NEXT
    rows = connection.execute(statement, given).fetchall()
    page = rows[:WAITING_PAGE]
    return {
        "waiting": [_waiting(row) for row in page],
        "waiting_next_before": str(page[-1][0]) if len(rows) > len(page) else None,
    }


def _waiting(row: tuple[Any, ...]) -> dict[str, Any]:
    _id, run, repo, number, sha, check, cpus, asked_at, waits = row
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
            publish(Audience("org", org), FRAME, {"org_id": str(org), "wg_id": str(wg), "task_id": str(task)}, wg_id=wg)
    except Exception:
        LOG.exception("cicontrol.waits not told")
