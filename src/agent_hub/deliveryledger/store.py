"""The statements of the ledger (ADR-2032 S1a, S1c; migrations `20261222182000_github_delivery_ledger` and
`20261223202833_github_delivery_redelivery`).

Every statement reads or writes by key, by the unique `(hook, delivery_id)`, through a partial index of the open gaps
that starts with `hook`, or by a range of the primary key of `hub.github_delivery_raw`, so it reads only the hook's own
gaps; every one that changes gaps changes at most `BATCH` of them, so each stays within its maximum whatever the tables
hold (ADR-1191; the job's statements are timed as the job's, `agent_hub.http.timing`;
`tests/platform/hub/monitoring/test_delivery_ledger_timing.py` asserts each plan). The open gaps per hook and reason are
counted on the hook's row as they open and close (`open_failed`, `open_signature`, `open_unstored`), so no reader counts
them.

- `claim`: the lease of one hook until `until` for the pass `holder`, its row made on first use; None while another
  pass holds it, and when one ended too recently (`rested`). `hold`, at the start of every later transaction of the
  pass, locks the row and answers whether the pass
  still holds it, so no write of a pass whose lease ran out lands (`ledger.LeaseLost`). `release` ends it.
- `stored_of`: which of the listed delivery IDs `hub.github_delivery_raw` holds (its unique index), each with the hook
  whose signature verified it and its arrival.
- `signing_of`, `set_signing`: which hook of the hub signed the webhook, and when (`signing`), on the hook's row.
- `open_gaps`: append the listed deliveries the hub does not hold, a settled refusal closed at once, with the attempt a
  redelivery names; a `failed` or `unstored` gap is due for its redelivery at once (`ask_at`), a `signature` gap not
  yet; the reasons of the rows that were new. A refusal `owner` of a delivery the mirror may read (`OURS`) and keeps
  that may carry a result (not `UNREAD`, no `check_suite` of `ASKED`) closes at once as a loss instead, `expired` with
  the reason `failed` (`LOST`).
  A new `signature` gap clears the hook's `armed_through` in the same statement, so the next arm
  makes it due through an accepted delivery the hook already knows (a delivery GitHub lists late,
  sent before the arm's accepted delivery).
- `settle_listed`: close as `settled` the open gaps whose delivery the route refused for good in a later attempt
  (`SETTLED`), with that refusal's reason, which the table's CHECK asks of `settled`; it returns the reasons they had
  while open, by which the hook's counts move, and how each closed: one refused `owner` whose repository the mirror
  holds, or that names none, closes `expired` with the reason it had and stays a loss (`OURS`).
- `close_stored`: close as `stored` the open gaps whose delivery arrived, reading the stored deliveries after the hook's
  cursor `stored_seq` in the order they arrived, with the listing and the arrival of each one that was asked for;
  `set_stored` moves the cursor.
- The statements of the redelivery (S1c) and of the read of a lost delivery's content are
  `agent_hub.deliveryledger.askstore`'s.
- `close_expired`, `close_for_import`, `close_signature_for_import`: close what GitHub no longer lists or what an import
  replaces.
- `save_walk`, `end_walk`, `import_done`, `failed`, `count_open`: the hook's row.
- `health`, `newest_gaps`, `newest_delivery`: what the operator's route, the textfile and a first walk read.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.deliveryledger import signing
from agent_hub.deliveryledger.listing import Attempt

BATCH = 50
"""Gaps one closing statement changes at most; the job repeats it while it changed `BATCH`. On one core 500 took 102 ms
in the test of 2 001 missing deliveries, and 100 took up to 124 ms beside three more test workers under coverage."""
STORED_BATCH = 200
"""Stored deliveries `close_stored` reads after the hook's cursor at most: four passes' worth at the measured peak of
6 417 deliveries an hour (54 a pass)."""
SETTLED = {400: "request", 403: "owner", 413: "size"}
"""The answers of the route that GitHub would get again, by the reason a gap keeps (plan section 5.1)."""
HELD = (409,)
"""Answers besides `2XX` that mean the hub holds the delivery: `409` is the route's replay guard."""
OPEN_REASONS = ("failed", "signature", "unstored")
"""The reasons of open gaps, each with its partial index and its count on the hook's row."""
REASONS = ("failed", "signature", "unstored", *SETTLED.values())
"""Every reason of a gap (migration)."""
CLOSED_BY = ("stored", "settled", "expired", "import")
"""Every way a gap closes (migration)."""


