"""The responsible task of a core pull request (ADR-1137 section 6): the clear task join of `hub.core_pull_task`.

The `pr_link` tags of ADR-608 are HMACs under workgroup keys the hub does not hold, so the hub joins a pull request of a
core repository to its task from three sources, the first that applies:

1. **Operation** (`link_operation`): a device's involvement row (`POST /v1/device/pr-involvement`, ADR-650) of a
   session of the organization of `AGENT_HUB_CORE_REPOS_ORG` carries `pull {repo, number}` in the clear for a
   repository the hub lists (`hub.core_repo`, not unlisted); the hub writes one `hub.core_pull_task` row with the
   session's task, the session, the operation, the row's role and the row's time (the hub's time of the operation's
   end), `source` `operation`, in the transaction of the new involvement row and under its ID (a replay writes
   neither; an adoption that turns out to be the creation writes one more row of role `created` under an ID of its own,
   as the rows are never changed). A repository the hub does not list (or no longer: the device's list may be older
   than the hub's) writes no such row; the involvement row is stored as before. A `pull` of a session outside that
   organization (or on a hub without it) is refused `400 request_invalid` at `/pull` (`check_pull`), so a
   device that breaks another organization's opaque tag is visible. The device learns the organization and the
   repositories from `GET /v1/device/core-repos` (`device_list`): the hub decides (E-76), the device only adds the
   field for a row of that organization and a repository on that list. The list also names every repository the
   organization's installation reaches (ADR-1316 D-2): the `pull` of such a row writes no task link here, the hub only
   keeps the pull request with the row's tag (`agent_hub.pulls.linked.name`), so a link of it leaves the open
   list once it ended.
2. **Title** (`link_title`, `title_task`): a title that starts with the first 8 hex digits of a task ID of the
   organization and ` - ` (the convention of the organization's pull requests) names that task when exactly one task of
   the organization matches; `link_title` writes it as a row of `source` `title` (no role, session or operation),
   only for a coordinated repository (one the hub reads only for the overview of ADR-1516 links no task) - the
   writers of the pull requests (`agent_hub.pulls.store.write_pull` of the reader, `agent_hub.pulls.handoff.write_pull`
   of the hand-off, ADR-1137 section 3) call it in their transaction when they write a new pull request or a changed
   title, after `lock_claims`. The read applies the same match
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
primary key of `hub.task`); the read routes of ADR-1137 section 7 join the same rule (`responsible_join`) into their
one indexed statement (`agent_hub.pulls.read`), so the list and one pull request answer exactly this task. Their
filter `task=none` (`none_where`) answers the same without finding the task: a pull request whose links make a rule
name a task (`hub.core_pull.claimed`, kept by the database) always has one, so it looks only at the titles of the
others.

Privacy effect: for the core repositories only, the hub sees which task worked on which pull request; for every other
repository the hub keeps, by ADR-1316 D-2, only the pull request of a tag (`hub.pr_link_pull`, `agent_hub.pulls.linked`)
and writes no task link (ADR-1137 section 8).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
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


DEVICE_LIST_MAX = 1000
"""The most repositories `device_list` names (the contract's bound, as many as the installation's scope reads)."""
NAMED_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}")
"""A repository as the hub names and keeps it: `owner/name` in lower case (`hub.pr_link_pull.repo`)."""


INSTALLED_FRESH_S = 3600
"""How long the installation's list of repositories (`hub.installation_reach`) counts as fresh after GitHub's last
answer: the synchronizer asks again every `github_access.INSTALLED_SECONDS`, so an older list means it failed or has
not run for an hour."""


def device_list(
    connection: Connection, view: DeviceView, core_org: str | None, now: datetime, *, all_repositories: bool = False
) -> dict[str, Any]:
    """`GET /v1/device/core-repos`: the organization of `AGENT_HUB_CORE_REPOS_ORG` (`org_id`) and its listed core
    repositories (`owner/name`, lower case, sorted) for a device assigned to a workgroup of it - the device names a pull
    request in the clear only for a row of that organization; `org_id` null and an empty list for every other device
    or a hub without that organization. An alias without its mapping is no entry (no name to compare). The list adds
    every repository the organization's installation reaches (ADR-1316 D-2) as the hub's synchronizer last kept it
    (`hub.installation_reach`, `agent_hub.pulls.linked.keep_installed`), only while that answer is fresher than
    `INSTALLED_FRESH_S`: while it is stale or missing the device gets the core repositories alone, as before D-2, so it
    names no other pull request until the hub knows again what its installation reaches. The list stays at most
    `DEVICE_LIST_MAX` names (beyond that the core repositories are kept first), sorted. Those of the installation that
    are no core repository the answer names again in `reached` (sorted; absent while there is none), so the device
    treats them as outside the core repositories for `all_repositories` and names their head as for any other.
    `all_repositories` (switch `pull_records_all_repositories` with `pull_records`, `agent_hub.records.outside`): the
    answer adds `all_repositories: true` for every device, so the device names `pull {repo, number, head_sha}` also for
    the creation of and the push to a pull request outside that list; without it the field is absent, as an older hub
    answers."""
    extra: dict[str, Any] = {"all_repositories": True} if all_repositories else {}
    org = None if core_org is None else view.org(core_org)
    if org is None or not org.wgs:
        return {"org_id": None, "repositories": [], **extra}
    rows = connection.execute(
        "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL AND full_name IS NOT NULL"
        " AND coordinated ORDER BY full_name",
        (core_org,),
    ).fetchall()
    core = [str(row[0]) for row in rows]
    kept = connection.execute(
        "SELECT repos FROM hub.installation_reach WHERE org_id = %s AND read_at >= %s",
        (core_org, now - timedelta(seconds=INSTALLED_FRESH_S)),
    ).fetchone()
    installed: list[str] = [] if kept is None else [str(name) for name in kept[0]]
    reached = {name for name in installed if NAMED_RE.fullmatch(name)} - set(core)
    more = sorted(reached)[: max(0, DEVICE_LIST_MAX - len(core))]
    if more:
        extra["reached"] = more
    return {"org_id": core_org, "repositories": sorted(core + more), **extra}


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
    pull_id: int | None = None,
    row_id: str | None = None,
) -> bool:
    """Write the row of a new device's involvement row of the core organization (`check_pull`; module docstring,
    source 1), under the operation's ID like that row, or under `row_id` for the creation an adoption turned out to be
    (`contexts.involvement`, "An adoption that turns out to be the creation"); True when it wrote it, False for a pull
    request of no listed core repository. `pull_id`, GitHub's ID of the pull request a creation or adoption
    named (`CREATION_ROLES`; null from an older device), is kept with the row, so whose pull request it is reads it
    against the present pull request of the number (`agent_hub.automerge.admins.creation_counts`)."""
    repo, number = pull
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated",
        (org_id, repo_names.present(repo)),
    ).fetchone()
    if found is None:
        return False
    kept = pull_id if role in CREATION_ROLES else None
    connection.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at, pull_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'operation', %s, %s)",
        (row_id or operation_id, org_id, found[0], number, task_id, session_id, operation_id, role, at, kept),
    )
    return True


CREATION_ROLES = frozenset({"created", "adopted"})
"""The roles whose row names the pull request it created or took over by GitHub's ID (`pull_id`, `link_operation`;
whose pull request it is reads it, `agent_hub.automerge.admins.creation_counts`)."""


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


def lock_claims(connection: Connection, repo_id: UUID, *, org_id: UUID | None = None, title: str | None = None) -> None:
    """Take the transaction-level advisory lock of the repository that `hub.core_pull_claimed()` takes (migration
    `20261214231556_core_pull_claimed`) before a writer of a pull request locks its row: the close or reopen of a task
    takes that lock first and then updates the pull request rows, so a writer that locked a row first and took the lock
    after it (the trigger of its insert, or the row of its title link) could wait for it while it waits for the row.
    The lock is reentrant within the transaction, so the trigger's own lock then holds already.

    With the organization and the title to write, a title with a task prefix first takes the lock of the organization
    and prefix shared (migration `20261222190503_core_pull_responsible_task`): the creation of a task of that prefix
    takes it exclusive before it looks for the pull requests of its prefix, so the stored responsible task of the title
    is the one of whichever of the two committed first. The key is the triggers' own, `hub.core_pull_title_lock` (one of
    256 in all, the bucket of the organization and the prefix hashed together), so a transaction of many titles holds at
    most 256 such locks, whatever the number of organizations. It comes before the repository's lock (the migration's
    lock order)."""
    found = None if title is None or org_id is None else TITLE_RE.match(title)
    if found is not None:
        connection.execute(
            "SELECT pg_catalog.pg_advisory_xact_lock_shared(hub.core_pull_title_lock(%s::uuid, %s))",
            (org_id, found.group(1)),
        )
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended('core_pull_claimed:' || %s::uuid, 0))",
        (repo_id,),
    )


def link_title(connection: Connection, *, org_id: UUID, pull: Pull, title: str, now: datetime) -> UUID | None:
    """Write the title's task as a row of `source` `title` (module docstring, source 2) unless the newest title row of
    the pull request names it already; the task, or None when the title names none or the repository is no
    coordinated one (module docstring, source 2)."""
    repo_id, number = pull
    coordinated = connection.execute("SELECT coordinated FROM hub.core_repo WHERE id = %s", (repo_id,)).fetchone()
    if coordinated is None or not coordinated[0]:
        return None
    task_id = title_task(connection, org_id, title)
    if task_id is None:
        return None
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
_KINDS = {
    "tc": "x.source = 'operation' AND x.role = 'created'",
    # the conflict watch's rule for the links of a closed task (`watch.WORKING_ROLES`, `watch._WATCHER`): the newest
    # row in a working role of a task that is not closed
    "tw": f"x.source = 'operation' AND x.role IN ({_WORKING}) AND xt.state <> 'closed'",
    "tr": "x.source = 'title'",
}
"""The rows of a pull request each rule takes its newest of (over `x` and its task `xt`): `tc` the `created` rows, `tw`
the working rows of an open task, `tr` the title rows."""


def _newest(name: str, value: str) -> str:
    """The value `value` of the newest row of the kind `name` (`_KINDS`), by `at` then ID, null without one."""
    return f"(array_agg({value} ORDER BY x.at DESC, x.id DESC) FILTER (WHERE {_KINDS[name]}))[1]"


_VALUES = (("task_id", "x.task_id"), ("role", "x.role"), ("at", "x.at"), ("open", "xt.state <> 'closed'"))
"""The values of a rule's newest row, as the three probes of one rule each answered them before."""
_NEWEST = (
    "LEFT JOIN LATERAL (SELECT "
    + ", ".join(f"{_newest(name, value)} AS {name}_{column}" for name in _KINDS for column, value in _VALUES)
    + " FROM hub.core_pull_task x JOIN hub.task xt ON xt.id = x.task_id"
    " WHERE x.repo_id = {repo} AND x.number = {number} AND x.org_id = %(org)s) tn ON true"
    + "".join(
        f" CROSS JOIN LATERAL (SELECT tn.{name}_task_id AS task_id, tn.{name}_role AS role, tn.{name}_at AS at,"
        f" tn.{name}_open AS open) {name}"
        for name in _KINDS
    )
)
"""The newest row of each rule (`tc`, `tw`, `tr`, `_KINDS`) of a pull request from one read of its rows (one probe of
the index `core_pull_task_pull`, each row's task once by the primary key of `hub.task`): a row whose task no longer
exists is skipped, as it was by the three probes of one rule each before (ADR-1191 section 6: a page of 1,000 pull
requests read their rows three times since #1167, 123-158 ms)."""


