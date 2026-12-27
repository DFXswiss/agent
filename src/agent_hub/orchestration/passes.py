"""The passes of a user's hosted orchestrator, which the platform starts without a prompt of the user.

A pass is one platform prompt to the orchestrator's session (`delivery`). It is ordered

- by schedule: `BUSY` after the last one while a watched task works, else `QUIET`, from start to start;
- by an event: at once when a watched task goes idle, asks, fails or stops (`events`). A task another orchestrator leads
  wakes nobody; the next pass names it as one to report only.

Both only for a user who watches at least one task: an orchestrator that was only created costs nothing.

The schedule is the row `hub.orchestrator_passes` and no session keeps any of it, so a pause, a move, a release or a
replaced session changes nothing. `jobs` looks every few seconds at the users whose pass may be due (`candidates`) and
decides each in a transaction of its own (`step`).

`standing` is the one decision, for the sweep and for what the user sees (`view`): the first line that applies.

| State | When | Reason | Until |
|---|---|---|---|
| `none` | no hosted orchestrator | | |
| `paused` | the user paused the passes | | |
| `stopped` | the user watches no task | `no_watched_task` | |
| `held` | another orchestrator holds the claim | `claim_held` | its end |
| `stopped` | the task is closed, or a person stopped the session | `task_closed`, `stopped_by_person` | |
| `stopped` | credit or the cost bound is used up | `credit_exhausted`, `budget_exceeded` | |
| `stopped` | the model quota is used up, or the urgency rule holds | `model_quota_exhausted`, `urgency_hold` | known |
| `waiting` | the session starts, stops, moves or connects, or a prompt waits | the step | |
| `running` | the session works | | |
| `ordered` | a pass waits for the session | `session_ended` while one is placed | |
| `scheduled` | otherwise | | |

Only the holder of the claim runs passes: an ordered pass takes or renews the claim for the hosted orchestrator, a
session that works renews it, and one that is stopped lets it expire. An open pass whose claim ended or changed hands or
whose user watches no task any more is cancelled and its events are open again; after an expiry the next one waits
`YIELD`, so another orchestrator can take over. A session that ended is placed again for an open pass by
`agent_hub.monitorops.orchestrator`, with its bounds.

`turn_pass` is the pass whose turn the orchestrator is in, or was in last (`delivery.began`), also when that pass was
cancelled before the hub learned of the turn: the ID of a pass follows from its user and its time (`key_of`), so its
prompt is known without a row. A turn a person begins clears it, and it counts only while the session works (`gate`).

The global audit lock comes first, then the row, then the claim and the watched tasks; the routes keep the same order.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.attention.derive import CREDIT_EMPTY, URGENCY_HOLD, quota_paused
from agent_hub.audit.chain import AuditRow, append_audit, brief_audit_lock
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.orchestration import events, store
from agent_hub.orchestration.holder import HOSTED

Connection = psycopg.Connection[Any]
BUSY, QUIET = timedelta(minutes=10), timedelta(minutes=25)
"""From one pass to the next while a watched task works, and while none does."""
YIELD = timedelta(minutes=10)
CLAIM = timedelta(minutes=45)
"""How long the hosted orchestrator's claim holds without a renewal, as the default of the claim route."""
AUDIT, CLAIM_AUDIT = "orchestration.pass", "orchestration.claim"
SCHEDULE, EVENT = "schedule", "event"
NONE, PAUSED, HELD, STOPPED, WAITING = "none", "paused", "held", "stopped", "waiting"
RUNNING, ORDERED, SCHEDULED = "running", "ordered", "scheduled"
SESSION_ENDED, NO_WATCHED_TASK = "session_ended", "no_watched_task"
RESTING = ("idle", "suspended")
"""The states of a session that can take a pass."""


@dataclass(frozen=True)
class Row:
    """The user's row; a user without one has the defaults."""

    paused_at: datetime | None = None
    not_before: datetime | None = None
    pass_id: UUID | None = None
    cause: str | None = None
    ordered_at: datetime | None = None
    event_tasks: tuple[UUID, ...] = ()
    event_kinds: tuple[str, ...] = ()
    led_tasks: tuple[UUID, ...] = ()
    last_pass: UUID | None = None
    last_cause: str | None = None
    last_at: datetime | None = None
    last_session: UUID | None = None
    turn_pass: UUID | None = None