@dataclass(frozen=True)
class Claimed:
    """The state of a hook a pass starts from (migration header)."""

    compared_through: datetime | None
    compared_at: datetime | None
    swept_through: datetime | None
    walk_cursor: str | None
    walk_top_at: datetime | None
    walk_started_at: datetime | None
    walk_missing: int
    walk_floor: datetime | None
    walk_sweep: bool
    walk_accepted_at: datetime | None
    stored_seq: int | None
    open_signature: int
    import_since: datetime | None
    import_until: datetime | None
    import_before: datetime | None
    first_floor: datetime | None
    accepted_at: datetime | None = None
    ask_hold_until: datetime | None = None
    ask_holds: int = 0
    address_state: str | None = None
    address_at: datetime | None = None
    armed_through: datetime | None = None


MISSING = ("failed", "unstored")
"""The reasons a walk counts as missing deliveries and an import closes (`ledger.MAX_MISSING`, plan section 5.2)."""


def reason_of(http_status: int) -> str | None:
    """The reason a listed attempt keeps as a gap: None for an answer of the route that means it holds the delivery
    (`2XX`, `HELD`; whether it really does is `ledger.compare_page`'s, `unstored`), a settled reason for a refusal the
    route keeps (`SETTLED`), `signature` for `401` and `failed` for every other answer or none."""
    if 200 <= http_status <= 299 or http_status in HELD:
        return None
    if http_status in SETTLED:
        return SETTLED[http_status]
    return "signature" if http_status == 401 else "failed"


CLAIM = (
    "INSERT INTO hub.gh_hook_health AS h (hook, kind, created_at, updated_at, lease_until, lease_holder)"
    " VALUES (%(hook)s, %(kind)s, %(now)s, %(now)s, %(until)s, %(holder)s)"
    " ON CONFLICT (hook) DO UPDATE SET lease_until = EXCLUDED.lease_until, lease_holder = EXCLUDED.lease_holder,"
    " updated_at = EXCLUDED.updated_at WHERE (h.lease_until IS NULL OR h.lease_until <= %(now)s)"
    " AND (%(rested)s::timestamptz IS NULL OR h.updated_at NOT BETWEEN %(rested)s::timestamptz AND %(now)s)"
    " RETURNING compared_through, compared_at, swept_through, walk_cursor, walk_top_at, walk_started_at, walk_missing,"
    " walk_floor, walk_sweep, walk_accepted_at, stored_seq, open_signature, import_since, import_until, import_before,"
    " first_floor, accepted_at, ask_hold_until, ask_holds, address_state, address_at, armed_through"
)


def claim(
    connection: Any,
    hook: str,
    kind: str,
    *,
    holder: UUID,
    until: datetime,
    now: datetime,
    rested: datetime | None = None,
) -> Claimed | None:
    """Take the hook's lease for the pass `holder` until `until` (module docstring); with `rested` only when no pass of
    any process wrote the hook's row since then (its end does, `release`). A row written later than `now`, by a clock
    set back since, counts as rested, so no clock keeps a hook from being compared."""
    row = connection.execute(
        CLAIM, {"hook": hook, "kind": kind, "now": now, "until": until, "holder": holder, "rested": rested}
    ).fetchone()
    if row is None:
        return None
    return Claimed(
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
        int(row[6]),
        row[7],
        bool(row[8]),
        row[9],
        row[10],
        int(row[11]),
        row[12],
        row[13],
        row[14],
        row[15],
        row[16],
        row[17],
        int(row[18]),
        row[19],
        row[20],
        row[21],
    )


HOLD = "SELECT 1 FROM hub.gh_hook_health WHERE hook = %s AND lease_holder = %s AND lease_until > %s FOR UPDATE"


def hold(connection: Any, hook: str, holder: UUID, now: datetime) -> bool:
    """Lock the hook's row for the transaction and answer whether the pass `holder` still holds its lease."""
    return connection.execute(HOLD, (hook, holder, now)).fetchone() is not None


