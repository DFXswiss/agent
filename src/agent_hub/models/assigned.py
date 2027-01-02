"""The sessions that count for a subscription in the choice of KONZEPT E-73 (ADR-818 section 4).

What the choice compares is defined in [KONZEPT E-73](docs/platform/KONZEPT.md#e-73) alone. This module is the one
implementation of its count; every place that chooses a subscription asks `sessions` (or `sent`, in two steps): the
access decision (`agent_hub.models.access`), the program of a new task or subagent (`agent_hub.agents.choice`) and the
program of a hosted orchestrator (`agent_hub.agents.hosted_choice`). It says how the hub recognizes such a session.

**One record is one subscription.** An order names the record by its ID, or no record at all: then it is the marked
record of the session's owner (`limits.ACCESS_KEY`). A key of either form counts the sessions of both (`named` in
`COUNT`), on every device and in every organization. A session has one current order, so it counts once.

**A session counts** (`COUNTS`) while its current order is carried out by its runner (`applied`), names the subscription
and does not wait, and

- it works: `hub.session.state` is `working`, as stored; or
- it is on its way into work: one of `STARTING`, the states of 02-data-model.md section 2.4.1 between the placement or
  the resume and `working`; or
- the hub gave it a further order and its interrupted turn goes on under that by itself: it is `idle` or `suspended`,
  the order is not its first (`seq`), and a continuation is due. The hub knows that in two ways. `retry_wait_until`
  names when the turn a refusal ended is continued (the outbox item `session_wait` with the cause `model_retry`, or
  `agent_hub.sessions.model_wake`): it counts until `derive.RETRY_STARTS_S` after that time, as everywhere, so one that
  was handed over or given up, whose time stays as it was, does not count again with every new order; and the order is
  younger than `RETRIES_WITHIN`, the longest wait of the schedule. And a pause for its access (`PAUSES`) cut a turn when
  the session left `working` with the pause or within `CUT` before it (`_TURN_CUT`), for an order younger than
  `CONTINUES_WITHIN`, the longest time until the runner asks the access again. The periodic review of a session that has
  nothing to continue sets neither, so its order counts nowhere; a session that never goes on stops counting then.

Every other session counts from the moment its state says that it works or starts again. A task whose program the hub
chose for a subscription counts there too until its first session has an order (`WAITING`): the choice assigned it
before there is an order to read.

The caller that records an order and the one that chooses a program for a task that starts both hold
`access.ACCESS_LOCK` from this read to their commit (`access.lock_placements`), so the next one of either counts it."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.models import limits, refusals
from agent_hub.sessions.derive import RETRY_STARTS_S
from agent_hub.subscription_kinds import SUBSCRIPTIONS
from agent_hub.subscriptions.reported import by_owner

Connection = psycopg.Connection[Any]
STARTING = (
    "requested",
    "vm_assigning",
    "vm_ready",
    "sandbox_ready",
    "agent_starting",
    "prompt_delivering",
    "resuming",
)
"""The session states on the way into work (module docstring)."""
PAUSES = ("model_quota_exhausted", "model_switched")
"""The reasons of a suspension the runner makes for the session's access and ends by itself once the order names one
without a wait (`agent_runner.model.fallback`)."""
CONTINUES_WITHIN = limits.PROBE
"""How long after its order a session whose turn a pause cut counts (module docstring)."""
RETRIES_WITHIN = timedelta(seconds=sum(refusals.WAITS[-1]))
"""How long after its order a session whose refused turn is continued counts (module docstring)."""
CUT = timedelta(seconds=60)
"""How long before the suspension the turn a pause cut may have ended: the runner interrupts it first, and the guest
reports that end by itself."""


def _listed(words: Sequence[str]) -> str:
    return ", ".join(f"'{word}'" for word in words)


_TURN_CUT = (
    "COALESCE((SELECT n.received_at >= s.active_at - %(cut)s FROM hub.session_transition n WHERE n.session_id = s.id"
    " AND n.seq = 1 + (SELECT max(w.seq) FROM hub.session_transition w WHERE w.session_id = s.id"
    " AND w.state = 'working')), false)"
)
"""SQL over a suspended session `s`: the transition that ended its last work came with the suspension (whose time is
`active_at`) or at most `CUT` before; read by the primary key of `hub.session_transition`."""
COUNTS = (
    "(a.wait IS NULL AND (s.state = 'working' OR s.state IN (" + _listed(STARTING) + ")"
    " OR (s.state IN ('idle', 'suspended') AND a.seq > 1"
    " AND ((a.decided_at > %(retried)s AND COALESCE(s.retry_wait_until > %(started)s, false))"
    " OR (a.decided_at > %(paused)s AND s.state = 'suspended' AND s.state_reason IN (" + _listed(PAUSES) + ")"
    " AND " + _TURN_CUT + ")))))"
)
"""SQL over a session `s` and its applied order `a`: the session counts (module docstring)."""
WAITING = (
    "SELECT c.access_key AS name, count(DISTINCT s.task_id) AS tasks FROM hub.session s"
    " JOIN hub.task_combination c ON c.task_id = s.task_id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND s.device_id IS NULL AND s.depth = 0 AND c.access_key IS NOT NULL"
    " AND NOT COALESCE((SELECT true FROM hub.session o JOIN hub.session_access a ON a.session_id = o.id"
    " WHERE o.task_id = s.task_id LIMIT 1), false) GROUP BY c.access_key"
)
"""The tasks that wait for their first placement, by the key of the access the hub chose their program for: from the
partial index `session_live`. A task any session of which ever had an order is none of them; that is asked per waiting
task (a correlated subquery), never as a join over every order kept."""
_KINDS = _listed([entry.kind for entry in SUBSCRIPTIONS])
_OWN_KEY = (
    "(CASE c.kind "
    + " ".join(
        f"WHEN '{entry.kind}' THEN '{limits.own_key('', None if by_owner(entry.kind, True) else entry.family)}'"
        for entry in SUBSCRIPTIONS
    )
    + " END || c.owner_id::text)"
)
"""SQL over a marked subscription record `c`: the key of its owner's own subscription (`limits.own_key`)."""
_ASKED = (
    "WITH asked AS MATERIALIZED (SELECT key, since, n"
    " FROM unnest(%(keys)b::text[], %(since)s::timestamptz[]) WITH ORDINALITY AS k(key, since, n)),"
    # both names of a marked record: its ID and the key of its owner's own subscription
    " named AS MATERIALIZED (SELECT n, key AS name FROM asked"
    " UNION ALL SELECT k.n, " + _OWN_KEY + " FROM hub.credential c JOIN asked k ON k.key = c.id::text"
    " WHERE c.id = ANY(%(records)b::text[]::uuid[]) AND c.is_primary AND c.kind IN (" + _KINDS + ")"
    " UNION ALL SELECT k.n, c.id::text FROM hub.credential c JOIN asked k ON k.key = " + _OWN_KEY + ""
    " WHERE c.owner_id = ANY(%(owners)b::text[]::uuid[]) AND c.is_primary AND c.kind IN (" + _KINDS + ")),"
)
"""The asked keys with their positions, and the names each one counts under (`COUNT`, `TOTAL`)."""
_TASKS = (
    "SELECT COALESCE(sum(w.tasks), 0) AS tasks FROM named m JOIN waiting w ON w.name = m.name WHERE m.n = k.n) w"
)
_TRIES = "h.runs AND h.name = k.key AND h.decided_at >= k.since"
"""Over an order `h` and an asked key `k`: a session runs on the key by an order since its probation began."""