@dataclass(frozen=True)
class Facts:
    """What `standing` decides from."""

    row: Row = Row()
    claim: store.Claim | None = None
    phase: str | None = None
    """The phase of the hosted orchestrator (`hosted.status`), None without one."""
    reason: str | None = None
    """The reason of the phase, or the step of a start."""
    session: UUID | None = None
    session_state: str | None = None
    device: UUID | None = None
    connected: bool = False
    prompt_waiting: bool = False
    stopped_by_person: bool = False
    held_up: tuple[str, datetime | None] | None = None
    """What keeps the session from any turn, quota or credit, and until when."""
    watching: bool = False
    """Whether the user watches a task; `working` and `waking` are about the watched ones."""
    working: bool = False
    waking: bool = False


@dataclass(frozen=True)
class Standing:
    """Where the user's passes stand (module docstring)."""

    state: str
    reason: str | None = None
    until: datetime | None = None
    next_at: datetime | None = None
    """The earliest next pass, None while only a person, credit, a resume or a watched task brings one."""


# --- what is read ---------------------------------------------------------------------------------------------------

_ROW = (
    "SELECT paused_at, not_before, pass_id, cause, ordered_at, event_tasks, event_kinds, led_tasks, last_pass,"
    " last_cause, last_at, last_session, turn_pass FROM hub.orchestrator_passes WHERE user_id = %s"
)
_SESSION = (
    "SELECT s.wait_until, EXISTS (SELECT 1 FROM hub.session_access q WHERE q.session_id = s.id AND q.wait IS NOT NULL),"
    " s.state_reason, a.category, a.reason FROM hub.session s LEFT JOIN hub.task_attention a ON a.task_id = s.task_id"
    " WHERE s.id = %s"
)
_WATCHED = f"SELECT {events.watching('%(user)s')}, {events.working('%(user)s')}, {events.waking('%(user)s')}"


def read_row(connection: Connection, user: UUID, *, lock: bool = False) -> Row:
    """The user's row; with `lock` it exists afterwards and is held."""
    if lock:
        connection.execute(
            "INSERT INTO hub.orchestrator_passes (user_id) VALUES (%s) ON CONFLICT (user_id) DO NOTHING", (user,)
        )
    found = connection.execute(_ROW + (" FOR UPDATE" if lock else ""), (user,)).fetchone()
    if found is None:
        return Row()
    return Row(*found[:5], *(tuple(value or ()) for value in found[5:8]), *found[8:])


def _held_up(connection: Connection, session: UUID, state: str, now: datetime) -> tuple[str, datetime | None] | None:
    """What keeps the session from a turn: used-up credit or cost bound, the model quota, the urgency rule."""
    row = connection.execute(_SESSION, (session,)).fetchone()
    if row is None or state in hosted.ENDED:
        return None
    wait_until, order_waits, reason, category, attention = row
    if state == "suspended" and reason in hosted.CREDIT:
        return reason, None
    if (category, attention) == CREDIT_EMPTY:
        return "credit_exhausted", None
    if (category, attention) == URGENCY_HOLD:
        return URGENCY_HOLD[1], None
    if wait_until is not None and wait_until > now:
        return hosted.QUOTA, wait_until
    return (hosted.QUOTA, None) if order_waits and quota_paused(state, reason) else None


def read(connection: Connection, user: UUID, now: datetime, *, lock: bool = False) -> Facts:
    """The user's facts; with `lock` the row is held (the caller holds the audit lock)."""
    from agent_hub.sessions import failover  # noqa: PLC0415 - the session modules refresh the attention record

    row, claim = read_row(connection, user, lock=lock), store.claim(connection, user, now)
    found = hosted.view(connection, user, now)["orchestrator"]
    if found is None:
        return Facts(row, claim)
    watched = connection.execute(_WATCHED, {"user": user, "now": now}).fetchone()
    watches, works, wakes = cast(tuple[Any, ...], watched)
    status, named, agent = found["status"], found["session"], found["agent"]
    session = None if named is None else UUID(named["session_id"])
    state = None if named is None else named["state"]
    ended = status["phase"] == "ended" and session is not None
    active = agent is not None and agent["state"] == "active"
    connected = active and session is not None and hosted.connected(connection, session, user)
    # the status of a suspended session names its pause, not that its VM lost the claim: `delivery` hands it no pass
    lost = hosted.CLAIM_MISSING if active and not connected else None
    return Facts(
        row,
        claim,
        phase=status["phase"],
        reason=lost or status["step"] or status["reason"],
        session=session,
        session_state=state,
        device=None if named is None or named["device_id"] is None else UUID(named["device_id"]),
        connected=connected,
        prompt_waiting=status["prompt_waiting"],
        stopped_by_person=ended and failover.held(connection, cast(UUID, session))[0],
        held_up=None if session is None else _held_up(connection, session, cast(str, state), now),
        watching=bool(watches),
        working=bool(works),
        waking=bool(wakes),
    )


