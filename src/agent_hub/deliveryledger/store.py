"""The statements of the ledger (ADR-2032 S1, migration `20261222182000_github_delivery_ledger`).

Every statement reads or writes by key, by the unique `(hook, delivery_id)` or through a partial index of the open
gaps that starts with `hook`, so it reads only the hook's own open gaps; every one that changes gaps changes at most
`BATCH` of them, so each stays within 100 ms whatever the table holds (ADR-1191; the job's statements are timed as the
job's, `agent_hub.http.timing`; `tests/platform/hub/monitoring/test_delivery_ledger_timing.py` asserts each plan). The
open gaps per hook and reason are counted on the hook's row as they open and close (`open_failed`, `open_signature`), so
no reader counts them.

- `claim`: the lease of one hook until `until` for the pass `holder`, its row made on first use; None while another
  pass holds it. `hold`, at the start of every later transaction of the pass, locks the row and answers whether the pass
  still holds it, so no write of a pass whose lease ran out lands (`ledger.LeaseLost`). `release` ends it.
- `stored_of`: which of the listed delivery IDs `hub.github_delivery_raw` holds (its unique index).
- `open_gaps`: append the listed deliveries the hub does not hold, a settled refusal closed at once; the reasons of the
  rows that were new.
- `close_stored`: close as `stored` the asked gaps whose delivery is stored now; their listing and arrival times.
- `due`: the open gaps a redelivery is asked for now, newest first; `asked_one` counts an ask GitHub accepted,
  `close_gone` closes a gap GitHub can no longer send.
- `close_expired`, `close_exhausted`, `close_for_import`, `close_signature_for_import`: close what cannot be had again,
  or what an import replaces.
- `save_walk`, `end_walk`, `failed`, `count_open`: the hook's row.
- `health`, `newest_gaps`, `newest_delivery`: what the operator's route, the textfile and a first walk read.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.deliveryledger.listing import Attempt

BATCH = 50
"""Gaps one closing statement changes at most; the job repeats it while it changed `BATCH`. On one core 500 took 102 ms
in the test of 2 001 missing deliveries, and 100 took up to 124 ms beside three more test workers under coverage."""
SETTLED = {400: "request", 403: "owner", 413: "size"}
"""The answers of the route that a redelivery would get again, by the reason a gap keeps (plan section 5.1)."""
HELD = (409,)
"""Answers besides `2XX` that mean the hub holds the delivery: `409` is the route's replay guard."""
OPEN_REASONS = ("failed", "signature")


@dataclass(frozen=True)
class Claimed:
    """The state of a hook a pass starts from (migration header)."""

    compared_through: datetime | None
    compared_at: datetime | None
    walk_cursor: str | None
    walk_top_at: datetime | None
    walk_started_at: datetime | None
    walk_missing: int
    walk_floor: datetime | None
    accepted_at: datetime | None
    open_signature: int


@dataclass(frozen=True)
class Due:
    """An open gap to ask a redelivery for."""

    delivery_id: str
    attempt_id: int
    asks: int


def reason_of(http_status: int) -> str | None:
    """The reason a listed attempt keeps as a gap: None when the hub holds it (`2XX`, `HELD`), a settled reason for a
    refusal the route keeps (`SETTLED`), `signature` for `401` and `failed` for every other answer or none."""
    if 200 <= http_status <= 299 or http_status in HELD:
        return None
    if http_status in SETTLED:
        return SETTLED[http_status]
    return "signature" if http_status == 401 else "failed"


CLAIM = (
    "INSERT INTO hub.gh_hook_health AS h (hook, kind, created_at, updated_at, lease_until, lease_holder)"
    " VALUES (%(hook)s, %(kind)s, %(now)s, %(now)s, %(until)s, %(holder)s)"
    " ON CONFLICT (hook) DO UPDATE SET lease_until = EXCLUDED.lease_until, lease_holder = EXCLUDED.lease_holder,"
    " updated_at = EXCLUDED.updated_at WHERE h.lease_until IS NULL OR h.lease_until <= %(now)s"
    " RETURNING compared_through, compared_at, walk_cursor, walk_top_at, walk_started_at, walk_missing, walk_floor,"
    " accepted_at, open_signature"
)