def _live(which: str) -> str:
    """The live sessions with an order their runner carried out, `which` of them: everything `COUNT`, `TOTAL` and
    `OWN` know of a session, written once."""
    return (
        " live AS MATERIALIZED (SELECT s.id, s.task_id, s.device_id, s.owner_id, a.kind, a.source, a.key, a.decided_at,"
        " a.wait IS NULL AS runs, " + COUNTS + " AS counts"
        " FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
        " WHERE s.state NOT IN ('stopped', 'failed') AND a.applied" + which + "),"
    )


def _held(ids: bool) -> str:
    """The subscription each session of `live` holds, under the one name its order gives it; with `ids` also the
    session (`TOTAL`, `OWN`). A session has one order, so it is one row at most."""
    first, second = ("l.id, ", "s.id, ") if ids else ("", "")
    return (
        " held AS MATERIALIZED (SELECT " + first + "l.key AS name, l.runs, l.counts, l.decided_at FROM live l"
        " WHERE l.key IS NOT NULL"
        " UNION ALL SELECT " + second + limits.ACCESS_KEY.format(key="s.key", order="s") + ", false, s.counts,"
        " s.decided_at"
        " FROM live s LEFT JOIN hub.device d ON d.id = s.device_id" + limits.PROGRAM_JOIN + ""
        " WHERE s.key IS NULL AND s.kind = 'subscription')"
    )