# --- the decision ---------------------------------------------------------------------------------------------------


def interval(facts: Facts) -> timedelta:
    return BUSY if facts.working else QUIET


def _due(facts: Facts, now: datetime) -> datetime:
    """The earliest next pass: at once for an event and for the first one, else the interval after the last."""
    last, earliest = facts.row.last_at, facts.row.not_before
    due = now if last is None or facts.waking else max(now, last + interval(facts))
    return due if earliest is None else max(due, earliest)


def _blocked(facts: Facts, due: datetime) -> Standing | None:  # noqa: PLR0911 - one line of the table each
    """The states in which no pass is ordered or handed over, None when the session can take one."""
    if facts.phase == "closed":
        return Standing(STOPPED, "task_closed")
    if facts.stopped_by_person:
        return Standing(STOPPED, "stopped_by_person")
    if facts.held_up is not None:
        reason, until = facts.held_up
        return Standing(STOPPED, reason, until, None if until is None else max(until, due))
    if facts.phase in {"starting", "stopping", "waiting"} or facts.session is None:
        return Standing(WAITING, facts.reason or facts.phase, next_at=due)
    if facts.phase != "ended" and not facts.connected:
        return Standing(WAITING, facts.reason or "connecting", next_at=due)
    if facts.session_state == "working":
        return Standing(RUNNING, next_at=due)
    return Standing(WAITING, "prompt_waiting", next_at=due) if facts.prompt_waiting else None


def standing(facts: Facts, now: datetime) -> Standing:
    """Where the user's passes stand (module docstring)."""
    if facts.phase is None:
        return Standing(NONE)
    if facts.row.paused_at is not None:
        return Standing(PAUSED)
    if not facts.watching:
        return Standing(STOPPED, NO_WATCHED_TASK)
    due = _due(facts, now)
    if facts.claim is not None and facts.claim.holder != HOSTED:
        until = facts.claim.expires_at
        return Standing(HELD, "claim_held", until, max(until, due))
    blocked = _blocked(facts, due)
    if blocked is not None:
        return blocked
    ended = SESSION_ENDED if facts.phase == "ended" else None
    ordered = facts.row.pass_id is not None
    return Standing(ORDERED if ordered else SCHEDULED, ended, next_at=now if ordered else due)


# --- the changes ----------------------------------------------------------------------------------------------------


