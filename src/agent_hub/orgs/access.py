"""The accounts and access of an organization's members (`GET /v1/orgs/{org}/access`, 03-api.md section 4.3).

An admin of the organization reads, for every enabled current user member, how the member's account can reach the
platform: its sign-in passkeys (`hub.passkey`, never the approval passkeys of `hub.approval_passkey`), its active agent
pairings (`hub.agent` in state `active`) and its valid browser sessions (`hub.browser_session`: not ended, not expired,
signed in with a passkey that is not removed). Read only: the route changes nothing but its read-log row.

Counting:

- an account counts once, also with no access at all; a disabled account (`principal.disabled_at`) is listed as
  `enabled: false` without figures or details, and counts in no total;
- `permanent` = passkeys + agents of the enabled accounts; `sessions` stands apart from it;
- removed passkeys and agent pairings that are not active (confirmed and never claimed, or revoked) count only in
  `inactive`, never in an active figure;
- `devices` counts the organization's active device members by kind (`org`, `platform`): workspace devices, never a
  person's access; a device is never attributed to a user.

Privacy (owner order of 2026-12-19 on #1811): passkeys, agent pairings and browser sessions belong to the account, not
to one organization, and their times tell when the person was active anywhere on the platform. So the hub gives the
times of a credential and of a session (set up, activated, last used, started, valid until) only for the reader's own
account; for every other member the item stays, numbered and with its kind, its times are null and the member names
`times` in `restricted`. The registration of an account is given for the reader's own account and for an account that
was registered with an invitation of this organization, else null with `registered_at` in `restricted`. `joined_at`
(when the member joined this organization) is this organization's own fact and always given. Nothing identifies a key,
a session or a pairing: no credential, key, session or pairing ID, no address and no token leaves the hub; the items are
numbered per member in the order they were set up.

Bounds: one page of members (`limit`, default `PAGE_DEFAULT`, at most `PAGE_MAX`) after the cursor `after` (a member's
user ID, ascending), `next_after` when more follow; per passkey at most `SESSIONS_LISTED` sessions are listed, the
figures stay complete. The totals cover the whole organization and come from one statement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time

Connection = psycopg.Connection[Any]

PAGE_DEFAULT = 100
PAGE_MAX = 200
SESSIONS_LISTED = 20
"""The most valid browser sessions listed per passkey; the count of the passkey stays complete."""

RESTRICTED_TIMES = "times"
RESTRICTED_REGISTERED = "registered_at"

_MEMBERS = (
    "SELECT m.principal_id, m.role, p.disabled_at IS NULL, p.created_at, e.received_at,"
    " EXISTS (SELECT 1 FROM hub.invite i WHERE i.registered_user = m.principal_id AND i.org_id = m.org_id)"
    " FROM hub.org_member m JOIN hub.principal p ON p.id = m.principal_id"
    " LEFT JOIN hub.membership_entry e ON e.org_id = m.org_id AND e.seq = m.joined_seq"
    " WHERE m.org_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id > %s"
    " ORDER BY m.principal_id LIMIT %s"
)
"""One page of the current user members with their role, whether the account is enabled, its registration, when it
joined (the received time of its joining entry) and whether an invitation of this organization registered it."""

_PASSKEYS = (
    "SELECT user_id, credential_id, created_at, last_used_at, removed_at IS NULL FROM hub.passkey"
    " WHERE user_id = ANY(%s) ORDER BY user_id, created_at, credential_id"
)

_SESSIONS = (
    "SELECT user_id, credential_id, created_at, expires_at FROM hub.browser_session"
    " WHERE user_id = ANY(%s) AND ended_at IS NULL AND expires_at > %s ORDER BY created_at DESC, key_id"
)
"""The valid browser sessions of the page's members (the partial index `browser_session_live`); the link to a live
passkey is checked against `_PASSKEYS`."""

_AGENTS = (
    "SELECT user_id, remote, session_id IS NOT NULL, created_at, claimed_at, last_used_at FROM hub.agent"
    " WHERE user_id = ANY(%s) AND state = 'active' ORDER BY user_id, created_at, id"
)

_AGENTS_INACTIVE = (
    "SELECT user_id, count(*) FROM hub.agent WHERE user_id = ANY(%s) AND state IN ('confirmed', 'revoked')"
    " GROUP BY user_id"
)

_TOTALS = (
    "SELECT count(*), count(*) FILTER (WHERE om.role = 'admin'), coalesce(sum(k.live), 0),"
    " coalesce(sum(k.removed), 0), coalesce(sum(a.active), 0), coalesce(sum(a.inactive), 0),"
    " coalesce(sum(s.sessions), 0)"
    " FROM hub.org_member om"
    " CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE removed_at IS NULL) AS live,"
    " count(*) FILTER (WHERE removed_at IS NOT NULL) AS removed"
    " FROM hub.passkey WHERE user_id = om.principal_id) k"
    " CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE state = 'active') AS active,"
    " count(*) FILTER (WHERE state IN ('confirmed', 'revoked')) AS inactive"
    " FROM hub.agent WHERE user_id = om.principal_id) a"
    " CROSS JOIN LATERAL (SELECT count(*) AS sessions FROM hub.browser_session bs"
    " JOIN hub.passkey pk ON pk.credential_id = bs.credential_id AND pk.user_id = bs.user_id"
    " AND pk.removed_at IS NULL"
    " WHERE bs.user_id = om.principal_id AND bs.ended_at IS NULL AND bs.expires_at > %(now)s) s"
    " WHERE om.org_id = %(org)s AND om.kind = 'user' AND om.removed_seq IS NULL"
    " AND (SELECT p.disabled_at IS NULL FROM hub.principal p WHERE p.id = om.principal_id)"
)
"""The totals of the organization's enabled current user members in one statement: per member one probe of its
principal and of each index of its user ID (`passkey_user`, `agent_user`, `browser_session_live`), so the statement
grows with the members and their own items, never with the tables (a hash join over every principal, agent and session
of the platform did before)."""

_DEVICES = (
    "SELECT d.kind, count(*) FROM hub.org_member om JOIN hub.device d ON d.id = om.principal_id"
    " WHERE om.org_id = %s AND om.kind = 'device' AND om.removed_seq IS NULL AND d.state = 'active'"
    " GROUP BY d.kind"
)


def _time(value: datetime | None, shown: bool) -> str | None:
    return format_time(value) if shown and value is not None else None


@dataclass
class _Passkey:
    created: datetime
    used: datetime
    sessions: list[tuple[datetime, datetime]] = field(default_factory=list)


@dataclass
class _Member:
    user: UUID
    role: str
    enabled: bool
    registered: datetime
    joined: datetime | None
    registered_here: bool
    passkeys: dict[bytes, _Passkey] = field(default_factory=dict)
    removed_passkeys: int = 0
    agents: list[tuple[bool, bool, datetime, datetime | None, datetime | None]] = field(default_factory=list)
    inactive_agents: int = 0


def _members(connection: Connection, org: UUID, after: UUID, limit: int) -> list[_Member]:
    rows = connection.execute(_MEMBERS, (org, after, limit)).fetchall()
    return [
        _Member(UUID(str(user)), str(role), bool(enabled), created, joined, bool(here))
        for user, role, enabled, created, joined, here in rows
    ]


def _fill(connection: Connection, members: dict[UUID, _Member], now: datetime) -> None:
    """The passkeys, sessions and agents of the enabled members of the page."""
    users = [user for user, member in members.items() if member.enabled]
    if not users:
        return
    for user, credential, created, used, live in connection.execute(_PASSKEYS, (users,)).fetchall():
        member = members[UUID(str(user))]
        if live:
            member.passkeys[bytes(credential)] = _Passkey(created, used)
        else:
            member.removed_passkeys += 1
    for user, credential, started, expires in connection.execute(_SESSIONS, (users, now)).fetchall():
        passkey = members[UUID(str(user))].passkeys.get(bytes(credential))
        if passkey is not None:  # a session of a removed passkey is no valid access
            passkey.sessions.append((started, expires))
    for user, remote, hosted, created, claimed, used in connection.execute(_AGENTS, (users,)).fetchall():
        members[UUID(str(user))].agents.append((bool(remote), bool(hosted), created, claimed, used))
    for user, count in connection.execute(_AGENTS_INACTIVE, (users,)).fetchall():
        members[UUID(str(user))].inactive_agents = int(count)


def agent_kind(remote: bool, hosted: bool) -> str:
    """How an agent was paired: `hosted` (the platform's hosted orchestrator), `remote` (from another computer) or
    `local` (on the computer of the confirming browser, over the loopback)."""
    return "hosted" if hosted else "remote" if remote else "local"


def _member_json(member: _Member, viewer: UUID) -> dict[str, Any]:
    own = member.user == viewer
    registered = own or member.registered_here
    restricted = [] if own else [RESTRICTED_TIMES]
    if not registered:
        restricted.insert(0, RESTRICTED_REGISTERED)
    base: dict[str, Any] = {
        "user_id": str(member.user),
        "role": member.role,
        "own": own,
        "enabled": member.enabled,
        "joined_at": None if member.joined is None else format_time(member.joined),
        "registered_at": _time(member.registered, registered),
        "restricted": restricted,
    }
    if not member.enabled:
        return {**base, "counts": None, "inactive": None, "passkeys": [], "agents": []}
    passkeys = []
    for number, passkey in enumerate(member.passkeys.values(), start=1):
        passkeys.append(
            {
                "number": number,
                "created_at": _time(passkey.created, own),
                "last_used_at": _time(passkey.used, own),
                "sessions": len(passkey.sessions),
                "session_list": [
                    {"started_at": _time(started, own), "expires_at": _time(expires, own)}
                    for started, expires in passkey.sessions[:SESSIONS_LISTED]
                ],
            }
        )
    agents = [
        {
            "number": number,
            "kind": agent_kind(remote, hosted),
            "created_at": _time(created, own),
            "activated_at": _time(claimed, own),
            "last_used_at": _time(used, own),
        }
        for number, (remote, hosted, created, claimed, used) in enumerate(member.agents, start=1)
    ]
    sessions = sum(len(passkey.sessions) for passkey in member.passkeys.values())
    return {
        **base,
        "counts": {
            "passkeys": len(passkeys),
            "agents": len(agents),
            "permanent": len(passkeys) + len(agents),
            "sessions": sessions,
        },
        "inactive": {"passkeys": member.removed_passkeys, "agents": member.inactive_agents},
        "passkeys": passkeys,
        "agents": agents,
    }


def _totals(connection: Connection, org: UUID, now: datetime) -> dict[str, Any]:
    row = connection.execute(_TOTALS, {"org": org, "now": now}).fetchone()
    accounts, admins, passkeys, removed, agents, inactive_agents, sessions = (int(value) for value in row or ())
    devices = dict.fromkeys(("org", "platform"), 0)
    for kind, count in connection.execute(_DEVICES, (org,)).fetchall():
        devices[str(kind)] = int(count)
    return {
        "accounts": {"total": accounts, "admins": admins, "members": accounts - admins},
        "access": {"permanent": passkeys + agents, "passkeys": passkeys, "agents": agents, "sessions": sessions},
        "inactive": {"passkeys": removed, "agents": inactive_agents},
        "devices": devices,
    }


ZERO = UUID(int=0)


def overview(
    connection: Connection, org: UUID, viewer: UUID, now: datetime, *, after: UUID | None, limit: int
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/access` (module docstring); the caller checks `org:admin` in the same
    snapshot."""
    found = _members(connection, org, after or ZERO, limit + 1)
    page = found[:limit]
    members = {member.user: member for member in page}
    _fill(connection, members, now)
    return {
        "org_id": str(org),
        "as_of": format_time(now),
        **_totals(connection, org, now),
        "members": [_member_json(member, viewer) for member in page],
        "next_after": str(page[-1].user) if len(found) > limit else None,
    }
