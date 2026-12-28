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
answered by a credential, and neither is a pin without a record a runner opens (DFX access, a relayed family)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, pinning
from agent_hub.features import OFF
from agent_hub.models import access
from agent_hub.scheduler import settings
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS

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


_KINDS = ", ".join(f"'{kind}'" for kind in sorted(SUBSCRIPTION_KINDS))
SERVES = (
    f"(NOT c.kind = ANY(ARRAY[{_KINDS}])"
    " OR (SELECT u.since FROM hub.subscription_own_use u WHERE u.credential_id = c.id) IS NOT NULL)"
)
"""SQL over a credential `c` of a person: it gives the person's own sessions access. A subscription does only while it
serves them (`hub.subscription_own_use`); one that is stored for organizations alone does not. A scalar subquery by the
primary key, never `EXISTS`: the planner may hash that over the whole table
(`agent_hub.contexts.watch._START_FACTS`)."""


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
