"""Durable, content-free session pings (03-api.md sections 4.9, 6.1, 6.2; 02-data-model.md section 2.6; ADR-020).

A new whiteboard entry sent with `notify:true` pings the active sessions in its scope - org level: every session of the
org; workgroup level: of the workgroup; task level: of the task. "Active" means not `stopping`, `stopped` or `failed`:
a stopping session ends without a further turn and would never deliver the notice. `create_whiteboard_pings` writes one
`session_ping` row per session (kind `whiteboard.entry`, the level, `ref` = the entry) in the storing transaction; a
session that has no device yet keeps its row and gets it with its device's state once it is placed.

After the commit `ping_hints` names, for every device that runs one of those sessions, the hint `ping {org_id, wg_id?,
task_id?, level, entry_id}` (one per device; the runner pings its own sessions in scope, 05-runner.md section 9). The
hub never queues hints: an offline device finds the rows in the `pings` section of `GET /v1/device/state`
(`undelivered`) and the runner marks each delivered ping with the outbox audit item `ping.delivered` (outbox area).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from secrets import randbelow
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from agent_hub.audit.chain import BRIEF_WAIT
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.whiteboards.projection import ENTRY, ORG, TASK, BoardEvent

Connection = psycopg.Connection[Any]
INACTIVE = ("stopping", "stopped", "failed")
"""Session states that are not pinged."""
STATE_LIMIT = 1000
"""At most this many undelivered pings in one device state (chosen by `undelivered_read`)."""
TURNING_SHARE = 4
"""One part in this many of a full page goes through the pings the rest of the page leaves out (`undelivered_read`)."""
TURN_SECONDS = 90
"""How long that part shows the same pings at least: the first read after that moves it on. A runner stores the pings of
a state in the last steps of a run (`agent_runner.reconcile.engine`) and reads the next one 30 seconds after the end of
the run (`PERIOD_S` there, a test compares them), so with runs of up to a minute it applies a page of every turn."""
KEEP_WAIT_MS = 1
"""The longest wait of `keep_turn` for a lock, the shortest PostgreSQL knows: 0 would mean no bound."""
OPEN_SQL = "p.delivered_at IS NULL AND p.attempts IS DISTINCT FROM 0"
"""SQL over `hub.session_ping p`: the device still has to be sent it. A ping the hub only keeps, since the device told
its working session itself (attempt 0, `agent_hub.notifications.steps`), is not; when the hub gives such a ping up, it
has no attempt instead (NULL, `steps._stop_asking`) and is sent. The condition of both indexes of
`20270101180100_session_ping_open`, word for word."""
TURNING_SESSION_SQL = "(CASE WHEN p.delivered_at IS NULL THEN p.session_id END)"
"""SQL over `hub.session_ping p`: the session of an open ping as the index `session_ping_open` holds it, and no other.
A read of single pings never names the plain column: every index that begins with it (`session_ping_undelivered`) would
serve such a condition as well, and by the statistics of the day the planner may take one of them and then read and sort
all waiting pings of the session for each single one. So each of the two reads has a form of the session of its own,
which only its index has."""
FRONT_SESSION_SQL = "(CASE WHEN p.attempts IS DISTINCT FROM 0 THEN p.session_id END)"
"""SQL over `hub.session_ping p`: the same session as the index `session_ping_open_kind` holds it, and no other
(`TURNING_SESSION_SQL`)."""
WAKE, WHITEBOARD, GIVEN_UP = 0, 1, 2
"""The kinds of ping a page tells apart, in the order it lists them (`KIND_SQL`)."""
KIND_SQL = (
    f"CASE WHEN p.gave_up_at IS NOT NULL THEN {GIVEN_UP}"
    f" WHEN p.kind = '{ENTRY}' AND p.step_ended_at IS NULL THEN {WHITEBOARD} ELSE {WAKE} END"
)
"""SQL over `hub.session_ping p`: its kind on a page, an expression of the index `session_ping_open_kind`. The ping that
an open step of the session was closed has the kind of an entry and the end of its step
(`agent_hub.notifications.rules.ping_asker`): it is a wake, as it is for the runner (`agent_runner.pings.wake`)."""


def _scope_clause(level: str) -> str:
    if level == ORG:
        return "org_id = %s"
    return "wg_id = %s AND task_id = %s" if level == TASK else "wg_id = %s"


def _scope_ids(event: BoardEvent) -> tuple[UUID | None, ...]:
    if event.level == ORG:
        return (event.org_id,)
    return (event.wg_id, event.task_id) if event.level == TASK else (event.wg_id,)


def create_whiteboard_pings(connection: Connection, event: BoardEvent) -> int:
    """One `session_ping` row per active session in the scope of the entry; the number of rows."""
    sessions = connection.execute(
        f"SELECT id FROM hub.session WHERE {_scope_clause(event.level)} AND state <> ALL(%s) ORDER BY id",
        (*_scope_ids(event), list(INACTIVE)),
    ).fetchall()
    millis = int(event.received_at.timestamp() * 1000)
    for (session,) in sessions:
        connection.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (uuid7(millis), session, ENTRY, event.level, str(event.ref), event.received_at),
        )
    return len(sessions)


def hint_body(level: str, org_id: UUID, wg_id: UUID | None, task_id: UUID | None, entry_id: UUID) -> dict[str, Any]:
    """The body of the `ping` hint (`wg_id` below the org level, `task_id` on the task level)."""
    body: dict[str, Any] = {"org_id": str(org_id), "level": level, "entry_id": str(entry_id)}
    if level != ORG:
        body["wg_id"] = str(wg_id)
    if level == TASK:
        body["task_id"] = str(task_id)
    return body


def ping_hints(connection: Connection, entry_id: UUID) -> list[tuple[UUID, dict[str, Any]]]:
    """`(device, hint body)` for every device with an undelivered ping of the entry, sorted by device."""
    rows = connection.execute(
        "SELECT DISTINCT s.device_id, w.level, w.org_id, w.wg_id, w.task_id FROM hub.session_ping p"
        " JOIN hub.session s ON s.id = p.session_id JOIN hub.whiteboard_entry w ON w.id = %s"
        " WHERE p.kind = %s AND p.ref = %s AND p.delivered_at IS NULL AND s.device_id IS NOT NULL"
        " AND s.state <> ALL(%s) ORDER BY s.device_id",
        (entry_id, ENTRY, str(entry_id), list(INACTIVE)),
    ).fetchall()
    return [(device, hint_body(level, org, wg, task, entry_id)) for device, level, org, wg, task in rows]


def asker_hints(connection: Connection, ref: str) -> list[tuple[UUID, dict[str, Any]]]:
    """`(device, hint body)` for the undelivered pings of `ref` of sessions outside the entry's own task - the session
    that captured the task with `person.request` (ADR-351): the hint names the session's own task, so its runner finds
    the session in scope and fetches the durable ping. Sorted by device."""
    rows = connection.execute(
        "SELECT DISTINCT s.device_id, s.org_id, s.wg_id, s.task_id FROM hub.session_ping p"
        " JOIN hub.session s ON s.id = p.session_id WHERE p.kind = %s AND p.level = %s AND p.ref = %s"
        " AND p.delivered_at IS NULL AND s.device_id IS NOT NULL AND s.state <> ALL(%s)"
        " AND NOT EXISTS (SELECT 1 FROM hub.whiteboard_entry w WHERE w.id::text = p.ref AND w.task_id = s.task_id)"
        " ORDER BY s.device_id",
        (ENTRY, TASK, ref, list(INACTIVE)),
    ).fetchall()
    return [(device, hint_body(TASK, org, wg, task, UUID(ref))) for device, org, wg, task in rows]


def _walk(name: str, streams: str) -> str:
    """Two CTEs over the streams of pings that fulfil `streams`: `<name>_walk` takes the newest ping of each stream,
    then the second newest of each, and so on, and `<name>` its first rows, one more than a page holds. The walk is read
    only as far as that, so the rows read follow from the page and never from the backlog."""
    return (
        f" {name}_walk (turn, place, session_id, kind, created_at, id) AS (SELECT * FROM (SELECT 1, row_number() OVER"
        " (ORDER BY t.rests, t.created_at DESC, t.id DESC) AS place, t.session_id, t.kind, t.created_at, t.id"
        f" FROM streams t WHERE {streams} ORDER BY place) newest"
        " UNION ALL SELECT w.turn + 1, w.place, w.session_id, w.kind, n.created_at, n.id"
        f" FROM {name}_walk w CROSS JOIN LATERAL (SELECT p.created_at, p.id FROM hub.session_ping p"
        f" WHERE {FRONT_SESSION_SQL} = w.session_id AND {KIND_SQL} = w.kind AND {OPEN_SQL}"
        " AND (p.created_at, p.id) < (w.created_at, w.id) ORDER BY p.created_at DESC, p.id DESC LIMIT 1) n),"
        f" {name} AS MATERIALIZED (SELECT w.id, w.turn, w.place FROM {name}_walk w LIMIT {STATE_LIMIT + 1})"
    )


def undelivered_read(device_id: UUID, now: datetime) -> Read:
    """The read of a device's page of pings; `listed` gives the page and `next_turn` what the hub stores for the next.

    Up to `STATE_LIMIT` pings are all on the page. A fuller one is shared (ADR-4685, section 4):

    **The front** holds the pings a session is most likely to take now, so a new wake is on the next page.

    - Last come the wakes the hub gave up and every ping of a session that holds its prompts on purpose
      (`steps.holds_sql`): neither has an end of its own, and nobody takes them now. When the hold ends, the job asks
      for the wake and the ping is among the first.
    - Before them wakes and whiteboard pings (`KIND_SQL`) take turns, so each has half of the front and the room the
      other one leaves.
    - Of each kind every session has its turn: the second newest ping of one comes after the newest of every other. In
      one turn a resting session, which reads a whiteboard ping only with its next prompt, comes after the others, and
      then the session with the newer newest ping goes first.

    **The turning part** (one in `TURNING_SHARE`) goes through every waiting ping, so none is hidden for good while
    nobody acknowledges anything. Its order is fixed to the ping itself: its session, its time and its ID, which never
    change. How many others wait, and which of them come, go, are held or released, moves no ping in it.

    - `hub.device_ping_turn` keeps where the device is: the part shows the pings after `from_ping`, and a read at or
      after `turn_ends_at` goes on after `to_ping`, the last one shown. What the front holds already is skipped.
    - A round takes only the pings written until it began (`round_at`), so those that arrive meanwhile cannot make it
      longer; they have their turn in the next one. At its end the next one begins with the first ping.

    So a ping is on a page before the round after the one it arrived in ends, and a round over n pings has at most one
    turn per `STATE_LIMIT // TURNING_SHARE` of them, whatever arrives or is delivered.

    The statement counts no backlog. It asks the index once per session of the device whether a ping waits, and those
    that have one three times for the newest ping of a kind. Then it reads at most `STATE_LIMIT` + 1 pings for each of
    the three parts of the front, and for the turning part those it shows, those of the front it skips and one more per
    session it comes past. Every one of these reads asks an index for the next single ping (`LIMIT 1`): with a larger
    limit the planner may read and sort all pings of a session, and how many these are has no bound. Which index that is
    does not follow from the statistics, because only one has the session in the form the read names it
    (`TURNING_SESSION_SQL`, `FRONT_SESSION_SQL`).

    The page itself is sorted by kind, the wakes the hub still tries first, each kind from the oldest to the newest."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - as in `steps.holds_sql`
    from agent_hub.notifications import steps  # noqa: PLC0415 - it imports this module

    turning = STATE_LIMIT // TURNING_SHARE
    return Read(
        "WITH RECURSIVE waiting AS MATERIALIZED (SELECT s.id, s.state = ANY(%(rests)s) AS rests,"
        f" {steps.holds_sql()} AS held FROM hub.session s CROSS JOIN LATERAL (SELECT 1 FROM hub.session_ping p"
        f" WHERE {TURNING_SESSION_SQL} = s.id AND {OPEN_SQL} ORDER BY p.created_at LIMIT 1) o"
        " WHERE s.device_id = %(device)s AND s.state NOT IN ('stopped', 'failed')),"
        # the newest ping of each session and kind
        f" streams AS MATERIALIZED (SELECT w.id AS session_id, k.kind, w.held OR k.kind = {GIVEN_UP} AS later,"
        f" w.rests AND k.kind = {WHITEBOARD} AS rests, n.created_at, n.id"
        f" FROM waiting w CROSS JOIN (VALUES ({WAKE}), ({WHITEBOARD}), ({GIVEN_UP})) k (kind)"
        f" CROSS JOIN LATERAL (SELECT p.created_at, p.id FROM hub.session_ping p WHERE {FRONT_SESSION_SQL} = w.id"
        f" AND {KIND_SQL} = k.kind AND {OPEN_SQL} ORDER BY p.created_at DESC, p.id DESC LIMIT 1) n),"
        f"{_walk('wakes', f'NOT t.later AND t.kind = {WAKE}')},"
        f"{_walk('entries', f'NOT t.later AND t.kind = {WHITEBOARD}')},"
        f"{_walk('later', 't.later')},"
        " ranked AS MATERIALIZED (SELECT r.id, row_number() OVER (ORDER BY r.part = 2, r.nth, r.part) AS nth FROM ("
        " SELECT id, 0 AS part, row_number() OVER (ORDER BY turn, place) AS nth FROM wakes"
        " UNION ALL SELECT id, 1, row_number() OVER (ORDER BY turn, place) FROM entries"
        " UNION ALL SELECT id, 2, row_number() OVER (ORDER BY turn, place) FROM later) r),"
        f" fuller AS MATERIALIZED (SELECT EXISTS (SELECT 1 FROM ranked WHERE nth > {STATE_LIMIT}) AS left_out),"
        " front AS MATERIALIZED (SELECT r.id FROM ranked r CROSS JOIN fuller u"
        f" WHERE r.nth <= CASE WHEN u.left_out THEN {STATE_LIMIT - turning} ELSE {STATE_LIMIT} END),"
        # where the turning part is now, only for a page that leaves pings out; a ping is never deleted
        " turn AS MATERIALIZED (SELECT o.over, b.begins, b.round_at, t.turn_ends_at, f.id AS from_ping, t.to_ping,"
        " COALESCE(f.session_id, '00000000-0000-0000-0000-000000000000'::uuid) AS from_session,"
        " COALESCE(f.created_at, '-infinity'::timestamptz) AS from_at,"
        " e.session_id AS to_session, e.created_at AS to_at"
        " FROM fuller u LEFT JOIN hub.device_ping_turn t ON t.device_id = %(device)s"
        " CROSS JOIN LATERAL (SELECT COALESCE(t.turn_ends_at <= %(now)s::timestamptz, true) AS over) o"
        " CROSS JOIN LATERAL (SELECT o.over AND t.to_ping IS NULL AS begins,"
        " CASE WHEN o.over AND t.to_ping IS NULL THEN %(now)s::timestamptz ELSE t.round_at END AS round_at) b"
        " LEFT JOIN LATERAL (SELECT p.id, p.session_id, p.created_at FROM hub.session_ping p"
        " WHERE p.id = CASE WHEN o.over THEN t.to_ping ELSE t.from_ping END OFFSET 0) f ON true"
        " LEFT JOIN LATERAL (SELECT p.id, p.session_id, p.created_at FROM hub.session_ping p WHERE p.id = t.to_ping"
        " OFFSET 0) e ON true WHERE u.left_out),"
        # one more than it shows, which says whether the round goes on
        " turned AS MATERIALIZED (SELECT r.id, row_number() OVER (ORDER BY r.session_id, r.at, r.id) AS nth"
        " FROM (SELECT w.id AS session_id, n.at, n.id FROM (SELECT x.id FROM waiting x"
        " WHERE x.id >= (SELECT from_session FROM turn) ORDER BY x.id) w CROSS JOIN LATERAL (WITH RECURSIVE"
        " step (at, id) AS ((SELECT p.created_at, p.id FROM hub.session_ping p"
        f" WHERE {TURNING_SESSION_SQL} = w.id AND {OPEN_SQL}"
        " AND p.created_at <= (SELECT round_at FROM turn) AND (p.created_at, p.id) >"
        " (CASE WHEN w.id = (SELECT from_session FROM turn) THEN (SELECT from_at FROM turn)"
        " ELSE '-infinity'::timestamptz END,"
        " COALESCE((SELECT from_ping FROM turn), '00000000-0000-0000-0000-000000000000'::uuid))"
        " ORDER BY p.created_at, p.id LIMIT 1) UNION ALL SELECT m.created_at, m.id FROM step CROSS JOIN LATERAL"
        " (SELECT p.created_at, p.id FROM hub.session_ping p"
        f" WHERE {TURNING_SESSION_SQL} = w.id AND {OPEN_SQL}"
        " AND p.created_at <= (SELECT round_at FROM turn) AND (p.created_at, p.id) > (step.at, step.id)"
        " ORDER BY p.created_at, p.id LIMIT 1) m)"
        f" SELECT at, id FROM step WHERE id NOT IN (SELECT id FROM front) LIMIT {turning + 1}) n"
        f" ORDER BY w.id, n.at, n.id LIMIT {turning + 1}) r)"
        " SELECT p.id, p.session_id, p.kind, p.level, p.ref, p.created_at, x.nth,"
        " (p.session_id, p.created_at, p.id) < (t.to_session, t.to_at, t.to_ping) AS before_end,"
        " t.over, t.begins, t.round_at, t.turn_ends_at, t.from_ping, t.to_ping"
        " FROM (SELECT id, NULL::bigint AS nth FROM front UNION ALL SELECT id, nth FROM turned) x"
        " CROSS JOIN LATERAL (SELECT p.*, "
        f"{KIND_SQL} AS page_kind FROM hub.session_ping p WHERE p.id = x.id OFFSET 0) p"
        " LEFT JOIN turn t ON true ORDER BY p.page_kind, p.created_at, p.id",
        {
            "device": device_id,
            "now": now,
            "rests": list(steps.RESTS),
            "holding": list(watchdog.HOLDING_REASONS),
        },
    )


