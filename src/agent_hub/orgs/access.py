"""The accounts and access of an organization's members (`GET /v1/orgs/{org}/access`, 03-api.md section 4.3).

An admin of the organization reads, for every enabled current user member, how the member's account can reach the
platform: its sign-in passkeys (`hub.passkey`, never the approval passkeys of `hub.approval_passkey`), its active agent
pairings (`hub.agent` in state `active`) and its valid browser sessions (`hub.browser_session`: not ended, not expired,
signed in with a passkey that is not removed). Read only: the route writes its read-log row and, on the first page,
only the ask for the totals (`access_totals.request`); it changes nothing else.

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
figures stay complete and the member names how many are not listed (`sessions_unlisted`). Every read is bounded by the
page. The totals of the whole organization are counted by the hub's job (`agent_hub.orgs.access_totals`), never in the
request: the first page (no `after`) carries the stored totals with the time of their count (`totals`, null before the
first count) and whether a count runs or is due (`counting`); a later page carries neither (`totals` null, `counting`
false).

A page that shows some rows of the members asks for those alone (`members`, at most `agent_hub.events.chosen.CHOSEN_MAX`
user IDs, no cursor): the answer holds the current user members among them and, like a first page, the totals. An ID
that names no current user member of this organization is left out, whatever else it names, so the answer tells nothing
about an account elsewhere. `detail=false` gives each member's figures without the items they count: no `passkeys`,
`agents` and `sessions_unlisted`, and the hub counts in the database (`access_totals.COUNTS`) instead of reading them;
its page holds at most `FIGURES_MAX` members, also by default.

An answer to `after`, `limit` or `members` also names `total`: the current user members of the organization, disabled
accounts included, whatever the page holds - the rows all pages have together, while `totals.accounts` is what the job
counted of the enabled ones. It is counted in the snapshot of the page and bounded: `TOTAL_MAX` + 1 says "more than
`TOTAL_MAX`".
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.events.chosen import CHOSEN_MAX
from agent_hub.orgs import access_totals

Connection = psycopg.Connection[Any]

PAGE_DEFAULT = 100
PAGE_MAX = 200
FIGURES_MAX = CHOSEN_MAX
"""The default and largest page with `detail=false`: the rows a list shows. Only a list asks for figures alone, and a
page of 200 of them took more than 100 ms in single requests (inventory of contracts/changes/LISTS-MEMBERS.md)."""
TOTAL_MAX = 10_000
"""The most members `total` counts exactly; the contract's `maximum` is one more."""
SESSIONS_LISTED = 20
"""The most valid browser sessions listed per passkey; the count of the passkey stays complete."""

RESTRICTED_TIMES = "times"
RESTRICTED_REGISTERED = "registered_at"

_MEMBERS = (
    "SELECT m.principal_id, m.role, p.disabled_at IS NULL, p.created_at, e.received_at,"
    " EXISTS (SELECT 1 FROM hub.invite i WHERE i.registered_user = m.principal_id AND i.org_id = m.org_id)"
    " FROM hub.org_member m JOIN hub.principal p ON p.id = m.principal_id"
    " JOIN hub.membership_entry e ON e.org_id = m.org_id AND e.seq = m.joined_seq"
    " WHERE m.org_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL AND m.principal_id"
)
"""The current user members with their role, whether the account is enabled, its registration, when it
joined (the received time of its joining entry: `org_member` is a projection of the membership log, so the entry of
its `joined_seq` always exists, as `agent_hub.monitoring.capacity` reads it too) and whether an invitation of this
organization registered it; ends with the column `_PAGE` or `_CHOSEN` goes on with."""
_PAGE = f"{_MEMBERS} > %s ORDER BY m.principal_id LIMIT %s"
"""One page after the cursor."""
_CHOSEN = f"{_MEMBERS} = ANY(%s) ORDER BY m.principal_id"
"""The members among the IDs of `members`."""
_TOTAL = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.org_member m WHERE m.org_id = %s AND m.kind = 'user'"
    " AND m.removed_seq IS NULL LIMIT %s) AS c"
)
"""The number of the organization's current user members, at most the bound (`TOTAL_MAX` + 1)."""
_COUNTED = (
    "SELECT om.principal_id, k.live, k.removed, a.active, a.inactive, s.sessions"
    f" FROM unnest(%(users)s::uuid[]) AS om(principal_id){access_totals.COUNTS}"
)
"""The figures of single members (`detail=false`)."""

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


def shown_time(value: datetime | None, shown: bool) -> str | None:
    """A time as the answer gives it: null where it is withheld (module docstring, "Privacy") or there is none."""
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
    joined: datetime
    registered_here: bool
    passkeys: dict[bytes, _Passkey] = field(default_factory=dict)
    removed_passkeys: int = 0
    agents: list[tuple[bool, bool, datetime, datetime | None, datetime | None]] = field(default_factory=list)
    inactive_agents: int = 0

    def figures(self) -> tuple[int, int, int, int, int]:
        """Passkeys, removed passkeys, agents, inactive agents, sessions: as `_COUNTED` gives them."""
        sessions = sum(len(passkey.sessions) for passkey in self.passkeys.values())
        return len(self.passkeys), self.removed_passkeys, len(self.agents), self.inactive_agents, sessions


