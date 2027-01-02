"""The registered operations sources and their newest results in the hub database (ADR-4755, migrations
`20261231121540_ops_sources` and `20270101104500_ops_source_registration`).

- `hub.ops_source`: one row per source a platform operator registered (`create`), of the kind `hub_env` (a hub
  environment with its public `origin`) or `live_tests` (the live tests of the platform, no origin). Its report token is
  answered once and only its SHA-256 is kept. A retired source keeps its row (E-66) and its name is free again.
  What it is expected to report follows from the row alone: a `hub_env` without a `log_store` has no result
  `log_access` (`reported`), and a run of live tests counts by their `interval_seconds` (`stale_after`).
- `hub.ops_report`: the newest result per source and kind. The job `ops.probe` writes the kinds `PROBED`, the report
  route the kinds `REPORTED`. `colour` and `stale_at` are stored: a result is green only from good data. The pass of the
  job turns a row whose `stale_at` has passed grey (`expire`), and the list does the same between two passes
  (`listed`), so no reader gets an old result as good; nor one that arrived in what is the future since the clock was
  set back (`_item`): the first pass that finds such a result stores its end (`withdraw`), so it does not count again
  once the clock has caught up. A replaced result is kept in `hub.row_history` (`agent_hub.storage.history`), with the
  failed tests of a run, which stand in its `value`; the passed ones have the column `passed_tests`, whose replaced
  value is not kept.

`put` answers whether it stored the result. The callers publish every stored one (`announce`), also one that says what
the row said before: its new `measured_at` and `stale_at` reach the open pages by the event, which never ask for them
on a period (E-105)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.jobs import wake
from agent_hub.ops import SOURCES_JOB
from agent_hub.ops.store import AHEAD_SECONDS, ahead
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.stream.publish import Audience, publish

HUB_ENV, LIVE_TESTS = "hub_env", "live_tests"
KINDS = (HUB_ENV, LIVE_TESTS)
HUB, POSTGRES, TUNNEL, BACKUP = "hub", "postgres", "tunnel", "backup"
PROBED = (HUB, POSTGRES, TUNNEL, BACKUP)
"""The results of a `hub_env` source the job `ops.probe` writes."""
HOST, LOG_ACCESS = "host", "log_access"
REPORTED: Mapping[str, tuple[str, ...]] = {HUB_ENV: (HOST, LOG_ACCESS), LIVE_TESTS: (LIVE_TESTS,)}
"""The kinds of report the token of a source may send, by the kind of the source (`reported`)."""
EXPECTED: Mapping[str, tuple[str, ...]] = {HUB_ENV: (*PROBED, HOST, LOG_ACCESS), LIVE_TESTS: (LIVE_TESTS,)}
"""Every result a source of a kind can have, in the order of the page (`expected`)."""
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
log access; for the live tests at most a day and two hours, the slack of the daily backup
(`agent_hub.health.backup.STALE_AFTER_SECONDS`), and three of their intervals where that is less (`stale_after`)."""
INTERVALS = 3
"""Intervals of the live tests after which a missing run is seen."""
MIN_INTERVAL, DAY = 60, 86_400
"""The bounds of the interval of live tests in seconds; a day is the one of a source registered without it."""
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
    log_store: bool | None = None
    interval_seconds: int | None = None


@dataclass(frozen=True)
class Result:
    """One result of a source as it is stored; `kind` is a kind of `EXPECTED`. `passed_tests` are the single tests of a
    run that passed, None where its report named no single test."""

    kind: str
    state: str
    colour: str
    value: Mapping[str, Any]
    measured_at: datetime
    passed_tests: Sequence[Mapping[str, Any]] | None = None


def expected(kind: str, log_store: bool | None) -> tuple[str, ...]:
    """Every result a source should have, in the order of the page. An environment registered without a log store has no
    `log_access`: nothing is measured there, so nothing is shown."""
    return tuple(item for item in EXPECTED[kind] if item != LOG_ACCESS or log_store is not False)


def reported(source: Source) -> tuple[str, ...]:
    """The kinds of report the token of this source may send."""
    return tuple(item for item in REPORTED[source.kind] if item in expected(source.kind, source.log_store))


def stale_after(kind: str, interval_seconds: int | None) -> timedelta:
    """How long a result of `kind` counts; `interval_seconds` is the interval of the live tests, None for a day."""
    if kind != LIVE_TESTS or interval_seconds is None:
        return STALE_AFTER[kind]
    return min(INTERVALS * timedelta(seconds=interval_seconds), STALE_AFTER[kind])