class _Row(NamedTuple):
    """One row of `undelivered_read`: a ping, its place in the turning part (None at the front), whether it comes before
    the end of the turn the hub stored (None: that is the end of the round), and the turn, the same in every row and
    empty while the page leaves nothing out."""

    id: UUID
    session_id: UUID
    kind: str
    level: str | None
    ref: str
    created_at: datetime
    nth: int | None
    before_end: bool | None
    over: bool | None
    begins: bool | None
    round_at: datetime | None
    turn_ends_at: datetime | None
    from_ping: UUID | None
    to_ping: UUID | None


class Turn(NamedTuple):
    """What `hub.device_ping_turn` keeps of a device from now on (`undelivered_read`), and the end and the last ping of
    the turn the read found stored: `keep_turn` writes only over that one."""

    round_at: datetime
    turn_ends_at: datetime
    from_ping: UUID | None
    to_ping: UUID | None
    """The last ping of the turn; None: the round ends with it."""
    found_ends_at: datetime | None
    found_to_ping: UUID | None


def listed(rows: Sequence[Sequence[Any]]) -> list[dict[str, Any]]:
    """The page of the rows of `undelivered_read`: at most `STATE_LIMIT` pings, each once."""
    turning = STATE_LIMIT // TURNING_SHARE
    return [
        {
            "ping_id": str(row.id),
            "session_id": str(row.session_id),
            "kind": row.kind,
            "level": row.level,
            "ref": row.ref,
            "created_at": format_time(row.created_at),
        }
        for row in (_Row(*found) for found in rows)
        if row.nth is None or row.nth <= turning
    ]