def _members(
    connection: Connection, org: UUID, after: UUID, limit: int, chosen: Sequence[UUID] | None
) -> list[_Member]:
    if chosen is None:
        rows = connection.execute(_PAGE, (org, after, limit)).fetchall()
    else:
        rows = connection.execute(_CHOSEN, (org, list(chosen))).fetchall()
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


def _counted(
    connection: Connection, members: dict[UUID, _Member], now: datetime
) -> dict[UUID, tuple[int, int, int, int, int]]:
    """The figures of the enabled members of the page, counted by the database (`_COUNTED`)."""
    users = [user for user, member in members.items() if member.enabled]
    if not users:
        return {}
    rows = connection.execute(_COUNTED, {"users": users, "at": now}).fetchall()
    return {UUID(str(row[0])): (int(row[1]), int(row[2]), int(row[3]), int(row[4]), int(row[5])) for row in rows}


def agent_kind(remote: bool, hosted: bool) -> str:
    """How an agent was paired: `hosted` (the platform's hosted orchestrator), `remote` (from another computer) or
    `local` (on the computer of the confirming browser, over the loopback)."""
    return "hosted" if hosted else "remote" if remote else "local"


def _figures_json(figures: tuple[int, int, int, int, int] | None) -> dict[str, Any]:
    """`counts` and `inactive` of a member, both null for a disabled account."""
    if figures is None:
        return {"counts": None, "inactive": None}
    passkeys, removed, agents, inactive, sessions = figures
    return {
        "counts": {"passkeys": passkeys, "agents": agents, "permanent": passkeys + agents, "sessions": sessions},
        "inactive": {"passkeys": removed, "agents": inactive},
    }


def _base_json(member: _Member, viewer: UUID) -> dict[str, Any]:
    """What an answer gives of every member, with and without the items."""
    own = member.user == viewer
    registered = own or member.registered_here
    restricted = [] if own else [RESTRICTED_TIMES]
    if not registered:
        restricted.insert(0, RESTRICTED_REGISTERED)
    return {
        "user_id": str(member.user),
        "role": member.role,
        "own": own,
        "enabled": member.enabled,
        "joined_at": format_time(member.joined),
        "registered_at": shown_time(member.registered, registered),
        "restricted": restricted,
    }


def _member_json(member: _Member, viewer: UUID) -> dict[str, Any]:
    own = member.user == viewer
    base = _base_json(member, viewer)
    if not member.enabled:
        return {**base, **_figures_json(None), "sessions_unlisted": 0, "passkeys": [], "agents": []}
    passkeys = []
    for number, passkey in enumerate(member.passkeys.values(), start=1):
        passkeys.append(
            {
                "number": number,
                "created_at": shown_time(passkey.created, own),
                "last_used_at": shown_time(passkey.used, own),
                "sessions": len(passkey.sessions),
                "session_list": [
                    {"started_at": shown_time(started, own), "expires_at": shown_time(expires, own)}
                    for started, expires in passkey.sessions[:SESSIONS_LISTED]
                ],
            }
        )
    agents = [
        {
            "number": number,
            "kind": agent_kind(remote, hosted),
            "created_at": shown_time(created, own),
            "activated_at": shown_time(claimed, own),
            "last_used_at": shown_time(used, own),
        }
        for number, (remote, hosted, created, claimed, used) in enumerate(member.agents, start=1)
    ]
    return {
        **base,
        **_figures_json(member.figures()),
        "sessions_unlisted": sum(
            max(0, len(passkey.sessions) - SESSIONS_LISTED) for passkey in member.passkeys.values()
        ),
        "passkeys": passkeys,
        "agents": agents,
    }


ZERO = UUID(int=0)


def overview(
    connection: Connection,
    org: UUID,
    viewer: UUID,
    now: datetime,
    *,
    after: UUID | None,
    limit: int,
    chosen: Sequence[UUID] | None = None,
    detail: bool = True,
    counted_all: bool = False,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/access` (module docstring); the caller checks `org:admin` in the same
    snapshot and, for the first page and for `chosen` (`members`), has asked for the totals (`access_totals.request`).
    `chosen` comes without a cursor and is no page: no more of it follows. `counted_all`: the answer names `total`."""
    found = _members(connection, org, after or ZERO, limit + 1, chosen)
    page = found if chosen is not None else found[:limit]
    members = {member.user: member for member in page}
    if detail:
        _fill(connection, members, now)
        shown = [_member_json(member, viewer) for member in page]
    else:
        counted = _counted(connection, members, now)
        shown = [{**_base_json(member, viewer), **_figures_json(counted.get(member.user))} for member in page]
    totals, counting = access_totals.read(connection, org, now) if after is None else (None, False)
    total = {}
    if counted_all:
        row = connection.execute(_TOTAL, (org, TOTAL_MAX + 1)).fetchone()
        assert row is not None  # an aggregate always answers one row
        total = {"total": int(row[0])}
    return {
        "org_id": str(org),
        "as_of": format_time(now),
        "totals": totals,
        "counting": counting,
        "members": shown,
        "next_after": str(page[-1].user) if len(found) > len(page) else None,
        **total,
    }
