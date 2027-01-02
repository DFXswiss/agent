"""Profile definitions, assignments and the effective profile of a session (ADR-094 sections 1-3).

- **Definitions**: the built-in roles (`model.BUILTIN`) and the own profiles of an organization or a workgroup
  (`hub.agent_profile`). A name resolves in the order workgroup, organization, built-in; the built-in names are
  reserved, so an own profile never shadows a role.
- **Assignments** are snapshots: `task.agent_profile` for the task's main sessions, `session.agent_profile` for a child
  that was started with a profile of its own (NULL: the child takes what its parent has). On an analysis task
  (ADR-097 section 2) every snapshot is named `analysis` (`for_task`), so the marker holds along the whole chain.
- **Effective profile** of a session: the intersection of the task's snapshot and every snapshot along the session's
  chain of parents (itself included): the operation types all of them allow and the narrowest reach, named after the
  innermost snapshot. A restriction set on the task or on any ancestor therefore applies at once to every session
  below it, also to children started before it was set; no session ever has more than an ancestor, except a reviewer,
  who may give the verdict below a profile that may open or change a pull request (`model.narrowed`). Without any
  snapshot: None, every right (A1, E-11). Computed beside the snapshots (ADR-1012 section 2): the main session of a
  task whose handling is `orchestrator` also has the built-in `task_orchestrator`, from the task's handling and never
  stored, so it holds for that session alone - the children it starts write code with the rights of the task.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.db.kept import Read
from agent_hub.errors import HubError
from agent_hub.profiles.model import (
    ANALYSIS,
    BUILTIN,
    NAME_RE,
    ORCHESTRATOR,
    SCOPE_BUILTIN,
    SCOPE_ORG,
    SCOPE_WG,
    TASK_ORCHESTRATOR,
    Profile,
    from_json,
    narrowed,
)

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Definition:
    """A profile a name resolves to in a workgroup, with where it is defined."""

    scope: str
    profile: Profile
    updated_at: datetime | None


def intersect(profiles: Iterable[Profile]) -> Profile | None:
    """The intersection of `profiles` (innermost first), None for none; each one narrows what the ones above it leave
    (`model.narrowed`), so a reviewer keeps the verdict only below a profile that orders reviews."""
    found: Profile | None = None
    for own in reversed(list(profiles)):
        found = narrowed(own, found)
    return found


def definitions(connection: Connection, org_id: UUID | str, wg_id: UUID | str) -> dict[str, Definition]:
    """Every profile name usable in the workgroup with what it resolves to (module docstring); read once in the
    registration of a `subagent.request` (`kept.once_registered`)."""
    pair = (str(UUID(str(org_id))), str(UUID(str(wg_id))))  # in any form PostgreSQL reads, as canonical text
    return kept.once_registered(connection, (_DEFINITIONS, pair), lambda: definitions_many(connection, [pair])[pair[1]])


def definitions_read(workgroups: Sequence[tuple[str, str]]) -> Read:
    """The read of `definitions_many`."""
    organizations, named = {org for org, _wg in workgroups}, {wg for _org, wg in workgroups}
    return Read(_DEFINITIONS, (uuid_array(organizations), uuid_array(named)))


def definitions_many(connection: Connection, workgroups: Sequence[tuple[str, str]]) -> dict[str, dict[str, Definition]]:
    """`definitions` of many workgroups, `(organization, workgroup)` each, by workgroup, in one statement (ADR-1191:
    `GET /v1/device/state` read them once per workgroup the device is assigned to)."""
    if not workgroups:
        return {}
    stored: dict[tuple[str, str], list[tuple[str, Definition]]] = {}
    for scope, scope_id, name, operations, reads, updated_at in kept.rows(connection, definitions_read(workgroups)):
        found = Definition(scope, Profile(name, frozenset(operations), reads), updated_at)
        stored.setdefault((scope, str(scope_id)), []).append((name, found))
    builtin = {name: Definition(SCOPE_BUILTIN, profile, None) for name, profile in BUILTIN.items()}
    # a workgroup's profile goes before its organization's, that one before the built-in one
    return {
        wg: {**builtin, **dict(stored.get((SCOPE_ORG, org), [])), **dict(stored.get((SCOPE_WG, wg), []))}
        for org, wg in workgroups
    }


_DEFINITIONS = (
    "SELECT scope, scope_id, name, operations, reads, updated_at FROM hub.agent_profile"
    " WHERE (scope = 'org' AND scope_id = ANY(%s::uuid[])) OR (scope = 'wg' AND scope_id = ANY(%s::uuid[]))"
    " ORDER BY name"
)
"""The stored profiles of some organizations and workgroups (`definitions_many`)."""


def resolve(connection: Connection, org_id: UUID | str, wg_id: UUID | str, name: str) -> Profile | None:
    """The profile `name` resolves to in the workgroup, None for an unknown name."""
    found = definitions(connection, org_id, wg_id).get(name)
    return None if found is None else found.profile


def effective(connection: Connection, session_id: UUID | str, *, computed: bool = True) -> Profile | None:
    """The effective profile of a session (module docstring); `computed` False leaves out the profile the hub computes
    for an orchestrator session (`effective_many`): the ceiling of the children it starts."""
    # the ID of a request in any form PostgreSQL reads, as the canonical text `effective_many`'s literal takes
    # (`UUID`); the answer is looked up by the ID as given, as before
    return effective_many(connection, [UUID(str(session_id))], computed=computed).get(str(session_id))


def effective_many(
    connection: Connection, session_ids: Sequence[UUID | str], *, computed: bool = True
) -> dict[str, Profile | None]:
    """The effective profile of each of `session_ids` (module docstring), by session ID as text; an unknown session is
    left out. A main session of a task whose handling is `orchestrator` (ADR-1012 section 2) gets the built-in
    `task_orchestrator` as its innermost snapshot, computed from the task's handling when it is read and never stored,
    so no child inherits it; `computed` False leaves it out.

    The sessions with their tasks are one statement (`_STARTS`), their ancestors one statement per level of the
    deepest chain (`_PARENTS`), whatever the number of sessions; each is an index probe per named ID, and the planner
    estimates it at the number of IDs. Before, one recursive statement read the chains: the planner takes ten steps of
    ten times the start rows for a recursive union, so for the 664 sessions of a device (`GET /v1/device/state`) it
    estimated 67,064 rows at a cost of about 568,000, above `jit_optimize_above_cost`, and the statement spent 69.5
    ms of its 70.5 ms compiling its plan (ADR-1191, the violation V1 of `docs/platform/hub-call-inventory.md`).

    The registration of a `subagent.request` reads the chains of the same sessions once (`kept.once_registered`): its
    parent's with and without the computed profile, and its new child's for the frame and for the answer."""
    if not session_ids:
        return {}
    starts, ancestors = kept.once_registered(
        connection, (_STARTS, tuple(map(str, session_ids))), lambda: _chains(connection, session_ids)
    )
    found: dict[str, Profile | None] = {}
    for start, first, own, task, orchestrating in starts:
        # the computed profile of an orchestrator session first (its name wins), every snapshot along the chain
        # (innermost first), then the snapshot of the session's own task
        snapshots: list[Mapping[str, Any]] = (
            [BUILTIN[TASK_ORCHESTRATOR].as_json()] if computed and orchestrating else []
        )
        snapshots += [] if own is None else [own]
        parent, seen = first, set[str]()
        while parent is not None and parent in ancestors and parent not in seen:
            seen.add(parent)
            parent, above = ancestors[parent]
            snapshots += [] if above is None else [above]
        if task is not None:
            snapshots.append(task)
        found[str(start)] = intersect(profile for profile in map(from_json, snapshots) if profile is not None)
    return found


def starts_read(session_ids: Sequence[UUID | str]) -> Read:
    """The first read of `effective_many`: the named sessions with their tasks."""
    return Read(_STARTS, (uuid_array(session_ids),))


def _chains(
    connection: Connection, session_ids: Sequence[UUID | str]
) -> tuple[list[tuple[Any, ...]], dict[str, tuple[str | None, Any]]]:
    """The rows of `_STARTS` of `session_ids`, and every session of their chains by its ID with its parent and its own
    snapshot (`effective_many`)."""
    starts = kept.rows(connection, starts_read(session_ids))
    # every ancestor by its ID: its parent and its own snapshot; a chain ends at a session without a parent (or at a
    # parent the hub no longer holds, as the recursive read did)
    ancestors: dict[str, tuple[str | None, Any]] = {str(row[0]): (row[1], row[2]) for row in starts}
    asked: set[str] = set()
    wanted = {parent for parent, _own in ancestors.values() if parent is not None and parent not in ancestors}
    while wanted:
        asked |= wanted
        level = connection.execute(_PARENTS, (uuid_array(sorted(wanted)),)).fetchall()
        ancestors.update({str(row[0]): (None if row[1] is None else str(row[1]), row[2]) for row in level})
        wanted = {
            parent
            for parent, _own in ancestors.values()
            if parent is not None and parent not in ancestors and parent not in asked
        }
    return starts, ancestors


_STARTS = (
    "SELECT s.id, s.parent_session_id::text, s.agent_profile, t.agent_profile,"
    " s.parent_session_id IS NULL AND t.handling = 'orchestrator'"
    " FROM hub.session s JOIN LATERAL (SELECT agent_profile, handling FROM hub.task WHERE id = s.task_id OFFSET 0) t"
    " ON true WHERE s.id = ANY(%s::uuid[])"
)
"""The named sessions of `effective_many` with the snapshot of each one's task and whether it is the main session of an
orchestrator task; the task is read by its key (`OFFSET 0` keeps the subquery from becoming a join the planner may
answer with a scan of every task)."""
_PARENTS = "SELECT id, parent_session_id, agent_profile FROM hub.session WHERE id = ANY(%s::uuid[])"
"""One level of ancestors of `effective_many`: each session's parent and its own snapshot."""


