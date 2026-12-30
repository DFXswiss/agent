"""An admin releases one pull request, or one task with every pull request of it, to merge after a clean Review 1
(ADR-1153, amendment of 2026-12-30).

A release says for that pull request alone what the setting `review1` says for a repository and base
(`agent_hub.automerge.mergerules`): the hub merges after a clean Review 1 of the head, Review 2 is ordered for the same
head and follows the merge. It lifts nothing else.

- **Levels** (`LEVELS`): the pull request, then its tasks, then the organization's setting. The first two are `review1`
  or `inherit`, the default, which leaves the word to the next level. No level can ask for both reviews against a rule
  of `review1`: to hold a pull request back there is auto-merge `off`, a hold or a draft. So the order decides nothing
  but the reason that is named.
- **One reader decides.** Every gate reads `mergerules.FACT`, which answers for the three levels together, live with each
  decision; a release taken back before the merge restores the wait at once. `STANDING` names the release that holds,
  with its level, its person and its time, for what is shown.
- **Which task counts**: one that wrote to the pull request by an operation of its own (`mergerules.TASK_RELEASE`). One
  released task of several is enough.
- **Which pull request takes a release**: an open or closed one of a listed, coordinated core repository, never a
  release pull request and never one into `staging` or `main` (`mergerules.RELEASABLE`). The write refuses the others
  with their reason (`NOT_CORE`, `RELEASE_PULL`, `RELEASE_BASE`), and the decision asks again, so one retargeted there
  since waits as before. Taking back is refused for none that the hub keeps.
- **Who**: an admin of the organization, never a session of a task; the routes check it before `put_pull` and `put_task`
  (`agent_hub.automerge.routes`), as for the setting.
- The tables keep one row per released pull request or task. A change overwrites it, the trigger keeps the old one in
  `hub.row_history`, and nothing is deleted (E-66). Each change is an audit row, `pr.merge_release` or
  `task.merge_release`, which never waits for the audit lock (`agent_hub.audit.readwait.record`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.automerge import mergerules, selfmerge
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
PULL_AUDIT, TASK_AUDIT = "pr.merge_release", "task.merge_release"
REVIEW1, INHERIT = mergerules.REVIEW1, "inherit"
PULL, TASK, ORG = "pull", "task", "org"
LEVELS = (PULL, TASK, ORG)
NOT_CORE, RELEASE_PULL, RELEASE_BASE = "not_core", "release_pull", "release_base"
"""The reasons of a refused release (`409 conflict`)."""

STANDING: LiteralString = (
    "(CASE WHEN "
    + mergerules.RELEASABLE
    + " THEN COALESCE((SELECT jsonb_build_object('level', 'pull', 'set_by', pm.set_by, 'set_at', pm.set_at) "
    + mergerules.PULL_RELEASE
    + "), (SELECT jsonb_build_object('level', 'task', 'set_by', tm.set_by, 'set_at', tm.set_at, 'task_id', tm.task_id,"
    " 'wg_id', (SELECT k.wg_id FROM hub.task k WHERE k.id = tm.task_id)) "
    + mergerules.TASK_RELEASE
    + " ORDER BY tm.set_at, tm.task_id LIMIT 1)) END)"
)
"""The release that holds for the pull request `p` now as `{level, set_by, set_at}`, of a task with its `task_id` and
`wg_id`; null without one. The pull request's own comes first, then the oldest of its tasks'. It is one exactly when
`mergerules.RELEASED` is true."""

_PULL: LiteralString = (
    "SELECT p.id, p.repo_id, p.base, p.release, "
    + mergerules.RELEASABLE
    + ", (SELECT jsonb_build_object('released', o.released, 'set_by', o.set_by, 'set_at', o.set_at)"
    " FROM hub.core_pull_merge_release o WHERE o.repo_id = p.repo_id AND o.number = p.number), "
    + STANDING
    + ", "
    + mergerules.FACT
    + " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""One pull request with its own setting, the release that holds and the fact every gate reads: the repository by
`core_repo_listed_name`, the pull request by its unique key."""
_LISTED: LiteralString = (
    "SELECT EXISTS (SELECT 1 FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL"
    " AND coordinated)"
)
_SET_PULL: LiteralString = (
    "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at)"
    " SELECT %(repo_id)s, %(number)s, %(org)s, %(released)s, %(user)s, %(now)s WHERE %(released)s OR EXISTS (SELECT 1"
    " FROM hub.core_pull_merge_release o WHERE o.repo_id = %(repo_id)s AND o.number = %(number)s)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET released = EXCLUDED.released, set_by = EXCLUDED.set_by,"
    " set_at = EXCLUDED.set_at WHERE hub.core_pull_merge_release.released <> EXCLUDED.released RETURNING 1"
)
"""The setting in one statement; a row only when it changed: `inherit` without a row is the setting already."""
_TASK: LiteralString = (
    "SELECT t.org_id, t.wg_id, m.released, m.set_by, m.set_at FROM hub.task t"
    " LEFT JOIN hub.task_merge_release m ON m.task_id = t.id WHERE t.id = %s"
)
_SET_TASK: LiteralString = (
    "INSERT INTO hub.task_merge_release (task_id, org_id, released, set_by, set_at)"
    " SELECT %(task)s, %(org)s, %(released)s, %(user)s, %(now)s WHERE %(released)s OR EXISTS (SELECT 1"
    " FROM hub.task_merge_release o WHERE o.task_id = %(task)s)"
    " ON CONFLICT (task_id) DO UPDATE SET released = EXCLUDED.released, set_by = EXCLUDED.set_by,"
    " set_at = EXCLUDED.set_at WHERE hub.task_merge_release.released <> EXCLUDED.released RETURNING 1"
)