COUNT = (
    _ASKED + _live(" AND s.id <> %(session)s") + _held(False) + ","
    " waiting AS MATERIALIZED (" + WAITING + ")"
    " SELECT k.n, h.counted, h.tried, w.tasks FROM asked k CROSS JOIN LATERAL ("
    "SELECT count(*) FILTER (WHERE h.counts) AS counted,"
    " max(h.decided_at) FILTER (WHERE " + _TRIES + ") AS tried"
    " FROM named m JOIN held h ON h.name = m.name WHERE m.n = k.n) h CROSS JOIN LATERAL (" + _TASKS
)
"""One row per asked key with its position (from 1): the sessions that count for it (`COUNTS`), the newest time since
which a live session that runs on it holds its order, among those since its probation began (`Used.tried`), and the
tasks that wait for their first placement there (`WAITING`). Everything comes from the live sessions (`session_live`)
and their orders by the primary key: an ended session's order stays in `hub.session_access` for good (E-66) and is never
read. The keys go in the binary format as in `limits._ACTIVE`; the times stay text, because mostly every one is None,
and a binary array of nothing but None names no element type."""
TOTAL = (
    _ASKED + _live("") + _held(True) + ","
    " waiting AS MATERIALIZED (" + WAITING + ")"
    " SELECT k.n, h.counted, h.ids, h.times, w.tasks, (SELECT array_agg(m.name) FROM named m WHERE m.n = k.n)"
    " FROM asked k CROSS JOIN LATERAL (SELECT count(*) FILTER (WHERE h.counts) AS counted,"
    " (array_agg(h.id ORDER BY h.decided_at DESC, h.id) FILTER (WHERE " + _TRIES + "))[1:2] AS ids,"
    " (array_agg(h.decided_at ORDER BY h.decided_at DESC, h.id) FILTER (WHERE " + _TRIES + "))[1:2] AS times"
    " FROM named m JOIN held h ON h.name = m.name WHERE m.n = k.n) h CROSS JOIN LATERAL (" + _TASKS
)
"""`COUNT` over every live session, none left out, for the looks of one pass (`Placed`): per asked key the sessions
that count, the two sessions that hold the newest orders of `Used.tried` with those times (newest first), the waiting
tasks, and every name the key counts under (`named`, each as often as it is one). Taking one session's own row (`OWN`)
out of this answer gives exactly what `COUNT` answers for that session: a session is one row of `held`, so it is
counted once per name of the key that is its own, and the newest order of the others is the first of the two that is
not its own."""
OWN = (
    "WITH" + _live(" AND s.id = ANY(%(sessions)s)") + _held(True) + " SELECT h.id, h.name, h.counts FROM held h"
)
"""The row of `held` of each of some sessions: the name it holds a subscription under and whether it counts (`COUNTS`),
none for a session without such an order. What `COUNT` leaves out for that session (`Placed`)."""


@dataclass(frozen=True)
class Used:
    """The other sessions on one subscription (`COUNT`)."""

    count: int = 0
    """How many sessions the choice counts for it, the waiting tasks included."""
    tried: datetime | None = None
    """The newest time since which a live session that runs on it holds its order, since the subscription's probation
    began (`limits.probation`): None without a probation or such a session. Every live session whose order names the
    record by its ID and does not wait is asked, also an idle one, which does not count: a probation asks when the
    record was last given to somebody."""
    waiting: int = 0
    """The tasks among `count` that wait for their first placement."""


NOBODY = Used()
"""No other session on a subscription."""


def sessions(
    connection: Connection, session: Any, keys: Sequence[str], probation: Mapping[str, datetime | None], now: datetime
) -> dict[str, Used]:
    """The other sessions that count for each of the subscriptions `keys` at `now` (module docstring): the ID of a
    record, or the key of an owner's own subscription (`limits.own_key`). `session` is the one that is decided and never
    counts; `probation`: since when a record is on probation (`limits.probation`)."""
    return sent(connection, session, keys, probation, now)()