def token_digest(token: str) -> bytes:
    """The SHA-256 a report token is stored and compared by."""
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).digest()


def create(
    connection: Any,
    kind: str,
    name: str,
    origin: str | None,
    *,
    log_store: bool | None,
    interval_seconds: int | None,
    user: UUID,
    now: datetime,
) -> tuple[UUID, str]:
    """Register a source: `(id, token)`; the token is answered here once and never again. Its `expected` results begin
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
        "INSERT INTO hub.ops_source"
        " (id, kind, name, origin, log_store, interval_seconds, token_sha256, created_by, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (source, kind, name, origin, log_store, interval_seconds, token_digest(token), user, now),
    )
    connection.execute(
        "INSERT INTO hub.ops_report (source_id, kind, state, colour, value, changed_at)"
        " SELECT %s, k, %s, %s, '{}'::jsonb, %s FROM unnest(%s::text[]) AS k",
        (source, NOT_REPORTED, GREY, now, list(expected(kind, log_store))),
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
        "SELECT id, kind, origin, token_sha256, log_store, interval_seconds FROM hub.ops_source"
        " WHERE token_sha256 = %s AND retired_at IS NULL",
        (digest,),
    ).fetchone()
    if row is None or not hmac.compare_digest(bytes(row[3]), digest):
        return None
    return Source(row[0], str(row[1]), row[2], log_store=row[4], interval_seconds=row[5])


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
    " passed_tests = %(passed)s, measured_at = %(measured)s, received_at = %(now)s, stale_at = %(stale)s,"
    " changed_at = CASE WHEN r.state <> %(state)s OR r.colour <> %(colour)s"
    " OR (r.state <> 'outdated' AND (r.stale_at <= %(now)s OR r.received_at > %(ahead)s))"
    " THEN %(now)s ELSE r.changed_at END"
    " FROM hub.ops_source s WHERE r.source_id = %(source)s AND r.kind = %(kind)s"
    " AND s.id = r.source_id AND s.retired_at IS NULL"
    " AND (r.measured_at IS NULL OR r.measured_at <= %(measured)s)"
)
"""One row by its key, only of a live source and never by an older measurement. A result that had ended was shown grey,
also while its row waited for `expire`, and so was one that arrived in what is the future since the clock was set back
(`_item`): the next one is a change whatever it says."""


def put(connection: Any, source: UUID, result: Result, now: datetime, *, interval_seconds: int | None = None) -> bool:
    """Store a result: whether it was stored, which it is not when the source was retired or a newer measurement is
    there. One whose `stale_at` has already passed is stored grey (`OUTDATED`). `interval_seconds` is the source's."""
    stale = min(result.measured_at, now) + stale_after(result.kind, interval_seconds)
    fresh = now < stale
    found = connection.execute(
        PUT,
        {
            "source": source,
            "kind": result.kind,
            "state": result.state if fresh else OUTDATED,
            "colour": result.colour if fresh else GREY,
            "value": Jsonb(dict(result.value)),
            "passed": None if result.passed_tests is None else Jsonb(list(result.passed_tests)),
            "measured": result.measured_at,
            "now": now,
            "ahead": now + timedelta(seconds=AHEAD_SECONDS),
            "stale": stale,
        },
    )
    return int(found.rowcount) == 1


EXPIRE = (
    "UPDATE hub.ops_report SET state = %(outdated)s, colour = 'grey', changed_at = %(now)s"
    " WHERE stale_at <= %(now)s AND state <> %(outdated)s"
)


def expire(connection: Any, now: datetime) -> int:
    """Turn every result whose `stale_at` has passed grey, also the last ones of a retired source; how many."""
    return int(connection.execute(EXPIRE, {"outdated": OUTDATED, "now": now}).rowcount)


WITHDRAW = (
    "UPDATE hub.ops_report SET state = %(outdated)s, colour = 'grey', changed_at = %(now)s,"
    " stale_at = least(stale_at, %(now)s) WHERE received_at > %(ahead)s AND state <> %(outdated)s"
)


def withdraw(connection: Any, now: datetime) -> int:
    """End every result that arrived at a time that is now in the future, as the list answers it (`_item`); how many.
    The end is stored, so the result stays grey once the clock has caught up: only a new one counts again."""
    ahead_of = now + timedelta(seconds=AHEAD_SECONDS)
    return int(connection.execute(WITHDRAW, {"outdated": OUTDATED, "now": now, "ahead": ahead_of}).rowcount)


