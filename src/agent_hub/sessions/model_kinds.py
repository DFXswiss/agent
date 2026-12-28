"""Which stored model credentials give a failed main session its access: the one rule for both agent programs.

A main session that found no model access fails with `model_access_unavailable`, or - when its task is pinned to a
combination (ADR-1027) - with `combination_unavailable` and the detail `credential` of its access decision
(`hub.session_access.cause`). What the platform does next asks this module for the kinds of `hub.credential` that would
serve the session (`serving`), so a login never starts a hopeless attempt of a task of the other program:

- `agent_hub.sessions.model_retry`: the attempts after the owner stored a credential, in the write, on the scheduler's
  worker and by the job, and the one after a failure whose credential arrived meanwhile (ADR-079 section 4, ADR-2431);
- `agent_hub.sessions.recovery` (ADR-371) and `agent_hub.contexts.watch`: whether the owner holds such a credential, so
  the failure is one of the platform.

Of these kinds a subscription counts only while it serves its owner's own sessions (`SERVES`).

The rule: a pinned task takes exactly the kind of its pin, as `agent_hub.agents.pinning.effective` holds it now; a task
without an effective pin takes the first program's own kinds its owner's preference walks (`agent_hub.models.access
.plan`). `combination_unavailable` with any other detail (`device_runtime`, `relay`, `feature_off`, ...) is not
answered by a credential, and neither is a pin without a record a runner opens (DFX access, a relayed family).

Beside the own access the walk of a task (`agent_hub.models.access`) takes the subscriptions the one release rule gives
the task's organization (`agent_hub.subscriptions.shared.released_in`, ADR-788; for an admin's private organization also
those of the organizations it is served for, ADR-1907). So a further subscription of the owner counts for a task exactly
where that rule releases it (`released`): one released to nobody, or only to another organization, starts no attempt,
and the task waits for a login."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, OFF
from agent_hub.models import access
from agent_hub.orgs.logs import platform_state
from agent_hub.scheduler import settings
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS
from agent_hub.subscriptions import shared

Connection = psycopg.Connection[Any]
REASONS = (access.UNAVAILABLE, combinations.UNAVAILABLE)
"""The failure reasons of a session that found no model access (a pinned task's is the second)."""
FIRST_KINDS = tuple(access.CREDENTIAL.values())
"""The kinds of the first agent program."""
MODEL_KINDS = FIRST_KINDS + tuple(
    item.credential_kind for item in combinations.ALLOWED if item.further and not item.relayed
)
"""Every credential kind that gives a session model access (05-runner.md section 10.1), of both agent programs."""
NO_KINDS: frozenset[str] = frozenset()
SERVES = f"({shared.OWN_RECORD.format(owner='c.owner_id')} OR NOT {shared.SERVING_KIND})"
"""SQL over a credential `c` of a person: it gives the person's own sessions access - a subscription while it is the
person's own one (`shared.OWN_RECORD`), an API key always."""

FACTS = (
    "pg_catalog.jsonb_build_object('reason', s.state_reason,"
    " 'detail', (SELECT a.cause->>'detail' FROM hub.session_access a WHERE a.session_id = s.id),"
    " 'pinned', (SELECT ARRAY[c.agent_program, c.provider_family, c.access_kind] FROM hub.task_combination c"
    " WHERE c.task_id = t.id),"
    " 'preference', (SELECT u.model_access FROM hub.user_settings u WHERE u.user_id = t.owner_id))"
)
"""SQL over a session `s` (`id`, `state_reason`) of a task `t` (`id`, `owner_id`): what `serving` decides on, one
column, each fact one read by a primary key. A read selects it instead of filtering by it, so it stops at its limit."""
OF_SESSION = "SELECT " + FACTS + " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s"


def serving(facts: Mapping[str, Any]) -> frozenset[str]:
    """The credential kinds that give the session of `facts` (`FACTS`) its access, none when no login helps it."""
    reason = facts["reason"]
    if reason not in REASONS or (reason == combinations.UNAVAILABLE and facts["detail"] != combinations.CREDENTIAL):
        return NO_KINDS
    known = settings.access()
    pinned = None if facts["pinned"] is None else combinations.find(*facts["pinned"])
    held = pinning.effective(pinned, OFF if known is None else known.features)
    if held.unavailable is not None:
        return NO_KINDS
    if held.combination is None:
        steps = access.plan(facts["preference"] or "auto")
        return frozenset(access.CREDENTIAL[step] for step in steps if step in access.CREDENTIAL)
    if held.combination.further:
        return frozenset({held.combination.credential_kind}) & frozenset(MODEL_KINDS)
    kind = access.CREDENTIAL.get(held.combination.kind)
    return NO_KINDS if kind is None else frozenset({kind})


def of_session(connection: Connection, session_id: UUID, reason: str | None) -> frozenset[str]:
    """`serving` of a session that fails with `reason`, which its row need not name yet; a reason no credential
    answers reads nothing."""
    if reason not in REASONS:
        return NO_KINDS
    row = connection.execute(OF_SESSION, (session_id,)).fetchone()
    assert row is not None  # the caller holds the session's row
    return serving({**row[0], "reason": reason})


@dataclass(frozen=True)
class Waiting:
    """A session without an access: its task's organization and owner, and the kinds that serve it (`serving`)."""

    org: UUID
    owner: UUID
    kinds: frozenset[str]


FURTHER = (
    "SELECT k.id, c.id, c.kind FROM unnest(%s::uuid[], %s::uuid[]) k(id, owner) JOIN hub.session s ON s.id = k.id"
    " JOIN hub.credential c ON c.owner_id = k.owner AND c.kind = ANY(%s)"
    " WHERE NOT %s OR c.updated_at > s.created_at"
)
"""Of each session with its task's owner the owner's records of the asked subscription kinds; with the last value true
only those stored after the session was created."""


def released(connection: Connection, waiting: Mapping[UUID, Waiting], *, since_start: bool = False) -> set[UUID]:
    """The sessions of `waiting` whose task's owner holds a subscription that the release rule gives the task's
    organization (module docstring); with `since_start` one stored after the session was created. A few statements for
    all of them, one while no owner holds a subscription that serves the session, none while no session takes one."""
    asked = {session: item for session, item in waiting.items() if item.kinds & SUBSCRIPTION_KINDS}
    if not asked:
        return set()
    owners = [item.owner for item in asked.values()]
    kinds = sorted({kind for item in asked.values() for kind in item.kinds & SUBSCRIPTION_KINDS})
    rows = connection.execute(FURTHER, (list(asked), owners, kinds, since_start)).fetchall()
    held = [(session, record) for session, record, kind in rows if kind in asked[session].kinds]
    if not held:
        return set()
    known = settings.access()
    admin_on = known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES)
    served = {str(item.org): [str(item.org)] for item in asked.values()}
    for private, orgs in shared.admin_orgs_by(connection, sorted(served), on=admin_on).items():
        served[private] += orgs
    platform = None if known is None else platform_state(connection, known.root_key)
    releases = shared.released_in(connection, sorted({org for orgs in served.values() for org in orgs}), platform)
    to = {release.id: release.orgs() for release in releases}
    return {
        session for session, record in held if not set(served[str(asked[session].org)]).isdisjoint(to.get(record, ()))
    }


def released_to(
    connection: Connection, task: TaskRow, session_id: UUID, reason: str | None, *, since_start: bool = False
) -> bool:
    """`released` for the session of the task that fails with `reason`."""
    waiting = Waiting(task.org_id, task.owner_id, of_session(connection, session_id, reason))
    return bool(released(connection, {session_id: waiting}, since_start=since_start))
