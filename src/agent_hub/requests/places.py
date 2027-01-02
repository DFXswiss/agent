"""The places of the automatic sign-ins of a device (05-runner.md section 11.3, 03-api.md section 6.1, rule E-76).

An automatic sign-in of a subscription, of either agent program, runs a browser of its own on the device, and many at
once used up its memory. Any number may be asked for; how many run, and in which order the others follow, the hub
decides here. The device only reports (`POST /v1/device/sign-in-places`): every sign-in it holds and the memory it
measures as free. `report` keeps that list (`hub.sign_in_place`) and answers for each one whether it may run.

- **The whole list, every time.** A sign-in the report does not name has ended, so giving a place back, a cancelled
  sign-in and a restarted device need no message of their own, and a lost answer is repaired by the next report.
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
`store.end_chain`, `store.fail_device` and `store.expire_due`, then the rows of the places.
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


def _keep(connection: Connection, device: UUID, kinds: dict[UUID, str], rows: dict[UUID, _Row], now: datetime) -> None:
    """`rows` are the device's sign-ins from now on."""
    connection.execute(
        "DELETE FROM hub.sign_in_place WHERE device_id = %s AND id <> ALL(%s::uuid[])", (device, list(rows))
    )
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


def _decided(
    sign_ins: Sequence[SignIn],
    known: dict[UUID, _Row],
    requests: dict[UUID, RequestRow],
    available_mib: int | None,
    now: datetime,
) -> dict[UUID, _Row]:
    """The place of every sign-in that counts (module docstring). One that runs counts as admitted also when the hub
    lost its row; a waiting login whose request is not active any more counts no more."""
    rows: dict[UUID, _Row] = {}
    waiting: list[_Waiting] = []
    for item in sign_ins:
        before, request = known.get(item.id), requests.get(item.id)
        since = request.created_at if request is not None else before.since if before is not None else now
        admitted = before.admitted_at if before is not None else None
        if item.running:
            rows[item.id] = _Row(since, admitted or now, None)
        elif item.kind == REQUEST and request is None:
            continue
        elif admitted is not None:
            rows[item.id] = _Row(since, admitted, None)
        else:
            waiting.append(_Waiting(item, since))
    waiting.sort(key=lambda entry: (entry.item.kind != REQUEST, entry.since, entry.item.id))
    young = sum(1 for row in rows.values() if row.admitted_at is not None and now - row.admitted_at < YOUNG)
    free = admissions(available_mib, running=len(rows), young=young, waiting=len(waiting))
    for index, entry in enumerate(waiting):
        place = index - free + 1
        rows[entry.item.id] = _Row(entry.since, now, None) if place < 1 else _Row(entry.since, None, place)
    return rows


def report(
    connection: Connection, device: UUID, sign_ins: Sequence[SignIn], available_mib: int | None, now: datetime
) -> tuple[list[dict[str, Any]], list[Told]]:
    """Keep the device's sign-ins and decide which may run (module docstring): the answer per sign-in, and what the
    people who wait are told after the commit."""
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (LOCK, str(device)))
    asked = [item.id for item in sign_ins if item.kind == REQUEST and not item.running]
    requests = _requests(connection, device, asked, now)
    known = {
        row[0]: _Row(*row[1:])
        for row in connection.execute(
            "SELECT id, since, admitted_at, place FROM hub.sign_in_place WHERE device_id = %s", (device,)
        )
    }
    rows = _decided(sign_ins, known, requests, available_mib, now)
    expires = {item: row.expires_at for item, row in requests.items()}
    started = {
        item
        for item in requests
        if rows[item].admitted_at == now and (item not in known or known[item].place is not None)
    }
    moved = [
        item
        for item in requests
        if item in started or (rows[item].place is not None and now + TTL - expires[item] >= MOVE)
    ]
    _move(connection, device, moved, now + TTL)
    expires.update(dict.fromkeys(moved, now + TTL))
    _keep(connection, device, {item.id: item.kind for item in sign_ins}, rows, now)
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
