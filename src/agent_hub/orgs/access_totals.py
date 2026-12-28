"""The totals of an organization's accounts and access, counted by the hub's job, never in a request (ADR-1811
section 5, rule E-87, ADR-1191 section 4).

The totals of `GET /v1/orgs/{org}/access` cover every enabled current user member of the organization, so counting
them grows with the organization. The route therefore only reads them from `hub.org_access_totals`, one row per
organization, and asks for them: it sets `requested_at` (`request`, at most once per `REQUEST_SECONDS`, in a
transaction of its own). The job `orgs.access_totals` (every `INTERVAL_SECONDS`) counts every organization asked for in
the last `WINDOW_SECONDS` whose totals are older than `RECOUNT_SECONDS`, missing or half counted, in steps of at most
`STEP_MEMBERS` members (`count_step`): each step one transaction under the organization's advisory lock, its sums kept
in `run_counts` with the last member counted (`run_after`), so its statements are bounded by the step, never by the
organization. The count's moment is `run_at` (when its first step began): a session counts when it was valid then.
The last step stores the totals with `counted_at = run_at` and the devices; until the first count the route answers
`totals: null` and `counting: true`.

What counts is `agent_hub.orgs.access`'s rule: every enabled current user member once, sign-in passkeys not removed,
agent pairings in state `active`, valid browser sessions of live passkeys; removed and inactive items apart; the active
device members by kind. A member who joins, leaves or changes between two steps of one count is counted as the step
that reached it saw it; the next count is exact again.

The row is derived from the tables it counts and replaced by the job's own steps only (class `3c`): no row is deleted,
and it is not exported (a restored hub counts again when its first admin asks).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction

Connection = psycopg.Connection[Any]

STEP_MEMBERS = 200
"""The most members one step counts (one transaction, its statements bounded by it)."""
INTERVAL_SECONDS = 10.0
"""How often the job looks for organizations to count."""
REQUEST_SECONDS = 60
"""How seldom a request renews its ask (`requested_at`): at most one write per organization and minute."""
RECOUNT_SECONDS = 60
"""How old totals may be before the job counts again for an organization that is asked for."""
WINDOW_SECONDS = 600
"""How long an ask keeps an organization counted: nobody looks at the page, nothing is counted."""
ORGS_PER_PASS = 100
"""The most organizations one pass of the job counts; the rest wait for the next pass."""
ACCESS_LOCK = 1811
"""The first key of the organization's advisory lock of a step (the second is the hash of its ID)."""
SUMS = 7
"""accounts, admins, passkeys, removed passkeys, agents, inactive agents, sessions."""

_REQUEST = (
    "INSERT INTO hub.org_access_totals (org_id, requested_at) SELECT %(org)s, %(now)s"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.org_access_totals f WHERE f.org_id = %(org)s"
    " AND f.requested_at >= %(now)s - make_interval(secs => %(renew)s))"
    " ON CONFLICT (org_id) DO UPDATE SET requested_at = EXCLUDED.requested_at"
    " WHERE hub.org_access_totals.requested_at < EXCLUDED.requested_at - make_interval(secs => %(renew)s)"
)
"""The ask. A fresh row gives the statement nothing to insert, so it neither locks nor writes: the read waits for no
disk at its commit and for no other holder of the row (`ON CONFLICT` alone locks the row also when its `WHERE` then
changes nothing). Of several requests that find the row stale at once one renews it: the others wait for its commit and
find it fresh by the second `WHERE`."""

_READ = (
    "SELECT counted_at, accounts, admins, passkeys, removed_passkeys, agents, inactive_agents, sessions, org_devices,"
    " platform_devices, run_at IS NOT NULL FROM hub.org_access_totals WHERE org_id = %s"
)

_DUE = (
    "SELECT org_id FROM hub.org_access_totals WHERE requested_at > %(since)s"
    " AND (run_at IS NOT NULL OR counted_at IS NULL OR counted_at < %(stale)s)"
    " ORDER BY requested_at DESC, org_id LIMIT %(limit)s"
)

COUNTS = (
    " CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE removed_at IS NULL) AS live,"
    " count(*) FILTER (WHERE removed_at IS NOT NULL) AS removed"
    " FROM hub.passkey WHERE user_id = om.principal_id) k"
    " CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE state = 'active') AS active,"
    " count(*) FILTER (WHERE state IN ('confirmed', 'revoked')) AS inactive"
    " FROM hub.agent WHERE user_id = om.principal_id) a"
    " CROSS JOIN LATERAL (SELECT count(*) AS sessions FROM hub.browser_session bs"
    " JOIN hub.passkey pk ON pk.credential_id = bs.credential_id AND pk.user_id = bs.user_id"
    " AND pk.removed_at IS NULL"
    " WHERE bs.user_id = om.principal_id AND bs.ended_at IS NULL AND bs.expires_at > %(at)s) s"
)
"""The counts of the account `om.principal_id` at `%(at)s`: `k.live`, `k.removed`, `a.active`, `a.inactive` and
`s.sessions`, each by one probe of an index of the user's ID (`passkey_user`, `agent_user`, `browser_session_live`). One
rule for a step of the totals and for the figures of single members (`agent_hub.orgs.access`)."""