RESPONSIBLE_BY_ROWS: LiteralString = (
    "COALESCE(CASE WHEN "
    + _newest("tc", "xt.state <> 'closed'")
    + " THEN "
    + _newest("tc", "x.task_id")
    + " END, "
    + _newest("tw", "x.task_id")
    + ", "
    + _newest("tc", "x.task_id")
    + ", "
    + _newest("tr", "x.task_id")
    + ")"
)
"""The responsible task by a row (the rules `created`, `working`, `created_closed` and `title` of `responsible_join`,
in that order) as an aggregate over the rows `x` of `hub.core_pull_task` of one pull request joined with their tasks
`xt`, grouped by the pull request: the same newest rows as `_NEWEST`, for many pull requests in one grouped pass
instead of one lateral read each. No statement of the hub's code reads it since #2094: the database keeps the stored
`hub.core_pull.responsible_task` with this rule word for word in the functions of migration
`20261222190503_core_pull_responsible_task` - `hub.core_pull_responsible_now` (one pull request) and the grouped pass
of a task closed or opened again in `hub.core_pull_claimed` - and `test_pull_overview.py`
(`test_the_stored_rule_is_the_rule_of_the_code`) compares them with this text; the filter by responsible person of
ADR-1516 section 6 (`agent_hub.pulls.overview`) reads the stored column. It is not null exactly for a `claimed` pull
request; the title match of one without such a row is `responsible_join`'s alone."""