def release(connection: Any, hook: str, holder: UUID, now: datetime) -> None:
    """End the lease of the pass `holder`; a lease another pass took since stays."""
    connection.execute(
        "UPDATE hub.gh_hook_health SET lease_until = NULL, lease_holder = NULL, updated_at = %s"
        " WHERE hook = %s AND lease_holder = %s",
        (now, hook, holder),
    )


STORED_OF = (
    "SELECT delivery_id, CASE WHEN headers ? 'x-hub-signature-256' THEN hook_id END, received_at"
    " FROM hub.github_delivery_raw WHERE delivery_id = ANY(%s)"
)


def stored_of(connection: Any, delivery_ids: Sequence[str]) -> dict[str, tuple[UUID, datetime] | None]:
    """The listed delivery IDs that `hub.github_delivery_raw` holds, each with the hub's hook whose signature verified
    it and its arrival; None for one the ledger took in from GitHub's record, which no signature verified (`contents`).
    The route stores nothing without a verified signature and `contents` leaves the signature out, so the hub itself
    decides whether a row has one; what a stored header says is never read."""
    if not delivery_ids:
        return {}
    rows = connection.execute(STORED_OF, (list(delivery_ids),)).fetchall()
    return {str(row[0]): None if row[1] is None else (UUID(str(row[1])), row[2]) for row in rows}


SIGNING = "SELECT signing FROM hub.gh_hook_health WHERE hook = %s"
SET_SIGNING = "UPDATE hub.gh_hook_health SET signing = %s, updated_at = %s WHERE hook = %s"


def signing_of(connection: Any, hook: str) -> list[signing.Run]:
    """Which hook of the hub signed the webhook `hook`, and when (`signing`)."""
    row = connection.execute(SIGNING, (hook,)).fetchone()
    return [] if row is None else signing.loaded(row[0])


def set_signing(connection: Any, hook: str, runs: Sequence[signing.Run], now: datetime) -> None:
    """Keep `runs` (`signing.merged`) on the hook's row, which the pass holds (`hold`)."""
    connection.execute(SET_SIGNING, (Jsonb(signing.dumped(runs)), now, hook))


OURS = "({repository} IS NULL OR EXISTS (SELECT 1 FROM hub.gh_repo m WHERE m.id = {repository}))"
"""Whether a delivery of the repository with GitHub's ID `repository` (an SQL expression) may be one the hub reads: the
mirror holds the repository, by its primary key - a delivery of it was stored before -, or GitHub's list named none, so
nobody knows whose it is. A refusal `owner` of such a delivery says nothing of whose it is (`open_gaps`,
`settle_listed`)."""
UNREAD = ("workflow_job",)
"""The events nothing of the hub reads: the mirror skips them (`agent_hub.ghmirror.checks`), the hand-off of the pull
requests has no part for them (`agent_hub.pulls.handoff`) and no reader of losses asks for them (every reader names its
events: `ghmirror.losses.CHECK_EVENTS`, `ghmirror.sessionread.PULL_EVENTS`, `automerge.mirrored.EVENTS`). A delivery of
one that the route refused says nothing anybody misses, so the refusal settles it as before (`open_gaps`)."""
SUITE = "check_suite"
ASKED = ("requested", "rerequested")
"""The actions of a `check_suite` (`SUITE`) that carry no result: GitHub asks an App that may write checks to run its
checks, whether the App subscribed or not, hundreds of times a day. Refused, such a delivery settles as before
(`open_gaps`). A `check_suite` `completed` carries a conclusion, which the hand-off of the pull requests reads, and one
whose action GitHub's list does not name may be one: both are a loss like every other event."""
LOST = "lost"
"""What `open_gaps` answers in place of a reason for a gap it closed at once as a loss (`OPEN_GAPS`): it was never
open, so it moves no open count and is no missing delivery of a walk."""
OPEN_GAPS = (
    "WITH t AS (SELECT u.*, u.re = 'owner' AND NOT COALESCE(u.e = ANY(%(unread)s::text[])"
    " OR (u.e = %(suite)s AND u.ac = ANY(%(asked)s::text[])), false) AND "
    + OURS.format(repository="u.rp")
    + " AS ours FROM unnest(%(ids)s::text[], %(events)s::text[], %(actions)s::text[], %(codes)s::integer[],"
    " %(reasons)s::text[], %(ats)s::timestamptz[], %(attempts)s::bigint[], %(repositories)s::bigint[])"
    " AS u(d, e, ac, s, re, da, at, rp)),"
    " i AS (INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, action, http_status, reason,"
    " delivered_at, listed_at, closed_at, closed_by, attempt_id, ask_at, repository_id)"
    " SELECT %(hook)s, d, e, ac, s, CASE WHEN ours THEN 'failed' ELSE re END, da, %(now)s,"
    " CASE WHEN re IN ('request', 'owner', 'size') THEN %(now)s::timestamptz END,"
    " CASE WHEN ours THEN 'expired' WHEN re IN ('request', 'owner', 'size') THEN 'settled' END, at,"
    " CASE WHEN re IN ('failed', 'unstored') THEN %(now)s::timestamptz END, rp FROM t"
    " ON CONFLICT (hook, delivery_id) DO NOTHING RETURNING reason, closed_by),"
    " a AS (UPDATE hub.gh_hook_health SET armed_through = NULL"
    " WHERE hook = %(hook)s AND armed_through IS NOT NULL"
    " AND EXISTS (SELECT 1 FROM i WHERE reason = 'signature'))"
    " SELECT CASE WHEN closed_by = 'expired' THEN '" + LOST + "' ELSE reason END FROM i"
)