def claim(connection: Any, hook: str, kind: str, *, holder: UUID, until: datetime, now: datetime) -> Claimed | None:
    """Take the hook's lease for the pass `holder` until `until` (module docstring)."""
    row = connection.execute(
        CLAIM, {"hook": hook, "kind": kind, "now": now, "until": until, "holder": holder}
    ).fetchone()
    if row is None:
        return None
    return Claimed(row[0], row[1], row[2], row[3], row[4], int(row[5]), row[6], row[7], int(row[8]))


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


def stored_of(connection: Any, delivery_ids: Sequence[str]) -> frozenset[str]:
    """The listed delivery IDs that `hub.github_delivery_raw` holds."""
    if not delivery_ids:
        return frozenset()
    rows = connection.execute(
        "SELECT delivery_id FROM hub.github_delivery_raw WHERE delivery_id = ANY(%s)", (list(delivery_ids),)
    ).fetchall()
    return frozenset(str(row[0]) for row in rows)


OPEN_GAPS = (
    "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, attempt_id, event, action, repository_id, installation_id,"
    " http_status, reason, delivered_at, listed_at, closed_at, closed_by)"
    " SELECT %(hook)s, d, a, e, ac, NULLIF(r, 0), NULLIF(i, 0), s, re, da, %(now)s,"
    " CASE WHEN re IN ('request', 'owner', 'size') THEN %(now)s::timestamptz END,"
    " CASE WHEN re IN ('request', 'owner', 'size') THEN 'settled' END"
    " FROM unnest(%(ids)s::text[], %(attempts)s::bigint[], %(events)s::text[], %(actions)s::text[],"
    " %(repos)s::bigint[], %(insts)s::bigint[], %(codes)s::integer[], %(reasons)s::text[], %(ats)s::timestamptz[])"
    " AS t(d, a, e, ac, r, i, s, re, da)"
    " ON CONFLICT (hook, delivery_id) DO NOTHING RETURNING reason"
)


def open_gaps(connection: Any, hook: str, gaps: Iterable[tuple[Attempt, str]], now: datetime) -> list[str]:
    """Append `(attempt, reason)` for each listed delivery the hub does not hold (module docstring)."""
    found = list(gaps)
    if not found:
        return []
    rows = connection.execute(
        OPEN_GAPS,
        {
            "hook": hook,
            "now": now,
            "ids": [a.delivery_id for a, _ in found],
            "attempts": [a.id for a, _ in found],
            "events": [a.event for a, _ in found],
            "actions": [a.action for a, _ in found],
            "repos": [a.repository_id or 0 for a, _ in found],
            "insts": [a.installation_id or 0 for a, _ in found],
            "codes": [a.status_code for a, _ in found],
            "reasons": [reason for _, reason in found],
            "ats": [a.delivered_at for a, _ in found],
        },
    ).fetchall()
    return [str(row[0]) for row in rows]


CLOSE_STORED = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'stored' FROM ("
    "SELECT o.id, r.received_at FROM hub.gh_delivery_gap o"
    " JOIN hub.github_delivery_raw r ON r.delivery_id = o.delivery_id"
    " WHERE o.hook = %(hook)s AND o.closed_at IS NULL AND o.asked_at IS NOT NULL ORDER BY o.asked_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL"
    " RETURNING g.reason, g.listed_at, s.received_at"
)


def close_stored(connection: Any, hook: str, now: datetime) -> list[tuple[str, datetime, datetime]]:
    """Close at most `BATCH` asked gaps of the hook whose delivery is stored now (the index `gh_delivery_gap_asked`):
    `(reason, listed_at, received_at)` of each."""
    rows = connection.execute(CLOSE_STORED, {"hook": hook, "now": now, "n": BATCH}).fetchall()
    return [(str(row[0]), row[1], row[2]) for row in rows]


DUE = (
    "SELECT delivery_id, attempt_id, asks FROM hub.gh_delivery_gap"
    " WHERE hook = %(hook)s AND closed_at IS NULL AND reason = %(reason)s AND delivered_at < %(before)s"
    " AND delivered_at >= %(window)s AND asks < %(max)s AND (asked_at IS NULL OR asked_at < %(reask)s)"
    " ORDER BY delivered_at DESC LIMIT %(n)s"
)


def due(
    connection: Any,
    hook: str,
    reason: str,
    *,
    before: datetime,
    window: datetime,
    max_asks: int,
    reask: datetime,
    limit: int,
) -> list[Due]:
    """The open gaps of `reason` sent before `before` and inside GitHub's `window`, asked fewer than `max_asks` times
    and not since `reask`, newest first, at most `limit` (the partial index of the reason)."""
    rows = connection.execute(
        DUE,
        {
            "hook": hook,
            "reason": reason,
            "before": before,
            "window": window,
            "max": max_asks,
            "reask": reask,
            "n": limit,
        },
    ).fetchall()
    return [Due(str(row[0]), int(row[1]), int(row[2])) for row in rows]