LISTED = (
    "SELECT s.id, s.kind, s.name, s.origin, s.log_store, s.interval_seconds, s.created_at, s.retired_at,"
    " ARRAY(SELECT jsonb_build_object('kind', r.kind, 'state', r.state, 'colour', r.colour, 'value', CASE WHEN"
    " s.retired_at IS NOT NULL OR r.passed_tests IS NULL THEN r.value"
    " ELSE r.value || jsonb_build_object('passed_tests', r.passed_tests) END)"
    " FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.measured_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.stale_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.changed_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind),"
    " ARRAY(SELECT r.received_at FROM hub.ops_report r WHERE r.source_id = s.id ORDER BY r.kind)"
    " FROM hub.ops_source s ORDER BY s.retired_at DESC NULLS FIRST, s.name, s.id LIMIT %s"
)
"""The sources and their stored rows in one statement, each source's results by the prefix of their primary key. A
retired source comes without its passed tests, so only the live ones, at most `MAX_LIVE`, add to the answer's size."""


def _item(row: Mapping[str, Any], now: datetime, times: Sequence[Any]) -> dict[str, Any]:
    """A stored result as it is answered at `now`; `times` are those of `LISTED`. One that arrived at a time that is now
    in the future has ended now: the clock was set back since, so nobody knows how old it is, whatever its reporter says
    (`agent_hub.ops.store.ahead`, 08-monitoring.md section 8.3). That is its change too, until a pass has stored it
    (`withdraw`)."""
    measured, stale, changed, received = times
    if ahead(received, now):
        stale = min(stale, now)
        changed = min(changed, now) if row["state"] == OUTDATED else stale
    ended = {"state": OUTDATED, "colour": GREY} if stale is not None and stale <= now else {}
    return {
        **row,
        **ended,
        "measured_at": None if measured is None else format_time(measured),
        "stale_at": None if stale is None else format_time(stale),
        "changed_at": format_time(changed),
    }


def listed(connection: Any, now: datetime, *, arrivals: bool = False) -> dict[str, Any]:
    """`{as_of, sources, truncated}`: `now`, so that a reader counts to a `stale_at` whatever its own clock says; the
    sources, live ones first, each with its stored results in the order of `EXPECTED`; never a token or its digest. A
    result whose `stale_at` has passed at `now` is answered `OUTDATED` and grey, also while its row waits for `expire`;
    its `changed_at` is the stored one until that pass. One that arrived in the future of `now` is answered so as well,
    ended and changed at `now` until a pass stores that end (`withdraw`). `arrivals` adds to each result when it
    arrived (`received_at`, a time or None), which the route does not answer."""
    rows = connection.execute(LISTED, (MAX_LISTED + 1,)).fetchall()
    sources = []
    for source, kind, name, origin, log_store, interval, created, retired, results, *times_of in rows[:MAX_LISTED]:
        items = [_item(row, now, times) for row, *times in zip(results, *times_of, strict=True)]
        if arrivals:
            items = [{**item, "received_at": at} for item, at in zip(items, times_of[-1], strict=True)]
        sources.append(
            {
                "id": str(source),
                "kind": kind,
                "name": name,
                "origin": origin,
                "log_store": log_store,
                "interval_seconds": interval,
                "created_at": format_time(created),
                "retired_at": None if retired is None else format_time(retired),
                "items": sorted(items, key=lambda item: EXPECTED[kind].index(item["kind"])),
            }
        )
    return {"as_of": format_time(now), "sources": sources, "truncated": len(rows) > MAX_LISTED}


def readers(connection: Any) -> list[UUID]:
    """Everybody who may read the list: the platform admins, as the route checks them (`platform.fleet.ADMIN_ROLES`)."""
    rows = connection.execute(
        "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL ORDER BY user_id",
        (list(ADMIN_ROLES),),
    ).fetchall()
    return [row[0] for row in rows]


def tell(users: Iterable[UUID]) -> None:
    """Tell the open pages of these people to read the list again (after the commit); the frame names nothing."""
    for user in users:
        publish(Audience("user", user), FRAME, {})


def announce(users: Iterable[UUID] | None) -> None:
    """`tell` these people what was stored, after the commit. None says that nothing was stored: nobody is told and no
    job is woken. The line of a source on the operations page follows from the same rows, so its job is woken with them
    (ADR-4753), also without anybody to tell: what its timed pass finds first counts as a lost wake
    (`agent_hub.ops.watch`)."""
    if users is None:
        return
    tell(users)
    wake(SOURCES_JOB)