def audit(  # noqa: PLR0917 - the parts of one audit row
    connection: Connection,
    user: UUID,
    now: datetime,
    step: str,
    actor: tuple[str, UUID | None] = ("hub", None),
    action: str = AUDIT,
    **detail: Any,
) -> None:
    """One audit row of the user's passes; `actor`: the hub, the user or the device."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor[0],
            actor_id=actor[1],
            action=action,
            result="ok",
            device_id=actor[1] if actor[0] == "device" else None,
            target_kind="user",
            target_id=str(user),
            detail={"step": step, **detail},
        ),
    )


def key_of(user: UUID, ms: int) -> UUID:
    """The ID of the pass ordered for the user at the Unix time `ms`: a UUIDv7 with that time and, as the rest, bits of
    SHA-256 over the user and the time. So a pass is recognised from its time alone, also once no row names it."""
    rest = hashlib.sha256(f"{AUDIT}:{user}:{ms}".encode()).digest()[:10]
    return UUID(uuid7(ms, rest))


def cancel(connection: Connection, user: UUID, row: Row, reason: str, now: datetime) -> None:
    """End the open pass that was never handed over: its events are open again, with the time it was ordered."""
    events.restore(connection, user, row.event_tasks, row.event_kinds, cast(datetime, row.ordered_at))
    connection.execute(
        "UPDATE hub.orchestrator_passes SET pass_id = NULL, cause = NULL, ordered_at = NULL, event_tasks = NULL,"
        " event_kinds = NULL, led_tasks = NULL, not_before = %s WHERE user_id = %s",
        (now + YIELD if reason == "claim_expired" else None, user),
    )
    audit(connection, user, now, "cancelled", pass_id=str(row.pass_id), cause=row.cause, reason=reason)


def _order(connection: Connection, user: UUID, facts: Facts, now: datetime) -> bool:
    """Order the next pass with the open events; whether there is one."""
    found = events.opened(connection, user, now)
    named = [event for event in found if event.readable]
    own = [event for event in named if not event.led]
    last = facts.row.last_at
    if not own and last is not None and now < last + interval(facts):
        # what woke the sweep is gone: events of tasks the user reads no more go too, and those led by another wait
        events.take(connection, user, [event.task for event in found if event not in named])
        return False
    events.take(connection, user, [event.task for event in found])
    key, cause, until = key_of(user, time.time_ns() // 1_000_000), EVENT if own else SCHEDULE, now + CLAIM
    store.take_claim(connection, user, HOSTED, until, now)
    if facts.claim is None:
        detail: dict[str, Any] = {"holder": HOSTED.name, "holder_agent": None, "until": format_time(until)}
        audit(connection, user, now, "take", action=CLAIM_AUDIT, **detail)
    led = [event.task for event in named if event.led]
    connection.execute(
        "UPDATE hub.orchestrator_passes SET pass_id = %s, cause = %s, ordered_at = %s, event_tasks = %b::uuid[],"
        " event_kinds = %b::text[], led_tasks = %b::uuid[], not_before = NULL WHERE user_id = %s",
        (key, cause, now, [event.task for event in named], [event.kind for event in named], led, user),
    )
    audit(connection, user, now, "ordered", pass_id=str(key), cause=cause, events=len(named), led=len(led))
    return True


def _lost(facts: Facts, found: Standing) -> str | None:
    """Why the open pass is cancelled, None while it stays."""
    if facts.row.pass_id is None:
        return None
    if found.state in {NONE, PAUSED, HELD}:
        return "claim_held" if found.state == HELD else found.state
    if found.reason in {NO_WATCHED_TASK, "task_closed", "stopped_by_person"}:
        return found.reason
    return "claim_expired" if facts.claim is None else None


def _renews(facts: Facts, found: Standing, now: datetime) -> bool:
    """Whether the working session renews its claim: less than half of it is left. After a pause it does so too, until
    it ends the pass it works on."""
    works = found.state == RUNNING or (found.state == PAUSED and facts.session_state == "working")
    if not works or facts.claim is None or facts.claim.holder != HOSTED:
        return False
    return facts.claim.expires_at - now < CLAIM / 2


def _frees(facts: Facts, found: Standing) -> bool:
    """Whether the hosted orchestrator's claim ends: the passes are paused and its session works no more."""
    held = facts.claim is not None and facts.claim.holder == HOSTED
    return found.state == PAUSED and held and facts.session_state != "working"


def _acts(facts: Facts, found: Standing, now: datetime) -> bool:
    due = found.state == SCHEDULED and cast(datetime, found.next_at) <= now
    return due or _lost(facts, found) is not None or _frees(facts, found) or _renews(facts, found, now)


def _free(connection: Connection, user: UUID, now: datetime) -> None:
    store.release_claim(connection, user, HOSTED, now)
    audit(connection, user, now, "release", action=CLAIM_AUDIT, holder=HOSTED.name, holder_agent=None)


def step(connection: Connection, user: UUID, now: datetime) -> UUID | None:
    """Decide the user's passes once (module docstring); the device that is to fetch the open pass now. The facts are
    read without a lock first, and again under the locks before anything is written; `AuditHeld` while another
    transaction holds the audit lock for long."""
    facts = read(connection, user, now)
    found = standing(facts, now)
    if _acts(facts, found, now):
        brief_audit_lock(connection)
        facts = read(connection, user, now, lock=True)
        found = standing(facts, now)
        lost = _lost(facts, found)
        if lost is not None:
            cancel(connection, user, facts.row, lost, now)
            return None
        if _frees(facts, found):
            _free(connection, user, now)
            return None
        if _renews(facts, found, now):
            store.renew_claim(connection, user, HOSTED, now + CLAIM, now)
        elif not _acts(facts, found, now) or not _order(connection, user, facts, now):
            return None
        else:
            found = Standing(ORDERED)
    return facts.device if found.state == ORDERED and facts.session_state in RESTING else None


def _works(connection: Connection, user: UUID) -> bool:
    """Whether the session of the user's hosted orchestrator works: all a pause asks of the facts `read` reads."""
    main = hosted.newest_main(connection, user)
    if main is None:
        return False
    row = connection.execute("SELECT state = 'working' FROM hub.session WHERE id = %s", (main[0],)).fetchone()
    return row is not None and bool(row[0])