_STEP = (
    "SELECT om.principal_id, om.role = 'admin', k.live, k.removed, a.active, a.inactive, s.sessions"
    f" FROM hub.org_member om{COUNTS}"
    " WHERE om.org_id = %(org)s AND om.kind = 'user' AND om.removed_seq IS NULL AND om.principal_id > %(after)s"
    " AND (SELECT p.disabled_at IS NULL FROM hub.principal p WHERE p.id = om.principal_id)"
    " ORDER BY om.principal_id LIMIT %(limit)s"
)
"""One step: the counts (`COUNTS`) of the next `STEP_MEMBERS` enabled current user members after the cursor, each by one
probe of its principal."""

_DEVICES = (
    "SELECT d.kind, count(*) FROM hub.org_member om JOIN hub.device d ON d.id = om.principal_id"
    " WHERE om.org_id = %s AND om.kind = 'device' AND om.removed_seq IS NULL AND d.state = 'active'"
    " GROUP BY d.kind"
)

_MOVE = (
    "UPDATE hub.org_access_totals SET run_at = %(at)s, run_after = %(after)s, run_counts = %(sums)s"
    " WHERE org_id = %(org)s"
)

_STORE = (
    "UPDATE hub.org_access_totals SET counted_at = %(at)s, accounts = %(s0)s, admins = %(s1)s, passkeys = %(s2)s,"
    " removed_passkeys = %(s3)s, agents = %(s4)s, inactive_agents = %(s5)s, sessions = %(s6)s,"
    " org_devices = %(org_devices)s, platform_devices = %(platform_devices)s,"
    " run_at = NULL, run_after = NULL, run_counts = NULL WHERE org_id = %(org)s"
)

ZERO = UUID(int=0)


def request(connection: Connection, org: UUID, now: datetime) -> None:
    """Ask the job for the totals of `org` (module docstring); one statement, written at most once per
    `REQUEST_SECONDS`."""
    connection.execute(_REQUEST, {"org": org, "now": now, "renew": REQUEST_SECONDS})


def read(connection: Connection, org: UUID, now: datetime) -> tuple[dict[str, Any] | None, bool]:
    """The stored totals of `org` as the route answers them (None before the first count) and whether a count runs or
    is due."""
    row = connection.execute(_READ, (org,)).fetchone()
    if row is None:
        return None, True
    counted_at, accounts, admins, passkeys, removed, agents, inactive, sessions, org_devices, platform, running = row
    if counted_at is None:
        return None, True
    stale = counted_at < now - timedelta(seconds=RECOUNT_SECONDS)
    totals = {
        "as_of": format_time(counted_at),
        "accounts": {"total": accounts, "admins": admins, "members": accounts - admins},
        "access": {"permanent": passkeys + agents, "passkeys": passkeys, "agents": agents, "sessions": sessions},
        "inactive": {"passkeys": removed, "agents": inactive},
        "devices": {"org": org_devices, "platform": platform},
    }
    return totals, bool(running) or stale


def count_step(connection: Connection, org: UUID, now: datetime) -> bool:
    """One step of the count of `org` in a transaction of its own (module docstring); whether more steps follow. False
    when another process holds the organization's lock, when nothing asks for it any more or when the step stored the
    totals."""
    with connection.transaction():
        locked = connection.execute(
            "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, pg_catalog.hashtext(%s))", (ACCESS_LOCK, str(org))
        ).fetchone()
        if locked != (True,):
            return False
        row = connection.execute(
            "SELECT run_at, run_after, run_counts FROM hub.org_access_totals WHERE org_id = %s", (org,)
        ).fetchone()
        if row is None:
            return False
        run_at, after, sums = row
        if run_at is None:
            run_at, after, sums = now, ZERO, [0] * SUMS
        members = connection.execute(
            _STEP, {"org": org, "after": after, "at": run_at, "limit": STEP_MEMBERS}
        ).fetchall()
        sums = list(sums)
        for _, admin, *figures in members:
            sums[0] += 1
            sums[1] += int(bool(admin))
            for index, value in enumerate(figures, start=2):
                sums[index] += int(value)
        if len(members) == STEP_MEMBERS:
            connection.execute(_MOVE, {"org": org, "at": run_at, "after": members[-1][0], "sums": Jsonb(sums)})
            return True
        devices = dict.fromkeys(("org", "platform"), 0)
        for kind, count in connection.execute(_DEVICES, (org,)).fetchall():
            devices[str(kind)] = int(count)
        connection.execute(
            _STORE,
            {
                "org": org,
                "at": run_at,
                **{f"s{index}": value for index, value in enumerate(sums)},
                "org_devices": devices["org"],
                "platform_devices": devices["platform"],
            },
        )
        return False


def due(connection: Connection, now: datetime) -> list[UUID]:
    """The organizations asked for in the last `WINDOW_SECONDS` whose totals are missing, half counted or older than
    `RECOUNT_SECONDS`, the newest ask first, at most `ORGS_PER_PASS`."""
    rows = connection.execute(
        _DUE,
        {
            "since": now - timedelta(seconds=WINDOW_SECONDS),
            "stale": now - timedelta(seconds=RECOUNT_SECONDS),
            "limit": ORGS_PER_PASS,
        },
    ).fetchall()
    return [UUID(str(row[0])) for row in rows]


def count_totals(context: Any) -> int:
    """One pass of the job `orgs.access_totals`: every due organization counted to its end, each step with a
    connection of its own; how many organizations were counted."""
    with transaction(context.pool) as connection:
        orgs = due(connection, context.clock())
    for org in orgs:
        while True:
            with context.pool.connection() as connection:
                if not count_step(connection, org, context.clock()):
                    break
    return len(orgs)