ASKED_ONE = (
    "UPDATE hub.gh_delivery_gap SET asks = asks + 1, asked_at = %s WHERE hook = %s AND delivery_id = %s"
    " AND closed_at IS NULL"
)


def asked_one(connection: Any, hook: str, delivery_id: str, now: datetime) -> None:
    """Count an ask GitHub accepted (`202`)."""
    connection.execute(ASKED_ONE, (now, hook, delivery_id))


CLOSE_GONE = (
    "UPDATE hub.gh_delivery_gap SET closed_at = %s, closed_by = 'expired' WHERE hook = %s AND delivery_id = %s"
    " AND closed_at IS NULL RETURNING reason"
)


def close_gone(connection: Any, hook: str, delivery_id: str, now: datetime) -> list[str]:
    """Close as `expired` the gap GitHub answered `404` or `422` to (it cannot send it again)."""
    return [str(row[0]) for row in connection.execute(CLOSE_GONE, (now, hook, delivery_id)).fetchall()]


CLOSE_EXPIRED = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'expired' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND reason = %(reason)s"
    " AND delivered_at < %(window)s ORDER BY delivered_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)
CLOSE_EXHAUSTED = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'expired' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND asked_at IS NOT NULL"
    " AND asked_at < %(reask)s AND asks >= %(max)s ORDER BY asked_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)


def close_expired(connection: Any, hook: str, reason: str, window: datetime, now: datetime) -> list[str]:
    """Close as `expired` at most `BATCH` open gaps of the hook and `reason` sent before `window` (GitHub sends them no
    more; the index of the reason)."""
    rows = connection.execute(
        CLOSE_EXPIRED, {"hook": hook, "reason": reason, "window": window, "now": now, "n": BATCH}
    ).fetchall()
    return [str(row[0]) for row in rows]


def close_exhausted(connection: Any, hook: str, max_asks: int, reask: datetime, now: datetime) -> list[str]:
    """Close as `expired` at most `BATCH` open gaps of the hook asked `max_asks` times, the last before `reask`, and not
    stored (the index `gh_delivery_gap_asked`)."""
    rows = connection.execute(
        CLOSE_EXHAUSTED, {"hook": hook, "max": max_asks, "reask": reask, "now": now, "n": BATCH}
    ).fetchall()
    return [str(row[0]) for row in rows]


CLOSE_FOR_IMPORT = (
    "UPDATE hub.gh_delivery_gap g SET closed_at = %(now)s, closed_by = 'import' FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND reason = 'failed'"
    " AND listed_at >= %(since)s ORDER BY listed_at LIMIT %(n)s) s"
    " WHERE g.id = s.id AND g.closed_at IS NULL RETURNING g.reason"
)


def close_for_import(connection: Any, hook: str, since: datetime, now: datetime) -> list[str]:
    """Close as `import` at most `BATCH` open `failed` gaps of the hook listed since `since` (the walk asking for the
    import; the index `gh_delivery_gap_listed`)."""
    rows = connection.execute(CLOSE_FOR_IMPORT, {"hook": hook, "since": since, "now": now, "n": BATCH}).fetchall()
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
    " updated_at = %s WHERE hook = %s"
)


def count_open(connection: Any, hook: str, opened: Iterable[str], closed: Iterable[str], now: datetime) -> None:
    """Move the hook's open counts by the gaps that opened and closed (their reasons)."""
    opened, closed = list(opened), list(closed)
    failed = opened.count("failed") - closed.count("failed")
    signature = opened.count("signature") - closed.count("signature")
    if failed or signature:
        connection.execute(COUNT_OPEN, (failed, signature, now, hook))


SAVE_WALK = (
    "UPDATE hub.gh_hook_health SET walk_cursor = %s, walk_top_at = %s, walk_started_at = %s, walk_missing = %s,"
    " walk_floor = %s, accepted_at = GREATEST(accepted_at, %s), listed_at = %s, error = NULL, error_at = NULL,"
    " updated_at = %s WHERE hook = %s"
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
    accepted_at: datetime | None,
    now: datetime,
) -> None:
    """Keep the walk in progress for the next pass, and the hook's answered list request."""
    connection.execute(SAVE_WALK, (cursor, top_at, started_at, missing, floor, accepted_at, now, now, hook))