def responsible_join(*, repo: str, number: str, title: str) -> LiteralString:
    """The joins that find the responsible task (module docstring) of the pull request `(repo, number)` of the outer
    query, whose stored title is `title` (SQL expressions; the title may be null), under the named parameter
    `%(org)s`: `tk` the first rule that applies - `tc` the newest `created` row (open, then closed), `tw` the newest
    working row of an open task, `tr` the newest title row -, else `tm` the title match (only for a coordinated
    repository, ADR-1516 section 2), and `t` the task
    (`hub.task`). `RESPONSIBLE_COLUMNS` reads them. The rows of the pull request are read once for all three rules
    (`_NEWEST`: one probe of the index `core_pull_task_pull`) and the title match is one probe of the primary key of
    `hub.task`, so a statement that joins it stays one indexed statement - the read routes of ADR-1137 section 7 join
    it (`agent_hub.pulls.read`), `responsible` too."""

    def bound(rest: str) -> str:
        return (
            f"CASE WHEN tk.task_id IS NULL AND {title} ~ {_PREFIX_SQL}"
            f" THEN (substr({title}, 1, 8) || '-{rest}')::uuid END"
        )

    return (
        " "
        + _NEWEST.format(repo=repo, number=number)
        + " LEFT JOIN LATERAL (SELECT z.task_id, z.via, z.role, z.at FROM (VALUES"
        " (1, CASE WHEN tc.open THEN tc.task_id END, 'created', tc.role, tc.at),"
        " (2, tw.task_id, 'working', tw.role, tw.at),"
        " (3, tc.task_id, 'created_closed', tc.role, tc.at),"
        " (4, tr.task_id, 'title', NULL, tr.at)) z(rank, task_id, via, role, at)"
        " WHERE z.task_id IS NOT NULL ORDER BY z.rank LIMIT 1) tk ON true"
        # a title without a matching prefix (or a pull request with a task already) gives null bounds: no row; the
        # same two conditions on the outer row alone skip the lookup (a one-time filter, no scan of the tasks)
        " LEFT JOIN LATERAL (SELECT (array_agg(y.id))[1] AS id, count(*) AS n FROM (SELECT y.id FROM hub.task y"
        f" WHERE tk.task_id IS NULL AND {title} ~ {_PREFIX_SQL} AND y.id BETWEEN {bound('0000-0000-0000-000000000000')}"
        f" AND {bound('ffff-ffff-ffff-ffffffffffff')} AND y.org_id = %(org)s AND {_coordinated(repo)} LIMIT 2) y) tm"
        " ON true"
        # one probe of the primary key per pull request (a lateral with LIMIT stays a probe: a plain join may scan
        # every task for each pull request when the planner expects few of them)
        " LEFT JOIN LATERAL (SELECT t0.id, t0.number, t0.state, t0.last_activity_at FROM hub.task t0"
        " WHERE t0.id = COALESCE(tk.task_id, CASE WHEN tm.n = 1 THEN tm.id END) LIMIT 1) t ON true"
    )


