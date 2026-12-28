"""Which stored model credentials give a failed main session its access: the one rule for both agent programs.

A main session that found no model access fails with `model_access_unavailable`, or - when its task is pinned to a
combination (ADR-1027) - with `combination_unavailable` and the detail `credential` of its access decision
(`hub.session_access.cause`). What the platform does next asks this module for the kinds of `hub.credential` that would
serve the session (`serving`), so a login never starts a hopeless attempt of a task of the other program:

- `agent_hub.sessions.model_retry`: the attempts after the owner stored a credential, in the write, on the scheduler's
  worker and by the job, and the one after a failure whose credential arrived meanwhile (ADR-079 section 4, ADR-2431);
- `agent_hub.sessions.recovery` (ADR-371) and `agent_hub.contexts.watch`: whether the owner holds such a credential, so
  the failure is one of the platform.

A kind alone does not serve: a record of the owner counts only when a session of the task may run on it (`usable`), as
the walk of the access decision takes it (`agent_hub.models.access`) - as the owner's own access
(`agent_hub.subscriptions.shared.OWN_RECORD`; an API key always is one), or as a further subscription the one release
rule gives the task's organization (`shared.released_in`, ADR-788, for an admin's private organization also through the
organizations it is served for, ADR-1907). A further subscription released to nobody, or only to another organization,
starts no attempt: that task waits for a login.

The rule: a pinned task takes exactly the kind of its pin, as `agent_hub.agents.pinning.effective` holds it now; a task
without an effective pin takes the first program's own kinds its owner's preference walks (`agent_hub.models.access
.plan`). `combination_unavailable` with any other detail (`device_runtime`, `relay`, `feature_off`, ...) is not
answered by a credential, and neither is a pin without a record a runner opens (DFX access, a relayed family)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
HELD = (
    "SELECT DISTINCT pg_catalog.jsonb_build_array(c.kind, CASE WHEN NOT"
    f" ({shared.OWN_RECORD.format(owner='c.owner_id')} OR NOT {shared.SERVING_KIND}) THEN c.id END)"
    " FROM hub.credential c WHERE c.owner_id = <owner> AND c.kind = ANY(%(model_kinds)s)"
)
"""SQL over an owner (in place of `<owner>`): the records of `model_kinds` the owner holds, as `Holding.held`."""
_HELD_BY = HELD.replace("<owner>", "%(owner)s")
_HELD_SINCE = _HELD_BY + " AND c.updated_at > (SELECT s.created_at FROM hub.session s WHERE s.id = %(session)s)"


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
class Holding:
    """What the owner of a task without an access holds: the task's organization, its owner, the kinds that serve its
    session (`serving`) and the owner's records (`HELD`) as `[kind, id]`, the ID None for the owner's own access of that
    kind."""

    org: UUID
    owner: UUID
    kinds: frozenset[str]
    held: Sequence[Sequence[str | None]]


def usable(connection: Connection, holdings: Mapping[UUID, Holding]) -> set[UUID]:
    """The keys of `holdings` whose owner holds a record that serves the session (module docstring). The releases are
    read once for all of them, and only when one holds nothing but further subscriptions of a kind that serves it."""
    found: set[UUID] = set()
    asked: dict[UUID, tuple[str, set[str]]] = {}
    for key, item in holdings.items():
        records = {record for kind, record in item.held if kind in item.kinds}
        if None in records:
            found.add(key)
        elif records:
            asked[key] = (str(item.org), {str(record) for record in records})
    if not asked:
        return found
    known = settings.access()
    admin_on = known is not None and known.features.enabled(ADMIN_PRIVATE_ACCESSES)
    served = {org: [org] for org, _records in asked.values()}
    for private, orgs in shared.admin_orgs_by(connection, sorted(served), on=admin_on).items():
        served[private] += orgs
    platform = None if known is None else platform_state(connection, known.root_key)
    releases = shared.released_in(connection, sorted({org for orgs in served.values() for org in orgs}), platform)
    released = {str(release.id): release.orgs() for release in releases}
    for key, (org, records) in asked.items():
        if any(not set(served[org]).isdisjoint(released.get(record, ())) for record in records):
            found.add(key)
    return found


def holds(
    connection: Connection, task: TaskRow, session_id: UUID, reason: str | None, *, since_start: bool = False
) -> bool:
    """The task's owner holds a record that gives the session, which fails with `reason`, its access (`of_session`,
    `usable`); with `since_start` one stored after the session was created."""
    kinds = of_session(connection, session_id, reason)
    if not kinds:
        return False
    names = {"owner": task.owner_id, "model_kinds": sorted(kinds), "session": session_id}
    rows = connection.execute(_HELD_SINCE if since_start else _HELD_BY, names).fetchall()
    held = [row[0] for row in rows]
    return bool(usable(connection, {session_id: Holding(task.org_id, task.owner_id, kinds, held)}))