def open_gaps(connection: Any, hook: str, gaps: Iterable[tuple[Attempt, str]], now: datetime) -> list[str]:
    """Append `(attempt, reason)` for each listed delivery the hub does not hold (module docstring); the reasons of the
    rows that were new, `LOST` for one closed at once as a loss.

    A delivery first seen as refused `owner` is closed at once. Where the mirror holds its repository, or GitHub's list
    named none (`OURS`), the refusal says nothing of whose it is, as in `settle_listed`: the gap closes `expired` with
    the reason `failed`, the one a delivery the route did not take has while it is lost, so every reader of losses
    counts it (`ghmirror.losses` leaves the reason `owner` out), one without a repository for every repository. The
    answer `403` stays in `http_status`. As `owner` a lost failed check would be hidden behind a newer pass of its name.
    A delivery of an event of `UNREAD`, and a `check_suite` with an action of `ASKED`, settles as `owner` all the same,
    and so does one that names a repository the mirror does not hold. An event or an action the list does not name
    exempts nothing."""
    found = list(gaps)
    if not found:
        return []
    rows = connection.execute(
        OPEN_GAPS,
        {
            "hook": hook,
            "now": now,
            "unread": list(UNREAD),
            "suite": SUITE,
            "asked": list(ASKED),
            "ids": [a.delivery_id for a, _ in found],
            "events": [a.event for a, _ in found],
            "actions": [a.action for a, _ in found],
            "codes": [a.status_code for a, _ in found],
            "reasons": [reason for _, reason in found],
            "ats": [a.delivered_at for a, _ in found],
            "attempts": [a.id for a, _ in found],
            "repositories": [a.repository_id for a, _ in found],
        },
    ).fetchall()
    return [str(row[0]) for row in rows]


SETTLE_LISTED = (
    "WITH o AS (SELECT g.id, g.reason AS was, t.re, t.re = 'owner' AND "
    + OURS.format(repository="g.repository_id")
    + " AS ours FROM unnest(%(ids)s::text[], %(reasons)s::text[],"
    " %(attempts)s::bigint[], %(ats)s::timestamptz[]) AS t(d, re, at, da)"
    " JOIN hub.gh_delivery_gap g ON g.hook = %(hook)s AND g.delivery_id = t.d"
    # one probe of the unique index per listed refusal: the limit keeps the planner from reading the table whole
    " LEFT JOIN LATERAL (SELECT true AS held FROM hub.github_delivery_raw r WHERE r.delivery_id = t.d LIMIT 1) h"
    " ON true"
    " WHERE g.closed_at IS NULL AND t.at IS DISTINCT FROM g.attempt_id AND t.da >= g.delivered_at"
    " AND h.held IS NULL)"
    " UPDATE hub.gh_delivery_gap g SET reason = CASE WHEN o.ours THEN g.reason ELSE o.re END, closed_at = %(now)s,"
    " closed_by = CASE WHEN o.ours THEN 'expired' ELSE 'settled' END FROM o"
    " WHERE g.id = o.id AND g.closed_at IS NULL RETURNING o.was, g.closed_by"
)