def none_where(pull: str) -> LiteralString:
    """The condition that the row `pull` of `hub.core_pull` in the outer query has no responsible task (module
    docstring), under the named parameter `%(org)s` - the same answer as `responsible_join`'s `t.id IS NULL`, without
    finding the task. No rule applies when:

    - the pull request is not `claimed` (`hub.core_pull.claimed`, kept by the database, migration
      `20261214231556_core_pull_claimed`): no row of role `created` and no title row names a task of the hub, and no
      row of a working role names an open task - the rules `created`, `working`, `created_closed` and `title` by a row;
    - and its stored title's prefix does not name exactly one task of the organization (the title match; the primary
      key of `hub.task`), or its repository is no coordinated one (ADR-1516 section 2: no title match there).

    `task=none` of the read routes (ADR-1137 section 7) filters by it: the open pull requests that are not claimed are
    found by the partial index `core_pull_unclaimed`, so only their titles are checked, never every open pull
    request."""
    title = f"{pull}.title"

    def bound(rest: str) -> str:
        return f"(substr({title}, 1, 8) || '-{rest}')::uuid"

    return (
        f"NOT {pull}.claimed"
        # the bounds only for a title with a prefix (a CASE: no other title is cast)
        f" AND NOT COALESCE(CASE WHEN {title} ~ {_PREFIX_SQL} THEN (SELECT count(*) FROM (SELECT 1 FROM hub.task y"
        f" WHERE y.id BETWEEN {bound('0000-0000-0000-000000000000')} AND {bound('ffff-ffff-ffff-ffffffffffff')}"
        f" AND y.org_id = %(org)s AND {_coordinated(pull + '.repo_id')} LIMIT 2) y) = 1 END, false)"
    )


