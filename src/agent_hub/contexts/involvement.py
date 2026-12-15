"""Who took part in a pull request: every task and session with its role and time (ADR-650; 03-api.md sections 4.6
and 6.1, 02-data-model.md section 2.4 `pr_involvement`).

The hub cannot read which pull request a row names (04-crypto.md section 4.11): like a link (`agent_hub.contexts.store`)
a row carries the opaque tag of the pull request under a workgroup epoch and the sealed body of section 4.11a, bound to
the workgroup, epoch, tag, the row's task and its origin (`device:<session>` or `user:<person>`).

**A device's row** (`register`, `POST /v1/device/pr-involvement {session_id, operation_id, epoch, tag, role, sealed,
pull?}`, `device:session`): the session must exist (`404 not_found`), have run on the calling device in a workgroup
the device serves (`403 forbidden`; a subagent's session too), the epoch must be one of the workgroup (`400
request_invalid` at
`/epoch`). The operation must be one the hub knows and whose end reached it (`404 not_found` otherwise, so the runner
retries while the operation's registration or its last transition is still on its way through the outbox), of that
session and `succeeded` (`400` at `/operation_id`), and its type must allow the role (`ROLES`, `400` at `/role`). The
row takes the operation's ID, the session's task and the hub's time of the operation's end. The same row again - also
sealed anew, as a retry does; the stored body stays - is `replayed`; the operation's ID with another tag or role is
`409 id_conflict`. A new row is audited `pr.involved {epoch, role}` (actor the device). A new row of
`github.create_pull_request` or `github.merge_base` (`LINKING`) for a tag no link names yet links it to the session's
task with the row's body, as the device's link would (`store.new_link`, audited `session.pr_linked`; ADR-608
amendment of 2026-12-12); a tag linked already - to whichever task - stays as it is. For a core repository (ADR-1137
section 6) the row carries `pull {repo, number}` in the clear besides the tag, and the hub writes the pull request's
task link with the new row (`agent_hub.pulls.tasks.link_operation`): only for a repository it lists, else the field
changes nothing; a replay writes no link either. A `pull` of a session outside the core organization is refused (`400`
at `/pull`, `tasks.check_pull`), before anything is stored. A new row takes the global audit lock before the link and
its audit (the lock order of migration `20261214231556_core_pull_claimed`: the audit lock, the task, the repository,
the pull request rows), so it never holds the locks of a link while it waits for the audit lock.

**A person's row** (`ask`, `POST /v1/workgroups/{wg}/pr-involvement {id, epoch, tag, sealed, task_id, role}`, `wg:write`
checked by the route): a person asked a task to work on the pull request (`role` `asked`, e.g. `pr fix-conflicts`).
The task must lie in the workgroup (`400` at `/task_id`) and the epoch be the workgroup's current one (`400
epoch_stale`). The client chooses `id` (a UUIDv7; never the ID of an operation, whose row is the device's: `400` at
`/id`): the same request again (also sealed anew) answers `created: false`
with the stored row; another person, task, tag or role under that ID is `409 id_conflict`. A new row is audited
`pr.involved {epoch, role}` (actor the user).

**Reading** (`read`, `GET /v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}`, `wg:read` checked by the route): the link
of the tag (`link`, the `pr_link` row without epoch and tag - `store.tag_link`, with its `outcome` and `outcome_at`
and its `watch` of ADR-608 - or null: a pull request a session pushed to or commented on without opening it has none),
every involvement row oldest first (`involved`, at most `INVOLVED_MAX`, `truncated` when there are more) and every task
those name (`tasks`, at most `TASKS_MAX`, the link's task first, then by first involvement) with its state and its
sessions - the main sessions and the subagents under them, oldest first, at most `SESSIONS_MAX` per task
(`sessions_truncated`). A tag without link and without involvement answers the empty form (`link` null, no rows, no
tasks), so a `404` means only a hub without the route (a client reads the link then). Only rows of the workgroup are
read, so a reader sees only the workgroups they may read; a pull request of several workgroups has a tag in each
(another key) and is read once per workgroup.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit
from agent_hub.automerge import store as automerge
from agent_hub.contexts import store, watch
from agent_hub.crypto.encoding import format_time
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.pulls import tasks
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import obligations

Connection = psycopg.Connection[Any]
INVOLVED = "pr.involved"
INVOLVED_MAX = 1000
TASKS_MAX = 100
SESSIONS_MAX = 200
ROLES: dict[str, frozenset[str]] = {
    # `adopted`: the operation found the pull request open already (`result.existing`, CI-02) and did not create it
    "github.create_pull_request": frozenset({"created", "adopted"}),
    "github.push": frozenset({"pushed"}),
    "github.rebase": frozenset({"rebased"}),
    "github.merge_base": frozenset({"resolved_conflicts"}),
    "github.comment": frozenset({"commented", "reviewed"}),
    "review.verdict": frozenset({"reviewed"}),
    "github.update_pull_request": frozenset({"updated"}),
    "github.merge": frozenset({"merged"}),
    "github.get_pull_request": frozenset({"read"}),
    "github.list_commits": frozenset({"read"}),
    "github.list_reviews": frozenset({"read"}),
}
"""The roles each operation type may register (module docstring)."""
LINKING = frozenset({"created", "adopted", "resolved_conflicts"})
"""The roles of `github.create_pull_request` and `github.merge_base` whose new row links a tag nothing links yet to the
row's task (module docstring, "A device's row"; ADR-608 amendment of 2026-12-12): a pull request a task continues
without any link is watched like a link, never only on the device."""
UNFINISHED = frozenset({"received", "accepted", "executing"})
"""States of an operation whose end has not reached the hub yet: its row is answered `not_found` (retried)."""
_COLUMNS = "id, task_id, session_id, user_id, role, sealed, at, epoch, tag"


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def _row(row: tuple[Any, ...]) -> dict[str, Any]:
    """`pr_involvement_row` of `_COLUMNS` (without epoch and tag, which the reader named)."""
    return {
        "id": str(row[0]),
        "task_id": str(row[1]),
        "session_id": None if row[2] is None else str(row[2]),
        "user_id": None if row[3] is None else str(row[3]),
        "role": row[4],
        "sealed": row[5],
        "at": format_time(row[6]),
    }


def _find(connection: Connection, row_id: UUID | str) -> tuple[Any, ...] | None:
    return cast(
        tuple[Any, ...] | None,
        connection.execute(f"SELECT {_COLUMNS} FROM hub.pr_involvement WHERE id = %s", (row_id,)).fetchone(),
    )


def _same(found: tuple[Any, ...], epoch: int, tag: str, role: str) -> bool:
    """Whether a stored row names the same pull request in the same role. The sealed body is not compared: a retry
    seals it again under a fresh nonce, and the stored one stays."""
    return (found[7], found[8], found[4]) == (epoch, tag, role)


def _audit(
    connection: Connection,
    *,
    at: datetime,
    actor: tuple[str, UUID],
    org_wg: tuple[UUID, UUID],
    task_id: UUID,
    tag: str,
    epoch: int,
    role: str,
    session_id: UUID | None = None,
    device_id: UUID | None = None,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=at,
            actor_kind=actor[0],
            actor_id=actor[1],
            action=INVOLVED,
            result="ok",
            org_id=org_wg[0],
            wg_id=org_wg[1],
            task_id=task_id,
            session_id=session_id,
            device_id=device_id,
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch, "role": role},
        ),
    )


def register(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    session_id: str,
    operation_id: str,
    epoch: int,
    tag: str,
    role: str,
    sealed: str,
    now: datetime,
    effects: Effects | None = None,
    pull: tuple[str, int] | None = None,
    core_org: str | None = None,
) -> bool:
    """Store a device's row (module docstring); True for a replay. A new row of a role in `LINKING` links a tag
    nothing links yet to the session's task (`store.new_link`; `effects`: the frames of that link). `pull`, the pull
    request in the clear a device names for a core repository, also writes its task link with a new row, in the same
    transaction (`pulls.tasks.link_operation`, ADR-1137 section 6; `core_org` the organization of
    `AGENT_HUB_CORE_REPOS_ORG`); a replay writes nothing."""
    session = store.own_session(connection, view, device, session_id, main=False)
    known = connection.execute(
        "SELECT 1 FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s AND epoch = %s", (session.wg_id, epoch)
    ).fetchone()
    if known is None:
        raise _invalid("/epoch")
    operation = connection.execute(
        "SELECT session_id, type, state, COALESCE(finished_at, created_at) FROM hub.operation WHERE id = %s",
        (operation_id,),
    ).fetchone()
    if operation is None or operation[2] in UNFINISHED:
        raise HubError("not_found")
    if operation[0] != session.session_id or operation[2] != "succeeded":
        raise _invalid("/operation_id")
    if role not in ROLES.get(operation[1], frozenset()):
        raise _invalid("/role")
    if pull is not None:
        tasks.check_pull(core_org, session.org_id)  # another organization's row stays opaque (ADR-650)
    stored = connection.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
        (operation_id, session.wg_id, epoch, tag, session.task_id, session.session_id, role, sealed, operation[3], now),
    ).fetchone()
    if stored is None:
        found = cast(tuple[Any, ...], _find(connection, operation_id))
        if found[2] != session.session_id or not _same(found, epoch, tag, role):
            raise HubError("id_conflict")
        recorder.unchanged()
        return True
    # the audit lock before the link: the link of a working role takes its task's lock and the repository's lock
    # (migration `20261214231556_core_pull_claimed`, its lock order), which a close or reopen of the task takes after
    # the audit lock - holding them while waiting for the audit lock would close a cycle with it
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    if pull is not None:
        tasks.link_operation(
            connection,
            org_id=session.org_id,
            task_id=session.task_id,
            session_id=session.session_id,
            operation_id=operation_id,
            role=role,
            at=operation[3],
            pull=pull,
        )
    _audit(
        connection,
        at=now,
        actor=("device", device),
        org_wg=(session.org_id, session.wg_id),
        task_id=session.task_id,
        tag=tag,
        epoch=epoch,
        role=role,
        session_id=session.session_id,
        device_id=device,
    )
    if role in LINKING:
        # a pull request the task works on that nothing links yet: the row's body (bound to the task and the session
        # as a device's link) becomes the task's link, so the conflict watch assigns it (ADR-608 amendment 2026-12-12)
        store.new_link(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects)
    return False


def ask(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    row_id: str,
    epoch: int,
    tag: str,
    sealed: str,
    task_id: str,
    role: str,
    now: datetime,
) -> tuple[bool, dict[str, Any]]:
    """Store a person's row (module docstring): `(created, pr_involvement_row)`."""
    task = connection.execute("SELECT wg_id, org_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if task is None or task[0] != wg_id:
        raise _invalid("/task_id")
    current = cast(
        tuple[int | None],
        connection.execute(
            "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s", (wg_id,)
        ).fetchone(),
    )
    if current[0] != epoch:
        raise HubError("epoch_stale")
    if connection.execute("SELECT 1 FROM hub.operation WHERE id = %s", (row_id,)).fetchone() is not None:
        raise _invalid("/id")  # the ID of an operation belongs to the device's row of that operation
    stored = connection.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, user_id, role, sealed, at, created_at)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING {_COLUMNS}",
        (row_id, wg_id, epoch, tag, task_id, user, role, sealed, now, now),
    ).fetchone()
    if stored is None:
        found = cast(tuple[Any, ...], _find(connection, row_id))
        if str(found[1]) != task_id or found[3] != user or not _same(found, epoch, tag, role):
            raise HubError("id_conflict")
        recorder.unchanged()
        return False, _row(found)
    _audit(
        connection,
        at=now,
        actor=("user", user),
        org_wg=(task[1], wg_id),
        task_id=stored[1],
        tag=tag,
        epoch=epoch,
        role=role,
    )
    return True, _row(stored)