def next_turn(rows: Sequence[Sequence[Any]], now: datetime) -> Turn | None:
    """What the hub stores after the page of these rows of `undelivered_read`; None when it stays as it is: while
    nothing is left out, while the turn goes on, and where a round would have only one turn.

    - A turn that is over is followed by the next one, which lasts `TURN_SECONDS`. One without a ping ends at once. The
      first one of a round lasts twice as long by chance, so a device whose runs take longer than a turn does not meet
      the same turns in every round.
    - While a turn goes on, its end only ever moves back, when pings of before came in (a session moved here). So the
      part never goes past a ping that was not on every page of the turn."""
    turning = STATE_LIMIT // TURNING_SHARE
    found = [_Row(*row) for row in rows]
    if not found or found[0].round_at is None:
        return None
    turn, turned = found[0], sorted((row.nth, row) for row in found if row.nth is not None)
    end = turned[turning - 1][1] if len(turned) > turning > 0 else None
    to_ping = None if end is None else end.id
    if turn.over:
        if turn.begins and end is None:
            return None
        lasts = TURN_SECONDS * (1 + (randbelow(2) if turn.begins else 0)) if turned else 0
        ends_at = now + timedelta(seconds=lasts)
    elif end is not None and end.before_end is not False:
        assert turn.turn_ends_at is not None
        ends_at = turn.turn_ends_at
    else:
        return None
    assert turn.round_at is not None
    return Turn(turn.round_at, ends_at, turn.from_ping, to_ping, turn.turn_ends_at, turn.to_ping)


