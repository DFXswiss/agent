"""The registered operations sources and their newest results in the hub database (ADR-4755, migration
`20261231121540_ops_sources`).

- `hub.ops_source`: one row per source a platform operator registered (`create`), of the kind `hub_env` (a hub
  environment with its public `origin`) or `live_tests` (the live tests of the platform, no origin). Its report token is
  answered once and only its SHA-256 is kept. A retired source keeps its row (E-66) and its name is free again.
- `hub.ops_report`: the newest result per source and kind. The job `ops.probe` writes the kinds `PROBED`, the report
  route the kinds `REPORTED`. `colour` and `stale_at` are stored: a result is green only from good data. The pass of the
  job turns a row whose `stale_at` has passed grey (`expire`), and the list does the same between two passes
  (`listed`), so no reader gets an old result as good. A replaced result is kept in `hub.row_history`
  (`agent_hub.storage.history`).

`put` answers whether it stored the result. The callers publish every stored one (`announce`), also one that says what
the row said before: its new `measured_at` and `stale_at` reach the open pages by the event, which never ask for them
on a period (E-105)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.jobs import wake
from agent_hub.ops import SOURCES_JOB, told
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.stream.publish import Audience, publish

HUB_ENV, LIVE_TESTS = "hub_env", "live_tests"
KINDS = (HUB_ENV, LIVE_TESTS)
HUB, POSTGRES, TUNNEL, BACKUP = "hub", "postgres", "tunnel", "backup"
PROBED = (HUB, POSTGRES, TUNNEL, BACKUP)
"""The results of a `hub_env` source the job `ops.probe` writes."""
HOST, LOG_ACCESS = "host", "log_access"
REPORTED: Mapping[str, tuple[str, ...]] = {HUB_ENV: (HOST, LOG_ACCESS), LIVE_TESTS: (LIVE_TESTS,)}
"""The kinds of report the token of a source may send, by the kind of the source."""
EXPECTED: Mapping[str, tuple[str, ...]] = {HUB_ENV: (*PROBED, HOST, LOG_ACCESS), LIVE_TESTS: (LIVE_TESTS,)}
"""Every result a source should have, in the order of the page; one without a row is `NOT_REPORTED`."""
GREEN, YELLOW, RED, GREY = "green", "yellow", "red", "grey"
NOT_REPORTED = "not_reported"
"""The state of a result a new source has none of yet: its row exists from the start, grey."""
OUTDATED = "outdated"
"""The state `expire` gives a result whose `stale_at` has passed; `stale` is a status of the backup, a red one."""
STALE_AFTER: Mapping[str, timedelta] = {
    HUB: timedelta(minutes=3),
    POSTGRES: timedelta(minutes=3),
    TUNNEL: timedelta(minutes=3),
    BACKUP: timedelta(minutes=3),
    HOST: timedelta(minutes=3),
    LOG_ACCESS: timedelta(minutes=15),
    LIVE_TESTS: timedelta(hours=26),
}
"""How long a result counts after it was measured: three periods of the probe and of the reports of the host and of the
log access; for the live tests a day and two hours, the slack of the daily backup
(`agent_hub.health.backup.STALE_AFTER_SECONDS`)."""
MAX_LIVE = 20
"""Sources that are not retired at most: a pass of the job reads every environment at the same time."""
MAX_LISTED = 100
"""Sources of one list answer, live ones first, then the newest retired ones; `truncated` names a cut."""
TOKEN_BYTES = 32
MAX_TOKEN_CHARS = 200
FRAME = "platform_ops_sources"
"""The content-free frame of `GET /v1/stream` that says that the list has something new."""


@dataclass(frozen=True)
class Source:
    """A source that is not retired."""

    id: UUID
    kind: str
    origin: str | None


@dataclass(frozen=True)
class Result:
    """One result of a source as it is stored; `kind` is a kind of `EXPECTED`."""

    kind: str
    state: str
    colour: str
    value: Mapping[str, Any]
    measured_at: datetime


def token_digest(token: str) -> bytes:
    """The SHA-256 a report token is stored and compared by."""
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).digest()


def create(connection: Any, kind: str, name: str, origin: str | None, *, user: UUID, now: datetime) -> tuple[UUID, str]:
    """Register a source: `(id, token)`; the token is answered here once and never again. Its expected results begin
    grey. `409 conflict` for a name a live source has, `413 quota_exceeded` above `MAX_LIVE`."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.ops_source'))")
    named, live = connection.execute(
        "SELECT count(*) FILTER (WHERE name = %s), count(*) FROM hub.ops_source WHERE retired_at IS NULL", (name,)
    ).fetchone()
    if named:
        raise HubError("conflict")
    if live >= MAX_LIVE:
        raise HubError("quota_exceeded")
    source, token = UUID(uuid7(int(now.timestamp() * 1000))), secrets.token_urlsafe(TOKEN_BYTES)
    connection.execute(
        "INSERT INTO hub.ops_source (id, kind, name, origin, token_sha256, created_by, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (source, kind, name, origin, token_digest(token), user, now),
    )
    connection.execute(
        "INSERT INTO hub.ops_report (source_id, kind, state, colour, value, changed_at)"
        " SELECT %s, k, %s, %s, '{}'::jsonb, %s FROM unnest(%s::text[]) AS k",
        (source, NOT_REPORTED, GREY, now, list(EXPECTED[kind])),
    )
    return source, token


