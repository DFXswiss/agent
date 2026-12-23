"""The statements of the redelivery (ADR-2032 S1c, migration `20261223075903_github_delivery_redelivery`).

Every statement reads or writes one hook's gaps by key, by the unique `(hook, delivery_id)` or through a partial index
that starts with `hook`, one row of `gh_redelivery_budget` by its identity, or a bounded list of small rows (at most
`store.MAX_HOOKS`), so each stays within 100 ms whatever the tables hold (ADR-1191;
`tests/platform/hub/monitoring/test_delivery_ledger_timing.py` asserts each plan and measures each at volume).

- `recover_pending`: an ask counted before its request whose answer was never recorded (`ask_pending`, a pass that
  ended between the two) gets its row in `gh_redelivery` with the outcome `unrecorded` (index
  `gh_delivery_gap_pending`), at most `store.BATCH` a statement.
- `arm_signature`, `note_armed`: make the `signature` gaps sent before a delivery the hook accepted, and asked last
  before it, due - now, or after the wait of their last ask -, newest first, at most `store.BATCH` (index
  `gh_delivery_gap_to_arm`, which holds only the gaps still to be made due: an armed gap leaves it, a gap whose
  `MAX_ASKS` asks are spent never enters it again; an asked `signature` gap is due again only through this, `take`
  leaves it waiting). Once a statement armed fewer than `store.BATCH`, the hook's `armed_through` records that accepted
  delivery and the arm runs again only after a newer one, so the gaps it leaves in the index (asked after that
  delivery) are not read again each pass.
- `due`: the due gaps of a hook in the order they became due (index `gh_delivery_gap_due`).
- `take`, before the request leaves, in the pass's lease-checked transaction: the gap's ask (`asks`, `asked_at`, the
  next `ask_at`, `ask_pending`) and the ask of its identity in the rolling hour (`gh_redelivery_budget`); `NoRoom`,
  which rolls the transaction back, when the identity's bound is reached.
- `answered`, after GitHub's answer: its row in `gh_redelivery`, the pending mark cleared, a gap GitHub cannot send
  again (`gone`) closed `expired`, an answer that is the hook's (or a request never sent) taking the gap's ask back,
  and the hook's hold set or cleared.
- `note_address`, `note_owner_hooks`: where the App's webhook posts, and what the ledger read of an organization's
  webhooks.
- `budgets`, `owner_hook_reads`: what the operator's route shows of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.deliveryledger import store

MAX_ASKS = 5
"""Asks of one gap at most (`redelivery.WAITS`); the partial index `gh_delivery_gap_to_arm` holds this number."""


class NoRoom(Exception):
    """The identity's bound of the rolling hour is reached: the transaction of `take` is rolled back."""


RECOVER_PENDING = (
    "WITH p AS (UPDATE hub.gh_delivery_gap g SET ask_pending = false FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND ask_pending LIMIT %(n)s) s"
    " WHERE g.id = s.id RETURNING g.hook, g.delivery_id, g.attempt_id, g.asked_at)"
    " INSERT INTO hub.gh_redelivery (hook, delivery_id, attempt_id, asked_at, http_status, outcome)"
    " SELECT hook, delivery_id, attempt_id, asked_at, 0, 'unrecorded' FROM p RETURNING 1"
)


def recover_pending(connection: Any, hook: str) -> int:
    """Record at most `BATCH` asks of the hook whose answer was never recorded as `unrecorded`; how many."""
    return len(connection.execute(RECOVER_PENDING, {"hook": hook, "n": store.BATCH}).fetchall())


ARM_SIGNATURE = (
    "UPDATE hub.gh_delivery_gap g"
    " SET ask_at = GREATEST(%(now)s, g.asked_at + make_interval(secs => (%(waits)s::int[])[g.asks])) FROM ("
    "SELECT id FROM hub.gh_delivery_gap WHERE hook = %(hook)s AND closed_at IS NULL AND reason = 'signature'"
    f" AND ask_at IS NULL AND attempt_id IS NOT NULL AND asks < {MAX_ASKS} AND delivered_at < %(accepted)s"
    " AND (asked_at IS NULL OR asked_at < %(accepted)s) ORDER BY delivered_at DESC LIMIT %(n)s) s"
    " WHERE g.id = s.id RETURNING g.id"
)


def arm_signature(connection: Any, hook: str, accepted: datetime, now: datetime, waits: tuple[int, ...]) -> int:
    """Make at most `BATCH` `signature` gaps of the hook due (module docstring): now, or a gap asked before when its
    wait after its last ask (`waits[asks - 1]`) has passed; how many."""
    params = {"hook": hook, "accepted": accepted, "now": now, "n": store.BATCH, "waits": list(waits)}
    return len(connection.execute(ARM_SIGNATURE, params).fetchall())


NOTE_ARMED = (
    "UPDATE hub.gh_hook_health SET armed_through = GREATEST(armed_through, %(accepted)s::timestamptz),"
    " updated_at = %(now)s WHERE hook = %(hook)s"
)


