"""The responsible task of a core pull request (ADR-1137 section 6): the clear task join of `hub.core_pull_task`.

The `pr_link` tags of ADR-608 are HMACs under workgroup keys the hub does not hold, so the hub joins a pull request of a
core repository to its task from three sources, the first that applies:

1. **Operation** (`link_operation`): a device's involvement row (`POST /v1/device/pr-involvement`, ADR-650) of a
   session of the organization of `AGENT_HUB_CORE_REPOS_ORG` carries `pull {repo, number}` in the clear for a
   repository the hub lists (`hub.core_repo`, not unlisted); the hub writes one `hub.core_pull_task` row with the
   session's task, the session, the operation, the row's role and the row's time (the hub's time of the operation's
   end), `source` `operation`, in the transaction of the new involvement row and under its ID (a replay writes
   neither). A repository the hub does not list (or no longer: the device's list may be older than the hub's) writes
   no such row; the involvement row is stored as before. A `pull` of a session outside that organization (or on a hub
   without it) is refused `400 request_invalid` at `/pull` (`check_pull`), so a device that breaks another
   organization's opaque tag is visible. The device learns the organization and the repositories from
   `GET /v1/device/core-repos` (`device_list`): the hub decides (E-76), the device only adds the field for a row of that
   organization and a repository on that list.
2. **Title** (`link_title`, `title_task`): a title that starts with the first 8 hex digits of a task ID of the
   organization and ` - ` (the convention of the organization's pull requests) names that task when exactly one task of
   the organization matches; `link_title` writes it as a row of `source` `title` (no role, session or operation) - the
   reader of the pull requests calls it whenever it writes a title (ADR-1137 section 3). The read applies the same match
   to the stored title of a pull request without any row, so the answer is the same before the reader wrote the row.
3. **None**: `responsible` answers None.

**The responsible task** (`responsible`; the owner's rule of 2026-12-14: the task that created it, else the newest open
task that pushed to it), the first that applies - `via` names it:

- `created`: the task of the newest row of role `created`, while that task is not closed;
- `working`: the newest open task with a row in a working role - the conflict watch's rule for the links of a closed
  task (`agent_hub.contexts.watch.WORKING_ROLES`, the task not closed, the newest row by `at`, then by ID); a `read`,
  `commented`, `reviewed`, `updated` or `merged` row alone never makes a task responsible;
- `created_closed`: the closed task of the newest `created` row (`living` false);
- `title`: the task of the newest `title` row, else the one task the stored title's prefix matches;
- none: None.

A row whose task no longer exists is skipped. The answer carries the task's ID, number, state, `last_activity_at` and
`living` (ADR-1035 section 6: the task is not closed and its newest main session has not ended), and how it was found
(`via`, `source`, `role`, `at`). One statement for any number of pull requests (the index `core_pull_task_pull`, the
primary key of `hub.task`), so the read routes of ADR-1137 section 7 stay one indexed query.

Privacy effect: for the core repositories only, the hub sees which task worked on which pull request; for every other
repository the link stays sealed as before (ADR-1137 section 8).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.sessions.derive import ENDING

Connection = psycopg.Connection[Any]
Pull = tuple[UUID, int]
"""A pull request of a core repository: `(hub.core_repo.id, number)`."""
TITLE_RE = re.compile(r"([0-9a-f]{8}) - ")
"""The task prefix of a title (matched at its start)."""
_PREFIX_SQL = "'^[0-9a-f]{8} - '"


def _bounds(prefix: str) -> tuple[str, str]:
    """The smallest and the greatest UUID whose text starts with `prefix` (8 hex digits)."""
    return f"{prefix}-0000-0000-0000-000000000000", f"{prefix}-ffff-ffff-ffff-ffffffffffff"


def device_list(connection: Connection, view: DeviceView, core_org: str | None) -> dict[str, Any]:
    """`GET /v1/device/core-repos`: the organization of `AGENT_HUB_CORE_REPOS_ORG` (`org_id`) and its listed core
    repositories (`owner/name`, lower case, sorted) for a device assigned to a workgroup of it - the device names a pull
    request in the clear only for a row of that organization; `org_id` null and an empty list for every other device
    or a hub without that organization. An alias without its mapping is no entry (no name to compare)."""
    org = None if core_org is None else view.org(core_org)
    if org is None or not org.wgs:
        return {"org_id": None, "repositories": []}
    rows = connection.execute(
        "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND full_name IS NOT NULL"
        " ORDER BY full_name",
        (core_org,),
    ).fetchall()
    return {"org_id": core_org, "repositories": [str(row[0]) for row in rows]}


def check_pull(core_org: str | None, org_id: UUID) -> None:
    """A device names a pull request in the clear only for a session of the core organization (module docstring,
    source 1): any other `pull` is `400 request_invalid` at `/pull`, before anything is stored."""
    if core_org is None or str(org_id) != core_org:
        raise HubError("request_invalid", detail={"pointers": ["/pull"]})


def link_operation(
    connection: Connection,
    *,
    org_id: UUID,
    task_id: UUID,
    session_id: UUID,
    operation_id: str,
    role: str,
    at: datetime,
    pull: tuple[str, int],
) -> bool:
    """Write the row of a new device's involvement row of the core organization (`check_pull`; module docstring,
    source 1), under the operation's ID like that row (so at most one per operation); True when it wrote it, False for
    a pull request of no listed core repository."""
    repo, number = pull
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL",
        (org_id, repo.lower()),
    ).fetchone()
    if found is None:
        return False
    connection.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'operation', %s)",
        (operation_id, org_id, found[0], number, task_id, session_id, operation_id, role, at),
    )
    return True


def title_task(connection: Connection, org_id: UUID | str, title: str) -> UUID | None:
    """The one task of the organization whose ID starts with the title's prefix (module docstring, source 2); None
    without a prefix or when no task or more than one match."""
    found = TITLE_RE.match(title)
    if found is None:
        return None
    low, high = _bounds(found.group(1))
    rows = connection.execute(
        "SELECT id FROM hub.task WHERE id BETWEEN %s AND %s AND org_id = %s LIMIT 2", (low, high, org_id)
    ).fetchall()
    return cast(UUID, rows[0][0]) if len(rows) == 1 else None


def link_title(connection: Connection, *, org_id: UUID, pull: Pull, title: str, now: datetime) -> UUID | None:
    """Write the title's task as a row of `source` `title` (module docstring, source 2) unless the newest title row of
    the pull request names it already; the task, or None when the title names none."""
    task_id = title_task(connection, org_id, title)
    if task_id is None:
        return None
    repo_id, number = pull
    newest = connection.execute(
        "SELECT task_id FROM hub.core_pull_task WHERE repo_id = %s AND number = %s AND source = 'title'"
        " ORDER BY at DESC, id DESC LIMIT 1",
        (repo_id, number),
    ).fetchone()
    if newest is None or newest[0] != task_id:
        connection.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, %s, %s, 'title', %s)",
            (uuid7(int(now.timestamp() * 1000)), org_id, repo_id, number, task_id, now),
        )
    return task_id


_WORKING = ", ".join(f"'{role}'" for role in WORKING_ROLES)
_NEWEST = (
    "LEFT JOIN LATERAL (SELECT x.task_id, x.role, x.at, xt.state <> 'closed' AS open FROM hub.core_pull_task x"
    " JOIN hub.task xt ON xt.id = x.task_id"
    " WHERE x.repo_id = w.repo_id AND x.number = w.number AND x.org_id = %(org)s AND {where}"
    " ORDER BY x.at DESC, x.id DESC LIMIT 1) {name} ON true"
)
"""The newest row of a pull request that `where` holds for (over `x` and its task `xt`), as `name`."""
RESPONSIBLE = (
    "WITH wanted(repo_id, number) AS (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]))"
    " SELECT w.repo_id, w.number, t.id, t.number, t.state, t.last_activity_at,"
    " COALESCE(k.via, CASE WHEN m.n = 1 THEN 'title' END), k.role, k.at,"
    " (SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1)"
    " FROM wanted w "
    + _NEWEST.format(name="c", where="x.source = 'operation' AND x.role = 'created'")
    + " "
    # the conflict watch's rule for the links of a closed task (`watch.WORKING_ROLES`, `watch._WATCHER`): the newest
    # row in a working role of a task that is not closed
    + _NEWEST.format(name="o", where=f"x.source = 'operation' AND x.role IN ({_WORKING}) AND xt.state <> 'closed'")
    + " "
    + _NEWEST.format(name="r", where="x.source = 'title'")
    + " LEFT JOIN LATERAL (SELECT z.task_id, z.via, z.role, z.at FROM (VALUES"
    " (1, CASE WHEN c.open THEN c.task_id END, 'created', c.role, c.at),"
    " (2, o.task_id, 'working', o.role, o.at),"
    " (3, c.task_id, 'created_closed', c.role, c.at),"
    " (4, r.task_id, 'title', NULL, r.at)) z(rank, task_id, via, role, at)"
    " WHERE z.task_id IS NOT NULL ORDER BY z.rank LIMIT 1) k ON true"
    " LEFT JOIN hub.core_pull p ON k.task_id IS NULL AND p.repo_id = w.repo_id AND p.number = w.number"
    f" AND p.org_id = %(org)s AND p.title ~ {_PREFIX_SQL}"
    " LEFT JOIN LATERAL (SELECT (array_agg(m.id))[1] AS id, count(*) AS n FROM (SELECT mt.id FROM hub.task mt"
    " WHERE mt.id BETWEEN (substr(p.title, 1, 8) || '-0000-0000-0000-000000000000')::uuid"
    " AND (substr(p.title, 1, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid AND mt.org_id = %(org)s LIMIT 2) m) m"
    " ON p.id IS NOT NULL"
    " LEFT JOIN hub.task t ON t.id = COALESCE(k.task_id, CASE WHEN m.n = 1 THEN m.id END)"
)
"""The responsible task of each wanted pull request (module docstring): `k` the first rule that applies - `c` the
newest `created` row (open, then closed), `o` the newest working row of an open task, `r` the newest title row -,
else `m` the title match of the stored pull request."""


def responsible(connection: Connection, org_id: UUID | str, pulls: Iterable[Pull]) -> dict[Pull, dict[str, Any] | None]:
    """The responsible task of each pull request of the organization (module docstring), None where no source names
    one: `{task_id, number, state, last_activity_at, living, via, source, role, at}` - `via` the rule that applied
    (`created`, `working`, `created_closed`, `title`), `source` `title` for `title` and `operation` otherwise; `role`
    null for `title`, `at` also for a title match without its row. For the read routes of ADR-1137 section 7."""
    wanted = sorted(set(pulls))
    if not wanted:
        return {}
    rows = connection.execute(
        RESPONSIBLE,
        {"repos": [repo for repo, _ in wanted], "numbers": [number for _, number in wanted], "org": org_id},
    ).fetchall()
    found: dict[Pull, dict[str, Any] | None] = {}
    for repo_id, number, task_id, task_number, state, activity, via, role, at, session_state in rows:
        found[(repo_id, number)] = (
            None
            if task_id is None
            else {
                "task_id": str(task_id),
                "number": None if task_number is None else int(task_number),
                "state": str(state),
                "last_activity_at": format_time(activity),
                "living": state != "closed" and session_state is not None and session_state not in ENDING,
                "via": via,
                "source": "title" if via == "title" else "operation",
                "role": role,
                "at": None if at is None else format_time(at),
            }
        )
    return found