def retire(connection: Any, source: UUID, now: datetime) -> str | None:
    """End a source now: its kind, None when there is no such live source. Its token is refused from then on; its last
    results stay and turn grey like every other."""
    row = connection.execute(
        "UPDATE hub.ops_source SET retired_at = %s WHERE id = %s AND retired_at IS NULL RETURNING kind", (now, source)
    ).fetchone()
    return None if row is None else str(row[0])


def by_token(connection: Any, token: str) -> Source | None:
    """The live source a report token belongs to, None for every other token. The row is found by the digest and the
    digest compared in constant time."""
    digest = token_digest(token)
    row = connection.execute(
        "SELECT id, kind, origin, token_sha256 FROM hub.ops_source WHERE token_sha256 = %s AND retired_at IS NULL",
        (digest,),
    ).fetchone()
    if row is None or not hmac.compare_digest(bytes(row[3]), digest):
        return None
    return Source(row[0], str(row[1]), row[2])


def environments(connection: Any) -> list[Source]:
    """The live hub environments the job probes, at most `MAX_LIVE`."""
    rows = connection.execute(
        "SELECT id, kind, origin FROM hub.ops_source WHERE kind = 'hub_env' AND retired_at IS NULL"
        " ORDER BY created_at, id LIMIT %s",
        (MAX_LIVE,),
    ).fetchall()
    return [Source(row[0], str(row[1]), row[2]) for row in rows]


PUT = (
    "UPDATE hub.ops_report r SET state = %(state)s, colour = %(colour)s, value = %(value)s,"
    " measured_at = %(measured)s, received_at = %(now)s, stale_at = %(stale)s,"
    " changed_at = CASE WHEN r.state <> %(state)s OR r.colour <> %(colour)s THEN %(now)s ELSE r.changed_at END"
    " FROM hub.ops_source s WHERE r.source_id = %(source)s AND r.kind = %(kind)s"
    " AND s.id = r.source_id AND s.retired_at IS NULL"
    " AND (r.measured_at IS NULL OR r.measured_at <= %(measured)s)"
)
"""One row by its key, only of a live source and never by an older measurement."""


def put(connection: Any, source: UUID, result: Result, now: datetime) -> bool:
    """Store a result: whether it was stored, which it is not when the source was retired or a newer measurement is
    there. One whose `stale_at` has already passed is stored grey (`OUTDATED`)."""
    stale = min(result.measured_at, now) + STALE_AFTER[result.kind]
    fresh = now < stale
    found = connection.execute(
        PUT,
        {
            "source": source,
            "kind": result.kind,
            "state": result.state if fresh else OUTDATED,
            "colour": result.colour if fresh else GREY,
            "value": Jsonb(dict(result.value)),
            "measured": result.measured_at,
            "now": now,
            "stale": stale,
        },
    )
    return int(found.rowcount) == 1