def orchestrating(connection: Connection, session_id: UUID | str) -> bool:
    """Whether the session is the main session of a task whose handling is `orchestrator` (ADR-1012 section 2)."""
    row = connection.execute(
        "SELECT s.parent_session_id IS NULL AND t.handling = 'orchestrator'"
        " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    return row is not None and bool(row[0])


def for_task(connection: Connection, task_id: UUID | str, profile: Profile) -> Profile:
    """The snapshot of `profile` for a child of the task: on an analysis task (ADR-097 section 2) it keeps the name
    `analysis`, on the task of a hosted orchestrator (ADR-320 section 3) the name `orchestrator`, each with the
    profile's types and reach, so the marker holds along the whole chain of sessions (the guest withholds the file
    tools of every session named `orchestrator`)."""
    marked = cast(
        tuple[bool, str | None],
        connection.execute(
            "SELECT analysis IS NOT NULL, agent_profile->>'name' FROM hub.task WHERE id = %s", (task_id,)
        ).fetchone(),
    )
    if marked[0]:
        return Profile(ANALYSIS, profile.operations, profile.reads)
    if marked[1] == ORCHESTRATOR:
        return Profile(ORCHESTRATOR, profile.operations, profile.reads)
    return profile


def check_name(name: str) -> None:
    """`404 not_found` for a name that cannot be a profile's."""
    if NAME_RE.fullmatch(name) is None:
        raise HubError("not_found")


def put_definition(
    connection: Connection,
    *,
    scope: str,
    scope_id: UUID,
    org_id: UUID,
    profile: Profile,
    user: UUID,
    now: datetime,
) -> bool:
    """Create or change an own profile; False when it was unchanged. A built-in name is `400 request_invalid`."""
    if profile.name in BUILTIN:
        raise HubError("request_invalid", detail={"pointers": ["/name"]})
    row = connection.execute(
        "SELECT operations, reads FROM hub.agent_profile WHERE scope = %s AND scope_id = %s AND name = %s FOR UPDATE",
        (scope, scope_id, profile.name),
    ).fetchone()
    operations = sorted(profile.operations)
    if row is not None and (list(row[0]), row[1]) == (operations, profile.reads):
        return False
    connection.execute(
        "INSERT INTO hub.agent_profile (scope, scope_id, org_id, name, operations, reads, updated_by, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (scope, scope_id, name) DO UPDATE SET"
        " operations = EXCLUDED.operations, reads = EXCLUDED.reads, updated_by = EXCLUDED.updated_by,"
        " updated_at = EXCLUDED.updated_at",
        (scope, scope_id, org_id, profile.name, operations, profile.reads, user, now),
    )
    return True


def delete_definition(connection: Connection, *, scope: str, scope_id: UUID, name: str) -> bool:
    """Delete an own profile; False when there was none. Assignments keep their snapshot."""
    row = connection.execute(
        "DELETE FROM hub.agent_profile WHERE scope = %s AND scope_id = %s AND name = %s RETURNING name",
        (scope, scope_id, name),
    ).fetchone()
    return row is not None


def snapshot(profile: Profile | None) -> Jsonb | None:
    """The stored form of an assignment."""
    return None if profile is None else Jsonb(profile.as_json())


def listing(connection: Connection, org_id: UUID, wg_id: UUID) -> list[dict[str, Any]]:
    """`profiles` of `GET /v1/workgroups/{wg}/agent-profiles`: every usable profile, by name."""
    return [
        {
            **found.profile.as_json(),
            "scope": found.scope,
            "updated_at": None if found.updated_at is None else format_time(found.updated_at),
        }
        for _name, found in sorted(definitions(connection, org_id, wg_id).items())
    ]


__all__ = [
    "SCOPE_ORG",
    "SCOPE_WG",
    "Definition",
    "check_name",
    "definitions",
    "delete_definition",
    "effective",
    "intersect",
    "listing",
    "put_definition",
    "resolve",
    "snapshot",
]