def sent(
    connection: Connection, session: Any, keys: Sequence[str], probation: Mapping[str, datetime | None], now: datetime
) -> Callable[[], dict[str, Used]]:
    """`sessions` in two steps (as `limits.rate_limited_sent`): its statement is sent now, read by the call of the
    result."""
    unique = list(dict.fromkeys(keys))
    if not unique:
        return dict
    answer = connection.execute(COUNT, values(session, unique, probation, now))

    def read() -> dict[str, Used]:
        found = dict.fromkeys(unique, NOBODY)
        for position, counted, tried, tasks in answer.fetchall():
            found[unique[int(position) - 1]] = Used(int(counted) + int(tasks), tried, int(tasks))
        return found

    return read


def values(
    session: Any, keys: Sequence[str], probation: Mapping[str, datetime | None], now: datetime
) -> dict[str, Any]:
    """The parameters of `COUNT` for the distinct `keys`."""
    return {
        "keys": list(keys),
        "since": [probation.get(key) for key in keys],
        "records": [key for key in keys if limits.RECORD_RE.fullmatch(key)],
        "owners": [limits.owned(key)[1] for key in keys if key.startswith(limits.OWN)],
        "session": session,
        **_times(now),
    }


def _times(now: datetime) -> dict[str, Any]:
    """The parameters of `COUNTS` at `now`."""
    return {
        "retried": now - RETRIES_WITHIN,
        "started": now - timedelta(seconds=RETRY_STARTS_S),
        "paused": now - CONTINUES_WITHIN,
        "cut": CUT,
    }


class Placed:
    """The count of `sessions` for the looks of one piece of a pass (`agent_hub.models.access.Piece`), in two set
    reads instead of one `COUNT` per look: the answer for every live session (`TOTAL`), read once per key, its
    probation and the time of the pass, and the own row of each session of the piece (`OWN`), read in one statement.
    `sent` answers from both exactly what `COUNT` answers for that session from the same rows (`TOTAL`).

    Only a look uses it (`access.changes`): nothing is decided by it, a decision counts again under `ACCESS_LOCK`
    (`COUNT`), and the pass drops it after every decision it makes and after `access.FRESH_SECONDS`, so a look never
    counts from rows older than that."""

    def __init__(self, connection: Connection, sessions: Sequence[Any], now: datetime) -> None:
        self.now = now
        rows = connection.execute(OWN, {"sessions": list(sessions), **_times(now)}).fetchall()
        self._own = {str(session): (str(name), bool(counts)) for session, name, counts in rows}
        self._totals: dict[tuple[str, datetime | None], tuple[int, list[tuple[str, datetime]], int, list[str]]] = {}

    def sent(
        self, connection: Connection, session: Any, keys: Sequence[str], probation: Mapping[str, datetime | None]
    ) -> Callable[[], dict[str, Used]]:
        """`sent` of the module for one of the sessions it was made for, at its time: at most one statement, for the
        keys not asked yet."""
        unique = list(dict.fromkeys(keys))
        asked = [(key, probation.get(key)) for key in unique]
        missing = [pair for pair in asked if pair not in self._totals]
        answer = None
        if missing:
            names = [key for key, _since in missing]
            answer = connection.execute(TOTAL, values(None, names, dict(missing), self.now))

        def read() -> dict[str, Used]:
            if answer is not None:
                for position, counted, ids, times, tasks, named in answer.fetchall():
                    newest = [(str(one), at) for one, at in zip(ids or (), times or (), strict=True)]
                    self._totals[missing[int(position) - 1]] = (int(counted), newest, int(tasks), list(named))
            own = self._own.get(str(session))
            found = {}
            for pair in asked:
                counted, newest, tasks, named = self._totals[pair]
                if own is not None and own[1]:
                    counted -= named.count(own[0])
                tried = next((at for one, at in newest if one != str(session)), None)
                found[pair[0]] = Used(counted + tasks, tried, tasks)
            return found

        return read


def waiting(connection: Connection, keys: Sequence[str]) -> dict[str, int]:
    """How many tasks wait for their first placement on each of the accesses `keys` (`WAITING`): for an access that is
    no subscription, an own API key."""
    rows = connection.execute(f"SELECT name, tasks FROM ({WAITING}) w WHERE name = ANY(%s::text[])", (list(keys),))
    return {row[0]: int(row[1]) for row in rows.fetchall()}