def merge_after(released: object) -> str:
    """The setting as the API names it."""
    return REVIEW1 if released is True else INHERIT


def _time(value: str) -> str:
    """A time of `jsonb_build_object` in the format of the API."""
    return format_time(datetime.fromisoformat(value))


def shown(standing: Mapping[str, Any] | None) -> dict[str, str] | None:
    """The release `STANDING` names as `{level, set_by, set_at}`, None without one."""
    if standing is None:
        return None
    return {"level": standing["level"], "set_by": standing["set_by"], "set_at": _time(standing["set_at"])}


def _row(connection: Connection, org: UUID, repo: str, number: int) -> tuple[Any, ...] | None:
    return connection.execute(_PULL, {"org": org, "repo": repo, "number": number}).fetchone()


def _task_of(connection: Connection, user: UUID, standing: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The released task of the answer; without its ID for a caller who does not read its workgroup."""
    if standing is None or standing["level"] != TASK:
        return None
    readable = rights.can(connection, user, rights.TASK_READ, wg_id=standing["wg_id"])
    return {
        "task_id": standing["task_id"] if readable else None,
        "set_by": standing["set_by"],
        "set_at": _time(standing["set_at"]),
    }


def pull(connection: Connection, org: UUID, user: UUID, ref: tuple[str, int]) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release`: the pull request's own
    setting, who set it and when, the task's release that holds in its place, and the `level` by which Review 2 follows
    the merge now, null while the hub waits for both reviews. `404 not_found` for one no core repository of the
    organization holds."""
    repo, number = ref
    row = _row(connection, org, repo, number)
    if row is None:
        raise HubError("not_found")
    _id, _repo_id, base, _release, releasable, own, standing, fact = row
    follows = selfmerge.review2_after({mergerules.KEY: fact}, base)
    level = None if not follows else ORG if standing is None else standing["level"]
    return {
        "repo": repo,
        "number": number,
        "base": base,
        "merge_after": merge_after(own is not None and own["released"]),
        "set_by": None if own is None else own["set_by"],
        "set_at": None if own is None else _time(own["set_at"]),
        "task": _task_of(connection, user, standing),
        "level": level,
        "releasable": releasable,
    }


def _refuse(reason: str) -> HubError:
    return HubError("conflict", detail={"reason": reason})


def _record(connection: Connection, row: AuditRow) -> None:
    if readwait.record(connection, row) is not None:
        deferred()  # the row is committed with the change and waits for its place (`readwait`)


def put_pull(  # noqa: PLR0917 - the setting of one pull request with who sets it and when
    connection: Connection, org: UUID, user: UUID, ref: tuple[str, int], wanted: str, now: datetime
) -> bool:
    """Set the release of one pull request (module docstring), after the caller checked the admin right and that no
    session asks; True when it changed."""
    repo, number = ref
    row = _row(connection, org, repo, number)
    if row is None:
        listed = connection.execute(_LISTED, (org, repo)).fetchone()
        raise HubError("not_found") if listed is not None and listed[0] else _refuse(NOT_CORE)
    ident, repo_id, base, release, releasable = row[:5]
    if wanted == REVIEW1 and not releasable:
        raise _refuse(RELEASE_PULL if release else RELEASE_BASE)
    released = wanted == REVIEW1
    values = {"repo_id": repo_id, "number": number, "org": org, "released": released, "user": user, "now": now}
    if connection.execute(_SET_PULL, values).fetchone() is None:
        unchanged()
        return False
    _record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=PULL_AUDIT,
            result="ok",
            org_id=org,
            target_kind="pull",
            target_id=str(ident),
            detail={
                "repository": repo,
                "number": number,
                "base": base,
                "before_merge_after": merge_after(not released),
                "merge_after": wanted,
            },
        ),
    )
    return True


def scope(connection: Connection, task: UUID) -> tuple[UUID, UUID]:
    """The organization and the workgroup of the task; `404 not_found` for an unknown one."""
    row = connection.execute(_TASK, (task,)).fetchone()
    if row is None:
        raise HubError("not_found")
    return row[0], row[1]


def task_answer(connection: Connection, task: UUID) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/tasks/{task}/merge-release`: the task's setting, who set it and when."""
    row = connection.execute(_TASK, (task,)).fetchone()
    if row is None:
        raise HubError("not_found")
    _org, _wg, released, set_by, set_at = row
    return {
        "task_id": str(task),
        "merge_after": merge_after(released),
        "set_by": None if set_by is None else str(set_by),
        "set_at": None if set_at is None else format_time(set_at),
    }


def put_task(  # noqa: PLR0917 - the setting of one task with who sets it and when
    connection: Connection, of: tuple[UUID, UUID], user: UUID, task: UUID, wanted: str, now: datetime
) -> bool:
    """Set the release of one task of the organization and workgroup `of` (module docstring), as `put_pull`."""
    org, wg = of
    released = wanted == REVIEW1
    values = {"task": task, "org": org, "released": released, "user": user, "now": now}
    if connection.execute(_SET_TASK, values).fetchone() is None:
        unchanged()
        return False
    _record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=TASK_AUDIT,
            result="ok",
            org_id=org,
            wg_id=wg,
            task_id=task,
            target_kind="task",
            target_id=str(task),
            detail={"before_merge_after": merge_after(not released), "merge_after": wanted},
        ),
    )
    return True
