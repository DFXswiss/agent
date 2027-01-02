"""The places of the automatic sign-ins of a device (05-runner.md section 11.3, 03-api.md section 6.1, rule E-76).

Only a runner of a release before rule E-110 asks for places: since then a login runs in an ordinary work VM and takes
its room from the queue of the work VMs (ADR-538 section 2a). Without a report there is no row, no request waits here
and no expiry moves. The route, this module and its table go with the login container.

An automatic sign-in of a subscription, of either agent program, runs a browser of its own on the device, and many at
once used up its memory. Any number may be asked for; how many run, and in which order the others follow, the hub
decides here. The device only reports (`POST /v1/device/sign-in-places`): every sign-in it holds and the memory it
measures as free. `report` keeps that list (`hub.sign_in_place`) and answers for each one whether it may run.

- **The whole list, every time.** A sign-in the report does not name has ended, so giving a place back, a cancelled
  sign-in and a restarted device need no message of their own, and a lost answer is repaired by the next report: one
  it names as not running never started, so it is decided again and its memory counts anew.
- **In parts** (`Part`). One report names at most `MOST` sign-ins; a longer list comes in several, the logins a person
  asked for first and then by ID. A part is the whole list of its own range only, and what it does not cover stays as
  its own report left it. Places and memory are counted over the whole list every time; a part admits only its own.
- **Order.** A sign-in a person asked for (`REQUEST`) comes before a renewal of the device's own (`RENEWAL`); among
  equals the older one. A request is as old as the request itself, so it keeps its place when the rows are lost.
- **Memory.** A sign-in is admitted while `COST_MIB` are free for it and, when others run, `RESERVE_MIB` beside it. One
  admitted less than `YOUNG` ago counts with its whole cost, because the measurement does not show it yet. A device
  that cannot measure runs one at a time. So no fixed number of places exists.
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


@dataclass(frozen=True)
class Part:
    """The range of the device's list one report covers: what follows `after` (kind and ID, None: from the start) up to
    the last sign-in it names when `more` follow, else up to the end."""

    after: tuple[str, UUID] | None = None
    more: bool = False


WHOLE = Part()


@dataclass(frozen=True)
class Told:
    """The browsers of `user` hear that the place of a request changed; `place` 0: it waits no more."""

    user: UUID
    request: UUID
    place: int
    seq: int
    """The newest response of the request, 0 before the first: the change is no response."""


@dataclass(frozen=True)
class _Row:
    since: datetime
    admitted_at: datetime | None
    place: int | None


@dataclass(frozen=True)
class _Waiting:
    item: SignIn
    since: datetime


@dataclass(frozen=True)
class _Others:
    """The sign-ins of the parts of the list a report does not cover."""

    running: int
    young: int
    waiting: int
    ahead: dict[UUID, int]
    """How many of them wait before each waiting one of this report."""


def _position(item: SignIn) -> tuple[bool, UUID]:
    """Where a sign-in stands in the device's list."""
    return item.kind != REQUEST, item.id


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


_RANGE = (
    "((%(after)s::uuid IS NULL OR (kind <> 'request', id) > (%(after_kind)s::text <> 'request', %(after)s::uuid))"
    " AND (%(until)s::uuid IS NULL OR (kind <> 'request', id) <= (%(until_kind)s::text <> 'request', %(until)s::uuid)))"
)
"""The rows of `hub.sign_in_place` a report covers (`_range`). What lies outside is found by this alone, never by a
comparison of every row with every name."""


def _range(part: Part, sign_ins: Sequence[SignIn]) -> dict[str, Any]:
    """The parameters of `_RANGE`."""
    after_kind, after = part.after or (None, None)
    last = max(sign_ins, key=_position) if part.more else None
    until_kind, until = (None, None) if last is None else (last.kind, last.id)
    return {"after_kind": after_kind, "after": after, "until_kind": until_kind, "until": until}


def _drop(connection: Connection, device: UUID, covered: dict[str, Any], names: Sequence[UUID]) -> None:
    """Forget the device's sign-ins of the range that are not among `names`."""
    connection.execute(
        f"DELETE FROM hub.sign_in_place WHERE device_id = %(device)s AND {_RANGE} AND id <> ALL(%(names)s::uuid[])",
        {**covered, "device": device, "names": list(names)},
    )


def _keep(connection: Connection, device: UUID, kinds: dict[UUID, str], rows: dict[UUID, _Row], now: datetime) -> None:
    """Store what was decided for the sign-ins of this report."""
    connection.execute(
        "INSERT INTO hub.sign_in_place (device_id, id, kind, since, admitted_at, place, seen_at)"
        " SELECT %(device)s, n.id, n.kind, n.since, n.admitted_at, n.place, %(now)s"
        " FROM unnest(%(ids)s::uuid[], %(kinds)s::text[], %(since)s::timestamptz[], %(admitted)s::timestamptz[],"
        " %(places)s::integer[]) AS n (id, kind, since, admitted_at, place)"
        " ON CONFLICT (device_id, id) DO UPDATE SET admitted_at = EXCLUDED.admitted_at, place = EXCLUDED.place,"
        " seen_at = EXCLUDED.seen_at",
        {
            "device": device,
            "now": now,
            "ids": list(rows),
            "kinds": [kinds[item] for item in rows],
            "since": [row.since for row in rows.values()],
            "admitted": [row.admitted_at for row in rows.values()],
            "places": [row.place for row in rows.values()],
        },
    )


