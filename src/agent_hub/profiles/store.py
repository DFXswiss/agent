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
  below it, also to children started before it was set; no session ever has more than an ancestor. Without any
  snapshot: None, every right (A1, E-11).
- **Orchestrator mode** (ADR-112 section 2, supersedes "every snapshot along the chain" of ADR-094 section 1 for this
  one profile): an `orchestrator` snapshot binds only the session it belongs to, and the task's only its main
  sessions. A child's effective profile leaves out every orchestrator snapshot of its ancestors and of its task:
  `delegable(session)` is what a session may give a child, and a child started with a profile must lie within it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.profiles.model import (
    ANALYSIS,
    BUILTIN,
    NAME_RE,
    REACHES,
    SCOPE_BUILTIN,
    SCOPE_ORG,
    SCOPE_WG,
    Profile,
    binds_children,
    from_json,
)

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Definition:
    """A profile a name resolves to in a workgroup, with where it is defined."""

    scope: str
    profile: Profile
    updated_at: datetime | None


def intersect(profiles: Iterable[Profile]) -> Profile | None:
    """The intersection of `profiles` (innermost first), None for none."""
    found = list(profiles)
    if not found:
        return None
    operations = frozenset.intersection(*(item.operations for item in found))
    reads = REACHES[min(REACHES.index(item.reads) for item in found)]
    return Profile(found[0].name, operations, reads)


def definitions(connection: Connection, org_id: UUID | str, wg_id: UUID | str) -> dict[str, Definition]:
    """Every profile name usable in the workgroup with what it resolves to (module docstring)."""
    found: dict[str, Definition] = {name: Definition(SCOPE_BUILTIN, profile, None) for name, profile in BUILTIN.items()}
    rows = connection.execute(
        "SELECT scope, name, operations, reads, updated_at FROM hub.agent_profile"
        " WHERE (scope = 'org' AND scope_id = %s) OR (scope = 'wg' AND scope_id = %s)"
        " ORDER BY scope = 'wg', name",
        (org_id, wg_id),
    ).fetchall()
    for scope, name, operations, reads, updated_at in rows:
        if name not in BUILTIN:  # a row stored before a role of its name existed never shadows the role (ADR-112)
            found[name] = Definition(scope, Profile(name, frozenset(operations), reads), updated_at)
    return found


def resolve(connection: Connection, org_id: UUID | str, wg_id: UUID | str, name: str) -> Profile | None:
    """The profile `name` resolves to in the workgroup, None for an unknown name."""
    found = definitions(connection, org_id, wg_id).get(name)
    return None if found is None else found.profile


def _chain(connection: Connection, session_id: UUID | str) -> tuple[list[Profile | None], Profile | None]:
    """The snapshots along the session's chain (itself first, then its parents) and the task's snapshot."""
    rows = connection.execute(
        "WITH RECURSIVE chain AS ("
        " SELECT id, parent_session_id, task_id, agent_profile, 0 AS up FROM hub.session WHERE id = %s"
        " UNION ALL SELECT p.id, p.parent_session_id, p.task_id, p.agent_profile, c.up + 1"
        " FROM hub.session p JOIN chain c ON p.id = c.parent_session_id)"
        " SELECT c.agent_profile, t.agent_profile FROM chain c JOIN hub.task t ON t.id = c.task_id ORDER BY c.up",
        (session_id,),
    ).fetchall()
    return [from_json(row[0]) for row in rows], (from_json(rows[0][1]) if rows else None)


def _binding(chain: list[Profile | None], task: Profile | None, *, own: bool) -> Profile | None:
    """The intersection of the snapshots that bind (module docstring); `own`: the first entry of `chain` is the
    session asked about (its own orchestrator snapshot binds it), else every entry is an ancestor of a child."""
    found = [
        snapshot
        for index, snapshot in enumerate(chain)
        if snapshot is not None and ((own and index == 0) or binds_children(snapshot))
    ]
    main = own and len(chain) == 1
    if task is not None and (main or binds_children(task)):
        found.append(task)
    return intersect(found)


def effective(connection: Connection, session_id: UUID | str) -> Profile | None:
    """The effective profile of a session (module docstring)."""
    return _binding(*_chain(connection, session_id), own=True)


def delegable(connection: Connection, session_id: UUID | str) -> Profile | None:
    """What the session may give a child (ADR-112 section 2): its effective profile without any orchestrator snapshot
    of its chain or of its task - exactly the effective profile of a child it starts without a profile of its own."""
    return _binding(*_chain(connection, session_id), own=False)


def for_task(connection: Connection, task_id: UUID | str, profile: Profile) -> Profile:
    """The snapshot of `profile` for a child of the task: on an analysis task (ADR-097 section 2) it keeps the name
    `analysis` with the profile's types and reach, so the marker holds along the whole chain of sessions."""
    marked = cast(
        tuple[bool],
        connection.execute("SELECT analysis IS NOT NULL FROM hub.task WHERE id = %s", (task_id,)).fetchone(),
    )
    return Profile(ANALYSIS, profile.operations, profile.reads) if marked[0] else profile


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
    "delegable",
    "delete_definition",
    "effective",
    "intersect",
    "listing",
    "put_definition",
    "resolve",
    "snapshot",
]