END_WALK = (
    "UPDATE hub.gh_hook_health SET compared_through = COALESCE(%(through)s, compared_through), compared_at = %(now)s,"
    " walk_cursor = NULL, walk_top_at = NULL, walk_started_at = NULL, walk_missing = 0, walk_floor = NULL,"
    " accepted_at = GREATEST(accepted_at, %(accepted)s), listed_at = %(now)s, error = NULL, error_at = NULL,"
    " import_reason = CASE WHEN %(reason)s::text IS NOT NULL THEN %(reason)s"
    " WHEN import_at <= %(consumed)s THEN NULL ELSE import_reason END,"
    " import_at = CASE WHEN %(reason)s::text IS NOT NULL THEN %(now)s"
    " WHEN import_at <= %(consumed)s THEN NULL ELSE import_at END, updated_at = %(now)s"
    " WHERE hook = %(hook)s"
)


def end_walk(
    connection: Any,
    hook: str,
    *,
    through_at: datetime | None,
    accepted_at: datetime | None,
    import_reason: str | None,
    consumed: datetime,
    now: datetime,
) -> None:
    """End the walk: the list is compared through `through_at` at `now`; an import it asks for is recorded, and an
    import recorded before `consumed` is cleared (`ledger.IMPORT_SECONDS`)."""
    connection.execute(
        END_WALK,
        {
            "through": through_at,
            "accepted": accepted_at,
            "reason": import_reason,
            "consumed": consumed,
            "now": now,
            "hook": hook,
        },
    )


def failed(connection: Any, hook: str, code: str, now: datetime) -> None:
    """Record that the hook's list request failed with `code`; the walk stays where it was."""
    connection.execute(
        "UPDATE hub.gh_hook_health SET error = %s, error_at = %s, updated_at = %s WHERE hook = %s",
        (code, now, now, hook),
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


HEALTH = (
    "SELECT hook, kind, compared_through, compared_at, walk_started_at IS NOT NULL, listed_at, error, error_at,"
    " import_reason, import_at, open_failed, open_signature FROM hub.gh_hook_health ORDER BY hook LIMIT %s"
)


def health(connection: Any) -> list[Health]:
    """Every hook's row, by key, at most `MAX_HOOKS`."""
    rows = connection.execute(HEALTH, (MAX_HOOKS,)).fetchall()
    return [
        Health(str(r[0]), str(r[1]), r[2], r[3], bool(r[4]), r[5], r[6], r[7], r[8], r[9], int(r[10]), int(r[11]))
        for r in rows
    ]


_NEWEST_OF = (
    "(SELECT hook, delivery_id, event, action, reason, http_status, delivered_at, listed_at, asks"
    " FROM hub.gh_delivery_gap WHERE hook = h.hook AND closed_at IS NULL AND reason = '{reason}'"
    " ORDER BY delivered_at DESC LIMIT %(n)s)"
)
NEWEST_GAPS = (
    "SELECT g.hook, g.delivery_id, g.event, g.action, g.reason, g.http_status, g.delivered_at, g.listed_at, g.asks"
    " FROM (SELECT hook FROM hub.gh_hook_health ORDER BY hook LIMIT %(hooks)s) h CROSS JOIN LATERAL ("
    + _NEWEST_OF.format(reason="failed")
    + " UNION ALL "
    + _NEWEST_OF.format(reason="signature")
    + ") g ORDER BY g.delivered_at DESC LIMIT %(n)s"
)


def newest_gaps(connection: Any) -> tuple[list[dict[str, Any]], bool]:
    """The newest open gaps of the hooks `health` reads, at most `MAX_GAPS`, and whether older ones were left out: per
    hook and open reason the newest `MAX_GAPS + 1` through the index of the reason, so the statement reads at most
    `MAX_HOOKS * 2 * (MAX_GAPS + 1)` rows whatever the table holds."""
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
        }
        for r in rows[:MAX_GAPS]
    ], len(rows) > MAX_GAPS


NEWEST_DELIVERY = "SELECT received_at FROM hub.github_delivery_raw ORDER BY seq DESC LIMIT 1"


def newest_delivery(connection: Any) -> datetime | None:
    """When the newest stored delivery arrived (the primary key's last row)."""
    row = connection.execute(NEWEST_DELIVERY).fetchone()
    return None if row is None else row[0]