def _others(
    connection: Connection, device: UUID, covered: dict[str, Any], waiting: Sequence[_Waiting], now: datetime
) -> _Others:
    """The device's sign-ins of the other parts of its list, as their own last report left them. One admitted in that
    report (`seen_at`) is not known to run yet, so its memory counts however long ago that was."""
    found = connection.execute(
        "SELECT count(*) FILTER (WHERE place IS NULL), count(*) FILTER (WHERE place IS NULL"
        " AND (admitted_at > %(young)s OR admitted_at >= seen_at)), count(*) FILTER (WHERE place IS NOT NULL)"
        f" FROM hub.sign_in_place WHERE device_id = %(device)s AND NOT {_RANGE}",
        {**covered, "young": now - YOUNG, "device": device},
    ).fetchone()
    running, young, queued = (0, 0, 0) if found is None else found
    if not queued or not waiting:
        return _Others(running, young, queued, {})
    ahead = connection.execute(
        "SELECT id, ahead FROM (SELECT id, here, count(*) FILTER (WHERE NOT here) OVER (ORDER BY renewal, since, id)"
        " AS ahead FROM (SELECT kind <> 'request' AS renewal, since, id, false AS here FROM hub.sign_in_place"
        f" WHERE device_id = %(device)s AND place IS NOT NULL AND NOT {_RANGE}"
        " UNION ALL SELECT n.renewal, n.since, n.id, true FROM unnest(%(renewal)s::boolean[], %(since)s::timestamptz[],"
        " %(ids)s::uuid[]) AS n (renewal, since, id)) AS queue) AS ranked WHERE here",
        {
            **covered,
            "device": device,
            "renewal": [entry.item.kind != REQUEST for entry in waiting],
            "since": [entry.since for entry in waiting],
            "ids": [entry.item.id for entry in waiting],
        },
    )
    return _Others(running, young, queued, {row[0]: int(row[1]) for row in ahead})


def report(
    connection: Connection,
    device: UUID,
    sign_ins: Sequence[SignIn],
    available_mib: int | None,
    now: datetime,
    *,
    part: Part = WHOLE,
) -> tuple[list[dict[str, Any]], list[Told]]:
    """Keep the sign-ins of this part of the device's list and decide which of them may run (module docstring): the
    answer per sign-in, and what the people who wait are told after the commit."""
    if part.more and not sign_ins:
        return [], []  # it covers nothing
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (LOCK, str(device)))
    asked = [item.id for item in sign_ins if item.kind == REQUEST and not item.running]
    requests = _requests(connection, device, asked, now)
    # a waiting login whose request is not active any more counts no more
    held = [item for item in sign_ins if item.running or item.kind != REQUEST or item.id in requests]
    names = [item.id for item in held]
    covered = _range(part, sign_ins)
    _drop(connection, device, covered, names)
    known = {
        row[0]: _Row(*row[1:])
        for row in connection.execute(
            "SELECT id, since, admitted_at, place FROM hub.sign_in_place WHERE device_id = %s AND id = ANY(%s::uuid[])",
            (device, names),
        )
    }
    rows: dict[UUID, _Row] = {}
    waiting: list[_Waiting] = []
    for item in held:
        before, request = known.get(item.id), requests.get(item.id)
        since = request.created_at if request is not None else before.since if before is not None else now
        if item.running:  # admitted, also when the hub lost its row
            rows[item.id] = _Row(since, (before.admitted_at if before is not None else None) or now, None)
        else:  # also one admitted before whose device never heard of it
            waiting.append(_Waiting(item, since))
    waiting.sort(key=lambda entry: (entry.item.kind != REQUEST, entry.since, entry.item.id))
    others = _Others(0, 0, 0, {}) if part == WHOLE else _others(connection, device, covered, waiting, now)
    young = sum(1 for row in rows.values() if row.admitted_at is not None and now - row.admitted_at < YOUNG)
    free = admissions(
        available_mib,
        running=len(rows) + others.running,
        young=young + others.young,
        waiting=len(waiting) + others.waiting,
    )
    for index, entry in enumerate(waiting):
        place = index + others.ahead.get(entry.item.id, 0) - free + 1
        rows[entry.item.id] = _Row(entry.since, now, None) if place < 1 else _Row(entry.since, None, place)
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
        }
        for item, row in rows.items()
    ]
    changed = [item for item in requests if rows[item].place != (known[item].place if item in known else None)]
    newest = _newest(connection, changed) if changed else {}
    told = [Told(requests[item].user_id, item, rows[item].place or 0, newest.get(item, 0)) for item in changed]
    return answers, told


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