def pause(connection: Connection, user: UUID, now: datetime) -> bool:
    """The user pauses the passes: the open one is cancelled and the claim is free; whether that changed anything. A
    pass the session already works on goes on, so the claim of a working session stays until it rests (`_frees`): no
    other orchestrator runs passes next to it. The caller holds the audit lock."""
    row = read_row(connection, user, lock=True)
    if row.paused_at is not None:
        return False
    if row.pass_id is not None:
        cancel(connection, user, row, PAUSED, now)
    connection.execute("UPDATE hub.orchestrator_passes SET paused_at = %s WHERE user_id = %s", (now, user))
    claim = store.claim(connection, user, now)
    if claim is not None and claim.holder == HOSTED and not _works(connection, user):
        _free(connection, user, now)
    audit(connection, user, now, PAUSED, ("user", user))
    return True


def resume(connection: Connection, user: UUID, now: datetime) -> bool:
    """The user resumes the passes; the next one comes by the schedule. The caller holds the audit lock."""
    if read_row(connection, user, lock=True).paused_at is None:
        return False
    connection.execute("UPDATE hub.orchestrator_passes SET paused_at = NULL WHERE user_id = %s", (user,))
    audit(connection, user, now, "resumed", ("user", user))
    return True


# --- who is looked at, and what the user sees -------------------------------------------------------------------------

_CANDIDATES = (
    "SELECT h.user_id, p.pass_id IS NOT NULL OR (p.paused_at IS NOT NULL AND EXISTS (SELECT 1"
    " FROM hub.orchestrator_claim f WHERE f.user_id = h.user_id AND f.ended_at IS NULL AND f.expires_at > %(now)s"
    " AND f.holder_name = 'hosted')) OR (p.paused_at IS NULL"
    " AND (p.not_before IS NULL OR p.not_before <= %(now)s)"
    f" AND {events.may_watch('h.user_id')}"
    " AND NOT EXISTS (SELECT 1 FROM hub.orchestrator_claim c WHERE c.user_id = h.user_id AND c.ended_at IS NULL"
    " AND c.expires_at > %(now)s AND c.holder_name <> 'hosted')"
    " AND (p.last_at IS NULL OR p.last_at <= %(quiet)s"
    f" OR (p.last_at <= %(busy)s AND {events.among_working('h.user_id')}) OR {events.may_wake('h.user_id')}))"
    f" FROM (SELECT DISTINCT o.user_id FROM {ROWS} o WHERE o.user_id > %(after)s ORDER BY o.user_id LIMIT %(limit)s) h"
    " LEFT JOIN hub.orchestrator_passes p ON p.user_id = h.user_id ORDER BY h.user_id"
)
PAGE = 50
"""The users one statement looks at, so it stays far below 100 ms however many there are and however much they watch."""
NO_JIT = "SET LOCAL jit = off"
"""The look runs without JIT compilation: once the planner's estimate passes the server's JIT threshold, compiling takes
longer than the look (`agent_hub.pulls.read` and `agent_hub.models.access` found the same for theirs)."""


def candidates(connection: Connection, now: datetime, after: UUID) -> tuple[list[UUID], UUID | None]:
    """Those of the next `PAGE` users after `after` with an open pass or one that may be due, by their IDs, and the last
    user looked at, None once there is no further page. The caller holds a transaction (`NO_JIT`)."""
    connection.execute(NO_JIT)
    params = {"now": now, "quiet": now - QUIET, "busy": now - BUSY, "after": after, "limit": PAGE}
    rows = connection.execute(_CANDIDATES, params).fetchall()
    return [cast(UUID, user) for user, due in rows if due], cast(UUID, rows[-1][0]) if len(rows) == PAGE else None


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def view(connection: Connection, user: UUID, now: datetime) -> dict[str, Any]:
    """What the user sees of the passes: the state with its reason, the next, the open and the last pass."""
    facts = read(connection, user, now)
    found, row = standing(facts, now), facts.row
    opened = None
    if row.pass_id is not None:
        opened = {
            "pass_id": str(row.pass_id),
            "cause": row.cause,
            "ordered_at": _time(row.ordered_at),
            "events": events.readable(connection, user, row.event_tasks),
        }
    last = None
    if row.last_pass is not None:
        last = {
            "pass_id": str(row.last_pass),
            "cause": row.last_cause,
            "at": _time(row.last_at),
            "session_id": str(row.last_session),
        }
    return {
        "state": found.state,
        "reason": found.reason,
        "until": _time(found.until),
        "next_at": _time(found.next_at),
        "holder": None if facts.claim is None else facts.claim.holder.view(),
        "paused_at": _time(row.paused_at),
        "interval_seconds": int(interval(facts).total_seconds()),
        "events": events.count(connection, user),
        "open": opened,
        "last": last,
    }