def keep_turn(connection: Connection, device_id: UUID, turn: Turn) -> None:
    """Store the turn of the device, unless another read moved it on since this one read it, or another writer has the
    row now: a request never waits for it (ADR-1191). Such a writer is another hub that stores a turn for the same
    device. When it stores none after all, the next read finds the same to store. The bound holds for a row that is
    there and for the first one, which another transaction has inserted and not committed yet; it stays for the later
    locks of the transaction."""
    try:
        with connection.transaction():
            connection.execute(BRIEF_WAIT, (f"{KEEP_WAIT_MS}ms",))
            connection.execute(
                "INSERT INTO hub.device_ping_turn AS t (device_id, round_at, turn_ends_at, from_ping, to_ping)"
                " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET round_at = EXCLUDED.round_at,"
                " turn_ends_at = EXCLUDED.turn_ends_at, from_ping = EXCLUDED.from_ping, to_ping = EXCLUDED.to_ping"
                " WHERE t.turn_ends_at = %s AND t.to_ping IS NOT DISTINCT FROM %s",
                (device_id, *turn),
            )
    except psycopg.errors.LockNotAvailable:
        return


def undelivered(connection: Connection, device_id: UUID, now: datetime) -> list[dict[str, Any]]:
    """The page of undelivered pings of the sessions on the device that have not ended, at most `STATE_LIMIT`, chosen
    and sorted as `undelivered_read` says."""
    return listed(kept.rows(connection, undelivered_read(device_id, now)))