def note_armed(connection: Any, hook: str, accepted: datetime, now: datetime) -> None:
    """Record that every `signature` gap the accepted delivery `accepted` makes due was made due (`armed_through`)."""
    connection.execute(NOTE_ARMED, {"hook": hook, "accepted": accepted, "now": now})


@dataclass(frozen=True)
class Due:
    """An open gap whose redelivery is due: its delivery, the attempt a redelivery names, its asks so far, the last
    of them and its reason."""

    delivery_id: str
    attempt_id: int
    asks: int
    asked_at: datetime | None
    reason: str


DUE = (
    "SELECT delivery_id, attempt_id, asks, asked_at, reason FROM hub.gh_delivery_gap"
    " WHERE hook = %(hook)s AND closed_at IS NULL AND ask_at IS NOT NULL AND ask_at <= %(now)s"
    " ORDER BY ask_at, id LIMIT %(n)s"
)


def due(connection: Any, hook: str, now: datetime, limit: int) -> list[Due]:
    """The open gaps of the hook due at `now`, in the order they became due, at most `limit`."""
    rows = connection.execute(DUE, {"hook": hook, "now": now, "n": limit}).fetchall()
    return [Due(str(r[0]), int(r[1]), int(r[2]), r[3], str(r[4])) for r in rows]


TAKE_GAP = (
    "UPDATE hub.gh_delivery_gap SET asks = asks + 1, asked_at = %(now)s, ask_at = %(next)s, ask_pending = true"
    " WHERE hook = %(hook)s AND delivery_id = %(delivery)s AND closed_at IS NULL AND NOT ask_pending RETURNING id"
)
BUDGET_ROW = (
    "INSERT INTO hub.gh_redelivery_budget (identity, hour_start, this_hour, last_hour, updated_at)"
    " VALUES (%(identity)s, %(hour)s, 0, 0, %(now)s) ON CONFLICT (identity) DO NOTHING"
)
_THIS = "CASE WHEN b.hour_start = %(hour)s THEN b.this_hour ELSE 0 END"
_LAST = (
    "CASE WHEN b.hour_start = %(hour)s THEN b.last_hour"
    " WHEN b.hour_start = %(hour)s - interval '1 hour' THEN b.this_hour ELSE 0 END"
)
TAKE_BUDGET = (
    f"UPDATE hub.gh_redelivery_budget b SET last_hour = {_LAST}, this_hour = {_THIS} + 1, hour_start = %(hour)s,"
    " updated_at = %(now)s"
    f" WHERE b.identity = %(identity)s AND {_THIS} + ceil({_LAST} * %(rest)s::float8) < %(bound)s"
    " RETURNING b.this_hour"
)


def take(
    connection: Any,
    hook: str,
    gap: Due,
    *,
    identity: str,
    bound: int,
    next_at: datetime | None,
    hour: datetime,
    rest: float,
    now: datetime,
) -> bool:
    """Count the ask of `gap` before its request (module docstring): the gap's ask due again at `next_at` (None: not
    again) and pending, and one ask of `identity` in the hour `hour`; the rolling hour is this hour's asks and the share
    `rest` of the hour before's, rounded up (so the first minutes of a clock hour still count nearly all of the hour
    before, and the boundary never doubles the bound). False when the gap is no longer open or already pending (nothing
    changed); `NoRoom` when the rolling hour holds `bound` asks of the identity already."""
    params = {
        "hook": hook,
        "delivery": gap.delivery_id,
        "now": now,
        "next": next_at,
        "identity": identity,
        "hour": hour,
        "rest": rest,
        "bound": bound,
    }
    if connection.execute(TAKE_GAP, params).fetchone() is None:
        return False
    connection.execute(BUDGET_ROW, params)
    if connection.execute(TAKE_BUDGET, params).fetchone() is None:
        raise NoRoom(identity)
    return True


ANSWER_LOG = (
    "INSERT INTO hub.gh_redelivery (hook, delivery_id, attempt_id, asked_at, http_status, outcome)"
    " VALUES (%(hook)s, %(delivery)s, %(attempt)s, %(sent)s, %(status)s, %(outcome)s)"
)
ANSWER_GAP = (
    "UPDATE hub.gh_delivery_gap SET ask_pending = false,"
    " asks = CASE WHEN %(back)s THEN asks - 1 ELSE asks END,"
    " asked_at = CASE WHEN %(back)s THEN %(prev)s::timestamptz ELSE asked_at END,"
    " ask_at = CASE WHEN %(back)s THEN %(resume)s::timestamptz WHEN %(gone)s THEN NULL ELSE ask_at END,"
    " closed_at = CASE WHEN %(gone)s THEN %(now)s::timestamptz ELSE closed_at END,"
    " closed_by = CASE WHEN %(gone)s THEN 'expired' ELSE closed_by END"
    " WHERE hook = %(hook)s AND delivery_id = %(delivery)s AND ask_pending AND closed_at IS NULL RETURNING reason"
)
ANSWER_HOOK = (
    "UPDATE hub.gh_hook_health SET ask_hold_until = %(hold)s,"
    " ask_holds = CASE WHEN %(hold)s::timestamptz IS NULL THEN 0 ELSE ask_holds + 1 END, updated_at = %(now)s"
    " WHERE hook = %(hook)s"
)


