"""The places of the automatic sign-ins of a device (05-runner.md section 11.3, 03-api.md section 6.1, rule E-76).

An automatic sign-in of a subscription, of either agent program, runs a browser of its own on the device, and many at
once used up its memory. Any number may be asked for; how many run, and in which order the others follow, the hub
decides here. The device only reports (`POST /v1/device/sign-in-places`): every sign-in it holds and the memory it
measures as free. `report` keeps that list (`hub.sign_in_place`) and answers for each one whether it may run.

- **The whole list, every time.** A sign-in the report does not name has ended, so giving a place back, a cancelled
  sign-in and a restarted device need no message of their own, and a lost answer is repaired by the next report: one
  it names as not running never started, so it is decided again and its memory counts anew.
- **In parts** (`Part`). One report names at most `MOST` sign-ins; a longer list comes in several, in the order of the
  queue. Each answer names where the next part begins (`after`), and the device orders its next list by the `since`
  the hub gave each sign-in. A part is the whole list of its own range only. What waits before it was decided just
  before, so the places go on from the last waiting row before the range (`_ahead`), and no part counts another one
  again. Only the first who wait in the whole queue are admitted. Where a part finds that an earlier one has to be
  decided anew (a place became free, or a sign-in belongs before the part), the answer says `again`, and the device
  begins a new round at once.
- **Order.** A sign-in a person asked for (`REQUEST`) comes before a renewal of the device's own (`RENEWAL`); among
  equals the older one. A request is as old as the request itself, so it keeps its place when the rows are lost.
- **Memory.** A sign-in is admitted while `COST_MIB` are free for it and, when others run, `RESERVE_MIB` beside it. One
  admitted less than `YOUNG` ago counts with its whole cost, because the measurement does not show it yet. A device
  that cannot measure runs one at a time. So no fixed number of places exists. A device that reports in parts names how
  many it runs in all, so those of a later part count also when their rows are lost.
- **Refused by the device.** One bound is the device's own: it starts no sign-in with too little memory left
  (`login.memory`). It then reports the sign-in as not running with `refused`, the hub keeps that reason with the row
  until the next admission, and the sign-in waits again with a place and its full time.
- **Time.** No wait counts against the 15 minutes of a request (`store.TTL`): while it waits, each report moves its
  expiry, and with its admission the 15 minutes begin. Its follow-ups move with it, since an expired follow-up closes
  its whole chain. A device that reports no more moves nothing, so its requests still expire.
- **Seen by the person.** A waiting request names since when it waits and its place (`waits`, in the request's view);
  both are stored, so no client counts. Every change is told to the person's browsers (`Told`).

Locks: the device's own advisory lock, then the waiting requests with their follow-ups, oldest first as in
`store.end_chain`, `store.fail_device`, `store.expire_due` and `store.lock_logins`, then the rows of the places.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.requests.store import SUBSCRIPTION_LOGINS, TTL, RequestRow

Connection = psycopg.Connection[Any]
REQUEST, RENEWAL = "request", "renewal"
MOST = 5000
"""The sign-ins one report names (`contracts/api/device-sign-in-places.request.json`)."""
COST_MIB = 1024
"""What one sign-in may use. Twelve at once were measured at about 620 MiB each."""
RESERVE_MIB = 2048
"""What stays free beside the sign-ins once one runs."""
YOUNG = timedelta(seconds=60)
"""How long after its admission the measured memory may not show a sign-in yet."""
MOVE = timedelta(seconds=60)
"""The expiry of a waiting request moves in steps of this length, so not every report writes it."""
LOCK = 1_902_317_446
"""The class of the advisory lock that lets one report of a device run at a time."""


@dataclass(frozen=True)
class SignIn:
    """One sign-in as its device reports it."""

    id: UUID
    kind: str
    running: bool
    refused: str | None = None
    """Why the device did not start it although the hub had admitted it."""


@dataclass(frozen=True)
class Part:
    """The range of the device's list one report covers: what follows the sign-in `after` (None: from the start) up to
    the last one it names when `more` follow, else up to the end. `running`: how many the device runs in all parts."""

    after: UUID | None = None
    more: bool = False
    running: int = 0


WHOLE = Part()


@dataclass(frozen=True)
class Told:
    """The browsers of `user` hear that the place of a request changed; `place` 0: it waits no more."""

    user: UUID
    request: UUID
    place: int
    seq: int
    """The newest response of the request, 0 before the first: the change is no response."""


Key = tuple[bool, datetime, UUID]
"""Where a sign-in stands in the queue: a renewal behind every request, then the older one first."""


@dataclass(frozen=True)
class _Row:
    since: datetime
    admitted_at: datetime | None
    place: int | None
    refused: str | None = None


def admissions(available_mib: int | None, *, running: int, young: int, waiting: int) -> int:
    """How many of `waiting` sign-ins may start now, beside `running` ones of which `young` are not measured yet."""
    if available_mib is None:
        return 0 if running else min(waiting, 1)
    free, count = available_mib - COST_MIB * young, 0
    while count < waiting and free - (RESERVE_MIB if running + count else 0) >= COST_MIB:
        free -= COST_MIB
        count += 1
    return count


def _requests(connection: Connection, device: UUID, ids: Sequence[UUID], now: datetime) -> dict[UUID, RequestRow]:
    """The active logins among `ids` that were sent to the device, locked with their follow-ups."""
    if not ids:
        return {}
    rows = [
        RequestRow(*record)
        for record in connection.execute(
            "SELECT id, user_id, device_id, kind, state, envelope, created_at, expires_at FROM hub.device_request"
            " WHERE device_id = %(device)s AND state IN ('pending', 'delivered') AND (id = ANY(%(ids)s::uuid[])"
            " OR envelope::jsonb #>> '{header,follows}' = ANY(%(names)s::text[]))"
            " ORDER BY created_at, id FOR UPDATE",
            {"device": device, "ids": list(ids), "names": [str(item) for item in ids]},
        )
    ]
    return {row.id: row for row in rows if not row.follows and row.kind in SUBSCRIPTION_LOGINS and row.active(now)}


def _move(connection: Connection, device: UUID, ids: Sequence[UUID], expires_at: datetime) -> None:
    """The requests and their follow-ups, locked by `_requests`, expire at `expires_at`."""
    if ids:
        connection.execute(
            "UPDATE hub.device_request SET expires_at = %(at)s WHERE device_id = %(device)s"
            " AND state IN ('pending', 'delivered') AND (id = ANY(%(ids)s::uuid[])"
            " OR envelope::jsonb #>> '{header,follows}' = ANY(%(names)s::text[]))",
            {"at": expires_at, "device": device, "ids": list(ids), "names": [str(item) for item in ids]},
        )


def _newest(connection: Connection, ids: Sequence[UUID]) -> dict[UUID, int]:
    """The newest response number of each request that has one."""
    found = connection.execute(
        "SELECT request_id, max(seq) FROM hub.device_response WHERE request_id = ANY(%s::uuid[]) GROUP BY request_id",
        (list(ids),),
    )
    return {row[0]: int(row[1]) for row in found}


def _cursor(connection: Connection, device: UUID, after: UUID) -> Key | None:
    """The key of the sign-in a part follows; None: the hub lost its rows since the part before."""
    found = connection.execute(
        "SELECT kind <> 'request', since, id FROM hub.sign_in_place WHERE device_id = %s AND id = %s", (device, after)
    ).fetchone()
    return None if found is None else (found[0], found[1], found[2])


def _drop(connection: Connection, device: UUID, names: Sequence[UUID], *, after: Key | None, until: Key | None) -> None:
    """Forget the device's sign-ins behind `after` and up to `until` that are not among `names`. Each bound is written
    only when there is one, so the index `sign_in_place_order` finds the range."""
    order = "(kind <> 'request', since, id)"
    bounds = "" if after is None else f" AND {order} > (%s::boolean, %s::timestamptz, %s::uuid)"
    bounds += "" if until is None else f" AND {order} <= (%s::boolean, %s::timestamptz, %s::uuid)"
    connection.execute(
        f"DELETE FROM hub.sign_in_place WHERE device_id = %s{bounds} AND id <> ALL(%s::uuid[])",
        (device, *(after or ()), *(until or ()), list(names)),
    )


def _ahead(connection: Connection, device: UUID, cursor: Key) -> int:
    """How many wait up to `cursor`: the place of the last of them, which the part before gave it. The rows between it
    and the cursor run, so memory bounds their number."""
    found = connection.execute(
        "SELECT place FROM hub.sign_in_place WHERE device_id = %s AND place IS NOT NULL"
        " AND (kind <> 'request', since, id) <= (%s::boolean, %s::timestamptz, %s::uuid)"
        " ORDER BY (kind <> 'request') DESC, since DESC, id DESC LIMIT 1",
        (device, *cursor),
    ).fetchone()
    return 0 if found is None else int(found[0])


def _elsewhere(connection: Connection, device: UUID, names: set[UUID], now: datetime) -> tuple[int, int]:
    """How many of the device's admitted sign-ins are not among `names`, and how many of those the measured memory may
    not show. One admitted by the last report that named it (`seen_at`) is not known to run yet, so its memory counts
    however long ago that was. Only rows without a place are read (`sign_in_place_running`): memory bounds them."""
    found = connection.execute(
        "SELECT id, admitted_at > %s OR admitted_at >= seen_at FROM hub.sign_in_place"
        " WHERE device_id = %s AND place IS NULL",
        (now - YOUNG, device),
    )
    others = [young for name, young in found if name not in names]
    return len(others), sum(others)


def _keep(connection: Connection, device: UUID, kinds: dict[UUID, str], rows: dict[UUID, _Row], now: datetime) -> None:
    """Store what was decided for the sign-ins of this report."""
    connection.execute(
        "INSERT INTO hub.sign_in_place (device_id, id, kind, since, admitted_at, place, refused, seen_at)"
        " SELECT %(device)s, n.id, n.kind, n.since, n.admitted_at, n.place, n.refused, %(now)s"
        " FROM unnest(%(ids)s::uuid[], %(kinds)s::text[], %(since)s::timestamptz[], %(admitted)s::timestamptz[],"
        " %(places)s::integer[], %(refused)s::text[]) AS n (id, kind, since, admitted_at, place, refused)"
        " ON CONFLICT (device_id, id) DO UPDATE SET since = EXCLUDED.since, admitted_at = EXCLUDED.admitted_at,"
        " place = EXCLUDED.place, refused = EXCLUDED.refused, seen_at = EXCLUDED.seen_at",
        {
            "device": device,
            "now": now,
            "ids": list(rows),
            "kinds": [kinds[item] for item in rows],
            "since": [row.since for row in rows.values()],
            "admitted": [row.admitted_at for row in rows.values()],
            "places": [row.place for row in rows.values()],
            "refused": [row.refused for row in rows.values()],
        },
    )


def _milliseconds(moment: datetime) -> datetime:
    """As exact as the device hears it (`format_time`), so both order the list alike."""
    return moment.replace(microsecond=moment.microsecond // 1000 * 1000)


def _answer(answers: list[dict[str, Any]], after: UUID | None, *, again: bool) -> dict[str, Any]:
    return {"places": answers, "after": None if after is None else {"id": str(after)}, "again": again}


def report(
    connection: Connection,
    device: UUID,
    sign_ins: Sequence[SignIn],
    available_mib: int | None,
    now: datetime,
    *,
    part: Part = WHOLE,
) -> tuple[dict[str, Any], list[Told]]:
    """Keep the sign-ins of this part of the device's list and decide which of them may run (module docstring): the
    answer to the device, and what the people who wait are told after the commit."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (LOCK, str(device)))
    cursor = None if part.after is None else _cursor(connection, device, part.after)
    if part.after is not None and cursor is None:
        return _answer([], None, again=True), []
    asked = [item.id for item in sign_ins if item.kind == REQUEST and not item.running]
    requests = _requests(connection, device, asked, now)
    # a waiting login whose request is not active any more counts no more
    held = [item for item in sign_ins if item.running or item.kind != REQUEST or item.id in requests]
    if part.more and not held:
        return _answer([], part.after, again=False), []  # it covers nothing
    names = [item.id for item in held]
    known = {
        row[0]: _Row(*row[1:])
        for row in connection.execute(
            "SELECT id, since, admitted_at, place, refused FROM hub.sign_in_place"
            " WHERE device_id = %s AND id = ANY(%s::uuid[])",
            (device, names),
        )
    }
    queue: list[tuple[Key, SignIn]] = []
    for item in held:
        before, request = known.get(item.id), requests.get(item.id)
        since = request.created_at if request is not None else before.since if before is not None else now
        queue.append(((item.kind != REQUEST, _milliseconds(since), item.id), item))
    queue.sort(key=lambda entry: entry[0])
    last = max([key for key, _ in queue[-1:]] + ([] if cursor is None else [cursor]), default=None)
    _drop(connection, device, names, after=cursor, until=last if part.more else None)

    rows: dict[UUID, _Row] = {}
    waiting: list[tuple[Key, SignIn]] = []
    for key, item in queue:
        found = known.get(item.id)
        if item.running:  # admitted, also when the hub lost its row
            rows[item.id] = _Row(key[1], (found.admitted_at if found is not None else None) or now, None)
        else:  # also one admitted before whose device never heard of it or refused it
            waiting.append((key, item))
    young = sum(1 for row in rows.values() if row.admitted_at is not None and now - row.admitted_at < YOUNG)
    others, others_young, ahead = 0, 0, 0
    if part != WHOLE:
        others, others_young = _elsewhere(connection, device, set(names), now)
        lost = max(0, part.running - len(rows) - others)  # the device runs them, and no row is left of them
        others, others_young = others + lost, others_young + lost
        ahead = 0 if cursor is None else _ahead(connection, device, cursor)
    free = admissions(
        available_mib, running=len(rows) + others, young=young + others_young, waiting=ahead + len(waiting)
    )
    grants = 0 if ahead else free  # the first of the queue wait in another part
    for index, (key, item) in enumerate(waiting):
        refused = item.refused or (known[item.id].refused if item.id in known else None)
        if index < grants:
            rows[item.id] = _Row(key[1], now, None)
        else:
            rows[item.id] = _Row(key[1], None, ahead + index - grants + 1, refused)
    misplaced = cursor is not None and bool(queue) and queue[0][0] <= cursor
    again = misplaced or (not part.more and ahead > 0 and free > 0)

    expires = {item: row.expires_at for item, row in requests.items()}
    moved = [
        item for item in requests if rows[item].admitted_at is not None or now + TTL - expires[item] >= MOVE
    ]  # those admitted now, and those that wait on
    _move(connection, device, moved, now + TTL)
    expires.update(dict.fromkeys(moved, now + TTL))
    _keep(connection, device, {item.id: item.kind for item in held}, rows, now)
    answers = [
        {
            "id": str(item),
            "admitted": row.admitted_at is not None,
            "place": row.place,
            "expires_at": format_time(expires[item]) if item in expires else None,
            "since": format_time(row.since),
        }
        for item, row in rows.items()
    ]
    changed = [item for item in requests if rows[item].place != (known[item].place if item in known else None)]
    newest = _newest(connection, changed) if changed else {}
    told = [Told(requests[item].user_id, item, rows[item].place or 0, newest.get(item, 0)) for item in changed]
    return _answer(answers, last[2] if part.more and last is not None else None, again=again), told


def waits(connection: Connection, row: RequestRow, now: datetime) -> dict[str, Any] | None:
    """Since when an active login waits for a place and its place in the queue, None when it does not wait."""
    if row.kind not in SUBSCRIPTION_LOGINS or not row.active(now):
        return None
    found = connection.execute(
        "SELECT since, place FROM hub.sign_in_place WHERE device_id = %s AND id = %s AND place IS NOT NULL",
        (row.device_id, row.id),
    ).fetchone()
    return None if found is None else {"since": format_time(found[0]), "place": int(found[1])}


def drop_unseen(connection: Connection, now: datetime) -> int:
    """Remove the sign-ins their device named in no report of the last 15 minutes (`store.TTL`), the job
    `requests.expire`; the number removed. A device that reports again names what it holds."""
    removed = connection.execute(
        "DELETE FROM hub.sign_in_place p USING (SELECT device_id, id FROM hub.sign_in_place WHERE seen_at <= %s"
        " FOR UPDATE SKIP LOCKED) old WHERE p.device_id = old.device_id AND p.id = old.id",
        (now - TTL,),
    )
    return removed.rowcount