def _coordinated(repo: str) -> str:
    """The condition that the repository `repo` (an SQL expression of its ID) is coordinated: only a pull request of a
    repository of the core list is matched to a task by its title; one the hub reads only for the overview of ADR-1516
    names no task (one probe of the primary key of `hub.core_repo`)."""
    return f"EXISTS (SELECT 1 FROM hub.core_repo cr WHERE cr.id = {repo} AND cr.coordinated)"


RESPONSIBLE_COLUMNS: LiteralString = (
    "t.id, t.number, t.state, t.last_activity_at, COALESCE(tk.via, CASE WHEN tm.n = 1 THEN 'title' END), tk.role,"
    " tk.at, (SELECT s.state FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1)"
)
"""The 8 columns of the responsible task of `responsible_join`, in the order `answer` takes them."""
RESPONSIBLE: LiteralString = (
    "WITH wanted(repo_id, number) AS (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]))"
    " SELECT w.repo_id, w.number, "
    + RESPONSIBLE_COLUMNS
    + " FROM wanted w LEFT JOIN hub.core_pull p ON p.repo_id = w.repo_id AND p.number = w.number"
    " AND p.org_id = %(org)s" + responsible_join(repo="w.repo_id", number="w.number", title="p.title")
)
"""The responsible task of each wanted pull request (module docstring), also of one the hub has not read yet."""


def answer(row: Sequence[Any]) -> dict[str, Any] | None:
    """The responsible task of the values of `RESPONSIBLE_COLUMNS` (`responsible`), None without a task."""
    task_id, task_number, state, activity, via, role, at, session_state = row
    if task_id is None:
        return None
    return {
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


def responsible(connection: Connection, org_id: UUID | str, pulls: Iterable[Pull]) -> dict[Pull, dict[str, Any] | None]:
    """The responsible task of each pull request of the organization (module docstring), None where no source names
    one: `{task_id, number, state, last_activity_at, living, via, source, role, at}` - `via` the rule that applied
    (`created`, `working`, `created_closed`, `title`), `source` `title` for `title` and `operation` otherwise; `role`
    null for `title`, `at` null for a title match without its row. The read routes of ADR-1137 section 7 join the
    same rule into their one statement (`responsible_join`)."""
    wanted = sorted(set(pulls))
    if not wanted:
        return {}
    rows = connection.execute(
        RESPONSIBLE,
        {"repos": [repo for repo, _ in wanted], "numbers": [number for _, number in wanted], "org": org_id},
    ).fetchall()
    return {(row[0], row[1]): answer(row[2:]) for row in rows}