def settle_listed(connection: Any, hook: str, attempts: Iterable[Attempt], now: datetime) -> list[tuple[str, str]]:
    """Close as `settled`, with the reason of the refusal, the open gaps of the hook whose delivery the route refused
    for good in one of the listed `attempts` after the one the gap opened with (module docstring); the reason each gap
    had while it was open, and how it closed. A delivery the hub stored meanwhile is `close_stored`'s.

    A refusal `owner` of a delivery of a repository the mirror holds, or of none GitHub's list named (`OURS`), settles
    nothing: the hub reads that repository or may read it, so the refusal came from a binding that was missing then or
    from a hook that did not speak for it, and the delivery is lost like any other. Its gap closes `expired` with the
    reason it had, so every reader of losses counts it, one without a repository for every repository
    (`ghmirror.losses` leaves the reason `owner` out); as `owner` a lost failed check would be hidden behind a newer
    pass of its name. Only a gap that names a repository the mirror does not hold settles as `owner`."""
    refused: dict[str, Attempt] = {}
    for attempt in attempts:  # newest first: a delivery keeps its newest refusal
        if attempt.status_code in SETTLED:
            refused.setdefault(attempt.delivery_id, attempt)
    if not refused:
        return []
    found = list(refused.values())
    params = {
        "hook": hook,
        "now": now,
        "ids": [a.delivery_id for a in found],
        "reasons": [SETTLED[a.status_code] for a in found],
        "attempts": [a.id for a in found],
        "ats": [a.delivered_at for a in found],
    }
    return [(str(row[0]), str(row[1])) for row in connection.execute(SETTLE_LISTED, params).fetchall()]


CLOSE_STORED = (
    "WITH r AS (SELECT seq, delivery_id, received_at FROM hub.github_delivery_raw WHERE seq > %(after)s"
    " ORDER BY seq LIMIT %(n)s),"
    " c AS (UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'stored' FROM r"
    " WHERE g.hook = %(hook)s AND g.delivery_id = r.delivery_id AND g.closed_at IS NULL"
    " RETURNING g.reason, g.asks, g.listed_at, r.received_at)"
    " SELECT (SELECT count(*) FROM r), (SELECT max(seq) FROM r WHERE received_at < %(settled)s),"
    " ARRAY(SELECT reason FROM c),"
    " ARRAY(SELECT extract(epoch FROM received_at - listed_at)::float8 FROM c WHERE asks > 0)"
)


@dataclass(frozen=True)
class Stored:
    """What one `close_stored` read and closed: how many stored deliveries it read, the cursor it may move to, the
    closed gaps' reasons and, for each closed gap that was asked for, the seconds from its listing to its arrival."""

    read: int
    settled_seq: int | None
    closed: list[str]
    redelivered: list[float] = field(default_factory=list)


def close_stored(connection: Any, hook: str, *, after: int, settled: datetime, now: datetime) -> Stored:
    """Close as `stored` the open gaps of the hook whose delivery is among the next `STORED_BATCH` stored deliveries
    after `after` (by `seq`): how many it read, the newest `seq` among them that arrived before `settled` (the cursor
    may move there: a delivery that arrived since may still be committed out of order), the closed gaps' reasons, and
    the seconds from listing to arrival of the closed gaps a redelivery was asked for (S1c's measurement)."""
    row = connection.execute(
        CLOSE_STORED, {"after": after, "n": STORED_BATCH, "hook": hook, "settled": settled, "now": now}
    ).fetchone()
    return Stored(int(row[0]), row[1], [str(reason) for reason in row[2]], [max(float(s), 0.0) for s in row[3]])


def set_stored(connection: Any, hook: str, seq: int, now: datetime) -> None:
    """Move the hook's cursor of the stored deliveries to `seq`."""
    connection.execute(
        "UPDATE hub.gh_hook_health SET stored_seq = %s, updated_at = %s WHERE hook = %s", (seq, now, hook)
    )