def answered(
    connection: Any,
    hook: str,
    gap: Due,
    *,
    outcome: str,
    status: int,
    sent_at: datetime,
    back: bool,
    resume: datetime,
    hold: datetime | None,
    note_hook: bool,
    log: bool,
    now: datetime,
) -> list[str]:
    """Record GitHub's answer to the ask of `gap` (module docstring): its row in `gh_redelivery` (`log`: not for a
    request never sent), the pending mark cleared, the gap closed `expired` for `gone`, its ask taken back for `back`
    (due again at `resume`), and with `note_hook` the hook's hold set to `hold` (None: cleared). The reasons of the
    gaps it closed (none or one)."""
    params = {
        "hook": hook,
        "delivery": gap.delivery_id,
        "attempt": gap.attempt_id,
        "sent": sent_at,
        "status": status,
        "outcome": outcome,
        "back": back,
        "prev": gap.asked_at,
        "resume": resume,
        "gone": outcome == "gone",
        "hold": hold,
        "now": now,
    }
    if log:
        connection.execute(ANSWER_LOG, params)
    rows = connection.execute(ANSWER_GAP, params).fetchall()
    if note_hook:
        connection.execute(ANSWER_HOOK, params)
    return [str(row[0]) for row in rows] if outcome == "gone" else []


def note_address(connection: Any, hook: str, state: str, now: datetime) -> None:
    """Record where the hook's webhook posts (`ours` or `foreign_address`), read at `now`."""
    connection.execute(
        "UPDATE hub.gh_hook_health SET address_state = %s, address_at = %s, updated_at = %s WHERE hook = %s",
        (state, now, now, hook),
    )


@dataclass(frozen=True)
class OwnerHooks:
    """What one read of an organization's webhooks found (`sources.refresh`): how many GitHub listed, how many post to
    this hub, how many the ledger follows, whether the list was cut at its pages' cap, and the read's error."""

    org: str
    listed: int
    posting_here: int
    followed: int
    cut: bool
    error: str | None = None


NOTE_OWNER_HOOKS = (
    "INSERT INTO hub.gh_owner_hooks AS o (org, read_at, listed, posting_here, followed, cut, error, updated_at)"
    " VALUES (%(org)s, %(now)s, %(listed)s, %(posting)s, %(followed)s, %(cut)s, %(error)s, %(now)s)"
    " ON CONFLICT (org) DO UPDATE SET read_at = EXCLUDED.read_at, listed = EXCLUDED.listed,"
    " posting_here = EXCLUDED.posting_here, followed = EXCLUDED.followed, cut = EXCLUDED.cut, error = EXCLUDED.error,"
    " updated_at = EXCLUDED.updated_at"
)


def note_owner_hooks(connection: Any, found: OwnerHooks, now: datetime) -> None:
    """Record a read of an organization's webhooks (one row per organization, replaced by each read)."""
    connection.execute(
        NOTE_OWNER_HOOKS,
        {
            "org": found.org,
            "now": now,
            "listed": found.listed,
            "posting": found.posting_here,
            "followed": found.followed,
            "cut": found.cut,
            "error": found.error,
        },
    )


BUDGETS = "SELECT identity, hour_start, this_hour, last_hour FROM hub.gh_redelivery_budget ORDER BY identity LIMIT %s"
OWNER_HOOK_READS = (
    "SELECT org, read_at, listed, posting_here, followed, cut, error FROM hub.gh_owner_hooks ORDER BY org LIMIT %s"
)


def budgets(connection: Any) -> list[dict[str, Any]]:
    """The asks per identity (`gh_redelivery_budget`), at most `MAX_HOOKS` rows, by key."""
    rows = connection.execute(BUDGETS, (store.MAX_HOOKS,)).fetchall()
    return [{"identity": str(r[0]), "hour": r[1], "this_hour": int(r[2]), "last_hour": int(r[3])} for r in rows]


def owner_hook_reads(connection: Any) -> list[dict[str, Any]]:
    """The reads of the organizations' webhooks (`gh_owner_hooks`), at most `MAX_HOOKS` rows, by key."""
    rows = connection.execute(
        OWNER_HOOK_READS,
        (store.MAX_HOOKS,),
    ).fetchall()
    return [
        {
            "org": str(r[0]),
            "read_at": r[1],
            "listed": int(r[2]),
            "posting_here": int(r[3]),
            "followed": int(r[4]),
            "cut": bool(r[5]),
            "error": r[6],
        }
        for r in rows
    ]
