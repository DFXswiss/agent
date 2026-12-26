"""Who makes an admin of an organization that holds its KAS login (ADR-418, "Never to a session").

Every active admin reads the organization's KAS login, so while the organization holds it (`credentials.orgkas.held`,
whatever the switches say) a new admin is the act of a person or of an agent paired to no session. An agent paired to a
platform session (`orgs.append.Appender.session`, `agents.scope.session_paired`) gets `403 forbidden` with reason
`human_only`, as for its rotation of the organization's key (`subscriptions.orgowned.rotate_org`), for every entry that
makes an admin: an `invite` or an `admit` with the role `admin`, and a `role` change to it. An invitation of an admin
that such an agent created before the login was stored is no longer accepted while the login is held (the same answer to
the `accept`): an admin invites the person again. Without a KAS login nothing changes (ADR-1528).

`append_batch` asks this under the organization's lock, which the first store and the move of the KAS login hold too,
and after the log rules, so their refusals come first.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.log.state import ADMIN
from agent_hub.log.verify import VerifiedLog

Connection = psycopg.Connection[Any]
Body = dict[str, Any]
APPOINTING = frozenset({"invite", "admit", "role"})
"""The entry types whose `role` may make their subject an admin."""
_BY_SESSION = "SELECT 1 FROM hub.agent WHERE id = ANY(%s::uuid[]) AND session_id IS NOT NULL LIMIT 1"
"""Whether one of these authors is an agent paired to a platform session (primary key)."""


def appoints(body: Body) -> bool:
    """Whether the entry makes an admin, or invites one."""
    return body["type"] in APPOINTING and body.get("role") == ADMIN


def _inviters(before: VerifiedLog, bodies: Sequence[Body]) -> list[str]:
    """The authors of the invitations of an admin that `bodies` accept."""
    found = []
    for body in bodies:
        invite = before.state.invites.get(cast(str, body["invite_id"])) if body["type"] == "accept" else None
        if invite is not None and invite.role == ADMIN:
            found.append(cast(str, cast(Body, before.entries[invite.seq]["body"])["by"]))
    return found


def require_person(
    connection: Connection, org: UUID, before: VerifiedLog, bodies: Sequence[Body], *, session: bool
) -> None:
    """`403 forbidden` `human_only` for a batch whose new admin comes from an agent paired to a session while the
    organization holds its KAS login (module docstring); `session`: the appender is such an agent."""
    refused = session and any(appoints(body) for body in bodies)
    inviters = [] if refused else _inviters(before, bodies)
    if not refused and not inviters:
        return
    from agent_hub.credentials import orgkas  # noqa: PLC0415 - credentials -> platformjoin -> orgs.append is a cycle

    if not orgkas.held(connection, org):
        return
    if refused or connection.execute(_BY_SESSION, (inviters,)).fetchone() is not None:
        raise HubError("forbidden", detail={"reason": "human_only"})