CLOSE_EXPIRED = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'expired' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND reason = %(reason)s"
    " AND delivered_at < %(window)s ORDER BY delivered_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)


def close_expired(connection: Any, hook: str, reason: str, window: datetime, now: datetime) -> list[str]:
    """Close as `expired` at most `BATCH` open gaps of the hook and `reason` sent before `window` (GitHub keeps them no
    more; the index of the reason)."""
    rows = connection.execute(
        CLOSE_EXPIRED, {"hook": hook, "reason": reason, "window": window, "now": now, "n": BATCH}
    ).fetchall()
    return [str(row[0]) for row in rows]


CLOSE_FOR_IMPORT = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'import' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL"
    " AND reason IN ('failed', 'unstored')"
    " AND listed_at >= %(since)s AND listed_at <= %(until)s ORDER BY listed_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)


def close_for_import(connection: Any, hook: str, since: datetime, until: datetime, now: datetime) -> list[str]:
    """Close as `import` at most `BATCH` open gaps of the reasons of `MISSING` of the hook listed from `since` to
    `until` (the walk asking for the import, also when later passes finish it; the index `gh_delivery_gap_listed`)."""
    rows = connection.execute(
        CLOSE_FOR_IMPORT, {"hook": hook, "since": since, "until": until, "now": now, "n": BATCH}
    ).fetchall()
    return [str(row[0]) for row in rows]


CLOSE_SIGNATURE_FOR_IMPORT = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'import' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND reason = 'signature'"
    " AND delivered_at < %(before)s ORDER BY delivered_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)


def close_signature_for_import(connection: Any, hook: str, before: datetime, now: datetime) -> list[str]:
    """Close as `import` at most `BATCH` open `signature` gaps of the hook sent before `before` (the backlog of a wrong
    secret above `ledger.MAX_MISSING`; the index `gh_delivery_gap_signature`)."""
    rows = connection.execute(
        CLOSE_SIGNATURE_FOR_IMPORT, {"hook": hook, "before": before, "now": now, "n": BATCH}
    ).fetchall()
    return [str(row[0]) for row in rows]


COUNT_OPEN = (
    "UPDATE hub.gh_hook_health SET open_failed = open_failed + %s, open_signature = open_signature + %s,"
    " open_unstored = open_unstored + %s, updated_at = %s WHERE hook = %s"
)


def count_open(connection: Any, hook: str, opened: Iterable[str], closed: Iterable[str], now: datetime) -> None:
    """Move the hook's open counts by the gaps that opened and closed (their reasons)."""
    opened, closed = list(opened), list(closed)
    moved = [opened.count(reason) - closed.count(reason) for reason in OPEN_REASONS]
    if any(moved):
        connection.execute(COUNT_OPEN, (*moved, now, hook))


SAVE_WALK = (
    "UPDATE hub.gh_hook_health SET walk_cursor = %s, walk_top_at = %s, walk_started_at = %s, walk_missing = %s,"
    " walk_floor = %s, walk_sweep = %s, walk_accepted_at = %s, first_floor = COALESCE(first_floor, %s),"
    " listed_at = %s, error = NULL, error_at = NULL, budget_unknown = %s, updated_at = %s WHERE hook = %s"
)


def save_walk(
    connection: Any,
    hook: str,
    *,
    cursor: str,
    top_at: datetime | None,
    started_at: datetime,
    missing: int,
    floor: datetime | None,
    sweep: bool,
    accepted_at: datetime | None,
    first_floor: datetime | None,
    budget_unknown: bool,
    now: datetime,
) -> None:
    """Keep the walk in progress for the next pass (with the newest delivery it saw accepted, `accepted_at`), the floor
    of the hook's first walk once (`first_floor`), and the hook's answered list request."""
    connection.execute(
        SAVE_WALK,
        (cursor, top_at, started_at, missing, floor, sweep, accepted_at, first_floor, now, budget_unknown, now, hook),
    )