def expire(connection: Any, now: datetime) -> int:
    """Turn every result whose `stale_at` has passed grey, also the last ones of a retired source; how many."""
    found = connection.execute(
        "UPDATE hub.ops_report SET state = %(outdated)s, colour = 'grey', changed_at = %(now)s"
        " WHERE stale_at <= %(now)s AND state <> %(outdated)s",
        {"outdated": OUTDATED, "now": now},
    )
    return int(found.rowcount)


LISTED = (
    "SELECT s.id, s.kind, s.name, s.origin, s.created_at, s.retired_at,"
    " ARRAY(SELECT jsonb_build_object('kind', r.kind, 'state', r.state, 'colour', r.colour, 'value', r.value)"
    " FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.measured_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.stale_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.changed_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind)"
    " FROM hub.ops_source s ORDER BY s.retired_at DESC NULLS FIRST, s.name, s.id LIMIT %s"
)
"""The sources and their stored rows in one statement, each source's results by the prefix of their primary key."""


def _item(row: Mapping[str, Any], now: datetime, measured: Any, stale: Any, changed: datetime) -> dict[str, Any]:
    shown: dict[str, Any] = {}
    if stale is not None and stale <= now:
        shown = {"state": OUTDATED, "colour": GREY}
    elif stale is not None and stale - STALE_AFTER[row["kind"]] > now:  # it counts from the future (`put`)
        shown = {"colour": GREY}
    return {
        **row,
        **shown,
        "measured_at": None if measured is None else format_time(measured),
        "stale_at": None if stale is None else format_time(stale),
        "changed_at": format_time(changed),
    }


def listed(connection: Any, now: datetime) -> dict[str, Any]:
    """`{sources, truncated}`: the sources, live ones first, each with its stored results in the order of `EXPECTED`;
    never a token or its digest. A result whose `stale_at` has passed at `now` is answered `OUTDATED` and grey, also
    while its row waits for `expire`; its `changed_at` stays the stored one. One that counts from the future, as after
    the hub's clock was set back, is grey as well: it says nothing about now."""
    rows = connection.execute(LISTED, (MAX_LISTED + 1,)).fetchall()
    sources = []
    for source, kind, name, origin, created, retired, results, measured, stale, changed in rows[:MAX_LISTED]:
        items = [_item(row, now, *times) for row, *times in zip(results, measured, stale, changed, strict=True)]
        sources.append(
            {
                "id": str(source),
                "kind": kind,
                "name": name,
                "origin": origin,
                "created_at": format_time(created),
                "retired_at": None if retired is None else format_time(retired),
                "items": sorted(items, key=lambda item: EXPECTED[kind].index(item["kind"])),
            }
        )
    return {"sources": sources, "truncated": len(rows) > MAX_LISTED}


def readers(connection: Any) -> list[UUID]:
    """Everybody who may read the list: the platform admins, as the route checks them (`platform.fleet.ADMIN_ROLES`)."""
    rows = connection.execute(
        "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL ORDER BY user_id",
        (list(ADMIN_ROLES),),
    ).fetchall()
    return [row[0] for row in rows]


def announce(users: Iterable[UUID] | None, *sources: UUID) -> None:
    """Tell the open pages of these people to read the list again (after the commit); the frame names nothing. None says
    that nothing was stored: nobody is told and no job is woken. The line of a source on the operations page follows
    from the same rows, so its job is woken with them for the changed `sources` (ADR-4753), also without anybody to
    tell: what its timed pass finds first counts as a lost wake (`agent_hub.ops.watch`)."""
    if users is None:
        return
    for user in users:
        publish(Audience("user", user), FRAME, {})
    told.about(SOURCES_JOB, *sources)
    wake(SOURCES_JOB)