def _sessions(connection: Connection, task_id: UUID) -> tuple[list[dict[str, Any]], bool]:
    rows = connection.execute(
        "SELECT id, parent_session_id, depth, state, model_id, created_at, ended_at FROM hub.session"
        " WHERE task_id = %s ORDER BY created_at, id LIMIT %s",
        (task_id, SESSIONS_MAX + 1),
    ).fetchall()
    return [
        {
            "session_id": str(row[0]),
            "parent_session_id": None if row[1] is None else str(row[1]),
            "depth": row[2],
            "state": row[3],
            "model_id": row[4],
            "created_at": format_time(row[5]),
            "ended_at": None if row[6] is None else format_time(row[6]),
        }
        for row in rows[:SESSIONS_MAX]
    ], len(rows) > SESSIONS_MAX


def read(
    connection: Connection, wg_id: UUID, epoch: int, tag: str, *, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """The answer for a tag (module docstring): link, rows and tasks; the empty form when nothing names it. `now` is the
    hub's time, by which the link's `watch` says whether its state is current (`watch.watches`) and its `untold`
    whether it is past the bound of ADR-608 (`watch.untold`, with the devices' `online_seconds`)."""
    link = store.tag_link(connection, wg_id, epoch, tag)
    if link is not None:
        # the merge state the conflict watch keeps for the link (ADR-608), as the link routes answer it
        key = (epoch, tag)
        link["watch"] = watch.watches(connection, wg_id, [key], now=now).get(key)
        link["untold"] = watch.untold(connection, wg_id, [key], now=now, online_seconds=online_seconds).get(key)
        link["auto_merge"] = automerge.views(connection, wg_id, [(epoch, tag)])[(epoch, tag)]  # ADR-695 section 10
        link["obligation"] = obligations.views(connection, wg_id, [key])[key]  # ADR-1153 decision 8
    rows = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.pr_involvement WHERE wg_id = %s AND epoch = %s AND tag = %s"
        " ORDER BY at, id LIMIT %s",
        (wg_id, epoch, tag, INVOLVED_MAX + 1),
    ).fetchall()
    first = [] if link is None else [UUID(link["task_id"])]
    order = list(dict.fromkeys(first + [row[1] for row in rows[:INVOLVED_MAX]]))
    # only tasks of the workgroup: a row's task lies in it by construction, a task of another one is never shown
    found = {
        row[0]: row
        for row in connection.execute(
            "SELECT id, state, created_at FROM hub.task WHERE id = ANY(%s) AND wg_id = %s",
            (order[:TASKS_MAX], wg_id),
        ).fetchall()
    }
    tasks: list[dict[str, Any]] = []
    for task in (found[task_id] for task_id in order[:TASKS_MAX] if task_id in found):
        sessions, cut = _sessions(connection, task[0])
        tasks.append(
            {
                "task_id": str(task[0]),
                "state": task[1],
                "created_at": format_time(task[2]),
                "sessions": sessions,
                "sessions_truncated": cut,
            }
        )
    return {
        "link": link,
        "involved": [_row(row) for row in rows[:INVOLVED_MAX]],
        "truncated": len(rows) > INVOLVED_MAX,
        "tasks": tasks,
        "tasks_truncated": len(order) > TASKS_MAX,
    }