END_WALK = (
    "UPDATE hub.gh_hook_health SET compared_through = COALESCE(%(through)s, compared_through), compared_at = %(now)s,"
    " swept_through = CASE WHEN %(sweep)s THEN COALESCE(%(through)s, swept_through) ELSE swept_through END,"
    " walk_cursor = NULL, walk_top_at = NULL, walk_started_at = NULL, walk_missing = 0, walk_floor = NULL,"
    " walk_sweep = false, walk_accepted_at = NULL, first_floor = COALESCE(first_floor, %(first)s),"
    " listed_at = %(now)s, error = NULL, error_at = NULL, budget_unknown = %(unknown)s,"
    " import_reason = CASE WHEN %(reason)s::text IS NOT NULL THEN %(reason)s"
    " WHEN import_at <= %(consumed)s THEN NULL ELSE import_reason END,"
    " import_at = CASE WHEN %(reason)s::text IS NOT NULL THEN %(now)s"
    " WHEN import_at <= %(consumed)s THEN NULL ELSE import_at END,"
    " import_since = CASE WHEN %(since)s::timestamptz IS NOT NULL THEN %(since)s ELSE import_since END,"
    " import_until = CASE WHEN %(since)s::timestamptz IS NOT NULL THEN %(now)s ELSE import_until END,"
    " import_before = COALESCE(%(before)s, import_before),"
    " unlisted_until = CASE WHEN %(reason)s::text = 'window' THEN %(now)s ELSE unlisted_until END,"
    " accepted_at = GREATEST(accepted_at, %(accepted)s::timestamptz), updated_at = %(now)s"
    " WHERE hook = %(hook)s"
)


def end_walk(
    connection: Any,
    hook: str,
    *,
    through_at: datetime | None,
    sweep: bool,
    import_reason: str | None,
    import_since: datetime | None,
    import_before: datetime | None,
    first_floor: datetime | None,
    budget_unknown: bool,
    consumed: datetime,
    now: datetime,
    accepted_at: datetime | None = None,
) -> None:
    """End the walk: the list is compared through `through_at` at `now`, and swept through it when the walk was a sweep;
    an import it asks for is recorded with the gaps it closes (`import_since` to `now`: the `failed` and `unstored`
    gaps it listed; `import_before`: the `signature` gaps sent before its accepted delivery), which stay recorded until
    closed (`import_done`), and an import recorded before `consumed` is no longer shown (`ledger.IMPORT_SECONDS`); the
    floor of the hook's first walk is kept once (`first_floor`), the end of a walk after more than GitHub's three days
    without one stays recorded (`unlisted_until`, reason `window`: GitHub no longer lists what was lost before), and
    the newest delivery the hub stored and GitHub listed accepted (`accepted_at`, S1c) only ever moves forward."""
    connection.execute(
        END_WALK,
        {
            "accepted": accepted_at,
            "through": through_at,
            "sweep": sweep,
            "reason": import_reason,
            "since": import_since,
            "before": import_before,
            "first": first_floor,
            "unknown": budget_unknown,
            "consumed": consumed,
            "now": now,
            "hook": hook,
        },
    )


IMPORT_DONE = (
    "UPDATE hub.gh_hook_health SET import_since = CASE WHEN %(failed)s THEN NULL ELSE import_since END,"
    " import_until = CASE WHEN %(failed)s THEN NULL ELSE import_until END,"
    " import_before = CASE WHEN %(signature)s THEN NULL ELSE import_before END, updated_at = %(now)s"
    " WHERE hook = %(hook)s"
)


def import_done(connection: Any, hook: str, *, failed: bool, signature: bool, now: datetime) -> None:
    """Forget the gaps an import still had to close: the `failed` ones (`failed`) and the `signature` ones
    (`signature`)."""
    connection.execute(IMPORT_DONE, {"failed": failed, "signature": signature, "now": now, "hook": hook})


def failed(connection: Any, hook: str, code: str, budget_unknown: bool, now: datetime) -> None:
    """Record that the hook's list request failed with `code`; the walk stays where it was."""
    connection.execute(
        "UPDATE hub.gh_hook_health SET error = %s, error_at = %s, budget_unknown = %s, updated_at = %s WHERE hook = %s",
        (code, now, budget_unknown, now, hook),
    )


MAX_HOOKS = 50
"""Hooks the operator's route and the textfile read at most: one per App and, with O-3, per owner's webhook."""
MAX_GAPS = 50
"""Open gaps the operator's route lists, newest first."""


@dataclass(frozen=True)
class Health:
    """One hook's row as the operator's route and the textfile read it."""

    hook: str
    kind: str
    compared_through: datetime | None
    compared_at: datetime | None
    walking: bool
    listed_at: datetime | None
    error: str | None
    error_at: datetime | None
    import_reason: str | None
    import_at: datetime | None
    open_failed: int
    open_signature: int
    open_unstored: int
    ask_hold_until: datetime | None = None
    address_state: str | None = None
    first_floor: datetime | None = None
    """Nothing GitHub lists below it was ever compared (`ledger`, step 1)."""
    unlisted_until: datetime | None = None
    """A delivery sent before it can be missing without a gap: the list was not compared for more than GitHub's three
    days (`end_walk`)."""


HEALTH = (
    "SELECT hook, kind, compared_through, compared_at, walk_started_at IS NOT NULL, listed_at, error, error_at,"
    " import_reason, import_at, open_failed, open_signature, open_unstored, ask_hold_until,"
    " address_state, first_floor, unlisted_until FROM hub.gh_hook_health ORDER BY hook LIMIT %s"
)


def health(connection: Any) -> list[Health]:
    """Every hook's row, by key, at most `MAX_HOOKS`."""
    rows = connection.execute(HEALTH, (MAX_HOOKS,)).fetchall()
    return [
        Health(
            str(r[0]),
            str(r[1]),
            r[2],
            r[3],
            bool(r[4]),
            r[5],
            r[6],
            r[7],
            r[8],
            r[9],
            int(r[10]),
            int(r[11]),
            int(r[12]),
            r[13],
            r[14],
            r[15],
            r[16],
        )
        for r in rows
    ]


_NEWEST_OF = (
    "(SELECT hook, delivery_id, event, action, reason, http_status, delivered_at, listed_at, asks, ask_at"
    " FROM hub.gh_delivery_gap WHERE hook = h.hook AND closed_at IS NULL AND reason = '{reason}'"
    " ORDER BY delivered_at DESC LIMIT %(n)s)"
)
NEWEST_GAPS = (
    "SELECT g.hook, g.delivery_id, g.event, g.action, g.reason, g.http_status, g.delivered_at, g.listed_at, g.asks,"
    " g.ask_at"
    " FROM (SELECT hook FROM hub.gh_hook_health ORDER BY hook LIMIT %(hooks)s) h CROSS JOIN LATERAL ("
    + " UNION ALL ".join(_NEWEST_OF.format(reason=reason) for reason in OPEN_REASONS)
    + ") g ORDER BY g.delivered_at DESC LIMIT %(n)s"
)


def newest_gaps(connection: Any) -> tuple[list[dict[str, Any]], bool]:
    """The newest open gaps of the hooks `health` reads, at most `MAX_GAPS`, and whether older ones were left out: per
    hook and open reason the newest `MAX_GAPS + 1` through the index of the reason, so the statement reads at most
    `MAX_HOOKS * len(OPEN_REASONS) * (MAX_GAPS + 1)` rows whatever the table holds."""
    rows = connection.execute(NEWEST_GAPS, {"hooks": MAX_HOOKS, "n": MAX_GAPS + 1}).fetchall()
    return [
        {
            "hook": str(r[0]),
            "delivery_id": str(r[1]),
            "event": r[2],
            "action": r[3],
            "reason": str(r[4]),
            "http_status": int(r[5]),
            "delivered_at": r[6],
            "listed_at": r[7],
            "asks": int(r[8]),
            "ask_at": r[9],
        }
        for r in rows[:MAX_GAPS]
    ], len(rows) > MAX_GAPS


NEWEST_DELIVERY = "SELECT seq, received_at FROM hub.github_delivery_raw ORDER BY seq DESC LIMIT 1"


def newest_delivery(connection: Any) -> tuple[int, datetime] | None:
    """The `seq` and arrival of the newest stored delivery (the primary key's last row)."""
    row = connection.execute(NEWEST_DELIVERY).fetchone()
    return None if row is None else (int(row[0]), row[1])
