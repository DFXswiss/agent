"""What a `401` of the usage endpoint already led to, per version of a login (05-runner.md section 10.6a;
`runner.login_refusal`, one row per record ID; for both programs, a person's and an organization's records alike).

After a `401` a login is renewed once, and only a `401` for the renewed login settles that it is refused
(`quota.renewal`, step 5a). Both marks belong to one version of the record, never to the record: a login that replaced
the renewed or the refused one gets its own renewal.

- `renewed`: the version a renewal after a `401` writes, and when it was made. It is noted right after the pending
  renewal was stored and before it is written (`note_renewed`), so it holds when the hub takes the write later and
  through a restart. Not in the transaction of that row, the only copy of the new login: a note that fails would take
  the login with it, while a missing note costs one more renewal after the next `401`. It moves with the row when the
  row is merged into a newer version (`moved`), and goes when another login won (`dropped`).
- `refused`: the version whose `401` settled, and when. A `403` for the same version keeps its need, one for another
  version withdraws it.
- Both hold for `renewal.REFUSED_AGAIN_S`: until then the login is read on in every round, but not renewed again,
  whatever reads it (a restart, the end of the platform's own login); a `401` after that renews it once more. So a login
  first read again days after its renewal, because another device measured it meanwhile, is not called refused for a day
  without a try.
- `failed`: the version the platform's last own login failed for, its blocker and when it may be tried again
  (`quota.own_logins`), with when it ended (`failed_at`) and how many failed in a row (`failures`). It is no mark of a
  reading: it ends only once the endpoint took another login of the record that needs none (`settled`, `proven`). Which
  login a version holds is told by the hash of its tokens (`hash_of`), so neither another name of the record nor a
  renewal the platform made of the same login (`renewed_login`) counts as another one. When the login starts, the row
  already says that no other one follows (`own_login_begins`); only the outcome of the login takes that back. So
  whatever is lost between a check for humans and its write, a restart never starts a login after it.
- `worked`: the version the last own login started for when it worked, until the endpoint takes its token: a refusal of
  that token is the failure of that login, also after a restart.
- `former`: `failed` or `worked` is of a login signed before the present generation of the record began
  (`credentials.cache.Known.ended`), so another one was stored in its place, whatever its version by now, and nothing
  of the former holds. Where the cache learnt of no new generation, only a login the endpoint took tells it.

A settled reading of a version ends the marks up to that version (`settled`): windows, a `403` of a version that no
`401` refused, and a record of the second program without a token or an account
(`program_quota.ProgramQuotaPoller.poll`) end both; a refusal that stands (a settled `401`, a `403` of the refused
version) ends `renewed` and sets `refused`. A document without windows settles nothing. The mark of a renewal that still
waits for its write names a later version and stays: a late answer for the login it replaces says nothing about it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection, Error

from agent_runner.credentials.subscriptions import Login, Subscription
from agent_runner.orgs.db import session as store_session

TOKENS = ("token", "refresh_token", "expires_at")
"""What a login or a renewal writes and no other change of a record does."""


def hash_of(body: Mapping[str, Any]) -> str:
    """Which login an opened body holds: the hash of its tokens, from which none can be read."""
    return hashlib.sha256(json.dumps([body.get(name) for name in TOKENS]).encode()).hexdigest()


def _pause() -> float:
    """How long a refused login is not renewed again."""
    from agent_runner.quota.renewal import REFUSED_AGAIN_S  # noqa: PLC0415 - it imports this module

    return REFUSED_AGAIN_S


@dataclass(frozen=True)
class Known:
    """The row of one record; empty without one."""

    renewed: int | None = None
    renewed_at: float = float("inf")
    """Infinite for a mark without a time (an older release noted it): it holds until a reading settles."""
    refused: int | None = None
    refused_at: float = float("-inf")
    failed: tuple[int, str, float] | None = None
    """(version, blocker, when the platform's own login may be tried again)."""
    failed_at: float | None = None
    """When that login ended; None for a row of an older release."""
    failures: int | None = None
    """The own logins that failed in a row; None for a row of an older release."""
    worked: int | None = None
    """The version the last own login started for when it worked, until the endpoint takes its token."""
    tokens: str | None = None
    """`hash_of` the login `failed` or `worked` is of; None for a row of an older release."""
    former: bool = False
    """What is kept of the own logins is of a login in whose place another one was stored (module docstring)."""

    def settles(self, version: int, now: float) -> bool:
        """A `401` for `version` says that the login is refused: it is the renewed one, or it was refused already."""
        marks = ((self.renewed, self.renewed_at), (self.refused, self.refused_at))
        return any(version == marked and now - at < _pause() for marked, at in marks)


async def known(context: Any, record_id: str) -> Known:
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT r.renewed_version, r.renewed_at, r.refused_version, r.refused_at, r.failed_version,"
            " r.failed_blocker, r.retry_at, r.failed_at, r.login_failures, r.worked_version, r.login_hash, r.login_ts,"
            " g.began FROM runner.login_refusal r LEFT JOIN runner.subscription_generation g ON g.id = r.id"
            " WHERE r.id = %s",
            (record_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return Known()
    return Known(
        renewed=row[0],
        renewed_at=float("inf") if row[1] is None else row[1].timestamp(),
        refused=row[2],
        refused_at=float("-inf") if row[3] is None else row[3].timestamp(),
        failed=None if row[4] is None else (row[4], row[5], row[6].timestamp()),
        failed_at=None if row[7] is None else row[7].timestamp(),
        failures=row[8],
        worked=row[9],
        tokens=row[10],
        former=None not in (row[11], row[12]) and row[11] < row[12],  # one fixed form of time
    )


async def note_renewed(context: Any, record_id: str, version: int, now: float) -> None:
    """The renewal after a `401` writes `version`."""
    async with store_session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.login_refusal (id, renewed_version, renewed_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET renewed_version = EXCLUDED.renewed_version,"
            " renewed_at = EXCLUDED.renewed_at",
            (record_id, version, datetime.fromtimestamp(now, UTC)),
        )


async def moved(conn: AsyncConnection[Any], record_id: str, version: int, to: int) -> None:
    """The renewal that was to write `version` writes `to` instead (merged into a newer version of the record)."""
    await conn.execute(
        "UPDATE runner.login_refusal SET renewed_version = %s WHERE id = %s AND renewed_version = %s",
        (to, record_id, version),
    )


async def dropped(conn: AsyncConnection[Any], record_id: str, version: int) -> None:
    """The renewal that was to write `version` was given up: another login holds that version."""
    await conn.execute(
        "UPDATE runner.login_refusal SET renewed_version = NULL, renewed_at = NULL"
        " WHERE id = %s AND renewed_version = %s",
        (record_id, version),
    )


@dataclass(frozen=True)
class Held:
    """The login a record held when the platform's own login of it started."""

    id: str
    version: int
    signed: str | None
    """The time its sealed record was signed at."""
    tokens: str | None
    """`hash_of` it; None for a record that did not open."""


def held(item: Subscription, tokens: str | None) -> Held:
    signed = (item.record.get("header") or {}).get("ts")
    return Held(item.id, item.version, signed if isinstance(signed, str) else None, tokens)


@dataclass(frozen=True)
class Failure:
    """A failed own login of the platform."""

    blocker: str
    retry_at: float
    """When the next one may start."""
    at: float
    """When it ended."""
    count: int
    """The own logins of the record that failed in a row, with this one."""


_ATTEMPT = (
    "INSERT INTO runner.login_refusal AS r (id, login_ts, login_hash, login_failures, failed_version, failed_blocker,"
    " retry_at, failed_at, worked_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET"
    " login_ts = EXCLUDED.login_ts, login_hash = COALESCE(EXCLUDED.login_hash,"
    " CASE WHEN r.login_ts = EXCLUDED.login_ts THEN r.login_hash END), login_failures = EXCLUDED.login_failures,"
    " failed_version = EXCLUDED.failed_version, failed_blocker = EXCLUDED.failed_blocker,"
    " retry_at = EXCLUDED.retry_at, failed_at = EXCLUDED.failed_at, worked_version = EXCLUDED.worked_version"
)
"""What is kept of the last own login of a record, whole: it replaces what the one before it left. Who ends a login
without its outcome does not know its hash, which was kept at its start."""


async def _keep(context: Any, login: Held, failure: Failure) -> None:
    times = datetime.fromtimestamp(failure.retry_at, UTC), datetime.fromtimestamp(failure.at, UTC)
    of = login.id, login.signed, login.tokens
    async with store_session(context.pool) as conn:
        await conn.execute(_ATTEMPT, (*of, failure.count, login.version, failure.blocker, *times, None))


async def own_login_failed(context: Any, login: Held, failure: Failure) -> None:
    """The platform's own login of the record that held `login` failed (`Known.failed`)."""
    await _keep(context, login, failure)


async def own_login_begins(context: Any, login: Held, failure: Failure) -> None:
    """The platform's own login of the record that holds `login` starts: until its outcome is written it counts as
    `failure`, after which no other one follows."""
    await _keep(context, login, failure)


async def checks(context: Any) -> int:
    """The records on this device whose own login ended at a check for humans and that no person logged in since. The
    rows of records that are gone stay in the table and do not count."""
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM runner.login_refusal r WHERE r.failed_blocker = 'human_check'"
            " AND (EXISTS (SELECT 1 FROM runner.subscription_cache s WHERE s.id = r.id)"
            " OR EXISTS (SELECT 1 FROM runner.credential_cache c WHERE c.record->'header'->>'id' = r.id::text))"
        )
        row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def own_login_worked(context: Any, login: Held, failures: int) -> None:
    """The platform logged the record that held `login` in (`Known.worked`). The `failures` in a row before it count on
    until the endpoint takes the new token."""
    of = login.id, login.signed, login.tokens
    async with store_session(context.pool) as conn:
        await conn.execute(_ATTEMPT, (*of, failures, None, None, None, None, login.version))


async def renewed_login(conn: AsyncConnection[Any], record_id: str, before: str, after: str) -> None:
    """The platform renewed the tokens `before` (`hash_of`) to `after`: that is the same login, and no person made it.
    In the transaction that stores the renewal. What fails here never takes the only copy of the new tokens with it: a
    stop that then ends with the next reading is the smaller loss."""
    with contextlib.suppress(Error):
        async with conn.transaction():
            await conn.execute(
                "UPDATE runner.login_refusal SET login_hash = %s WHERE id = %s AND login_hash = %s",
                (after, record_id, before),
            )


async def adopt(context: Any, login: Held) -> None:
    """The row of an older release names no login: it is of the one the record holds now."""
    async with store_session(context.pool) as conn:
        await conn.execute(
            "UPDATE runner.login_refusal SET login_ts = %s, login_hash = %s WHERE id = %s AND login_hash IS NULL",
            (login.signed, login.tokens, login.id),
        )


async def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): its versions count from 1 again, so no
    mark of a reading of the former one holds. What is kept of the platform's own logins names its login by itself
    (`Known.former`)."""
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(
            "UPDATE runner.login_refusal SET renewed_version = NULL, renewed_at = NULL, refused_version = NULL,"
            " refused_at = NULL WHERE id = %s",
            (record_id,),
        )
        await _tidy(conn, record_id)


async def forget_own_logins(context: Any, record_id: str) -> None:
    """What is kept of the platform's own logins is of a former login (`Known.former`)."""
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(
            "UPDATE runner.login_refusal SET failed_version = NULL, failed_blocker = NULL, retry_at = NULL,"
            " failed_at = NULL, login_failures = NULL, worked_version = NULL, login_ts = NULL, login_hash = NULL"
            " WHERE id = %s",
            (record_id,),
        )
        await _tidy(conn, record_id)


async def _tidy(conn: AsyncConnection[Any], record_id: str) -> None:
    """Delete the row once it holds nothing."""
    await conn.execute(
        "DELETE FROM runner.login_refusal WHERE id = %s"
        " AND renewed_version IS NULL AND refused_version IS NULL AND failed_version IS NULL"
        " AND worked_version IS NULL",
        (record_id,),
    )


async def settled(
    context: Any, login: Login, now: float, *, refused: bool, proven: str | None = None, taken: bool = True
) -> None:
    """A reading of `login` settled; `refused`: it stands refused. The marks up to its version end and one of a later
    version stays. `proven`: the tokens (`hash_of`) of this login, which the endpoint took and which needs no other one:
    a failed own login of another login is over (module docstring). `taken`: the endpoint did not refuse the token an
    own login brought (`Known.worked`). The time of a refusal stays while the same version is only read again within
    the pause (`_pause`)."""
    record_id, version, _sig = login
    async with store_session(context.pool) as conn, conn.transaction():
        if not refused:
            await conn.execute(
                "UPDATE runner.login_refusal SET"
                " renewed_at = CASE WHEN renewed_version > %(version)s THEN renewed_at END,"
                " renewed_version = CASE WHEN renewed_version > %(version)s THEN renewed_version END,"
                " refused_at = CASE WHEN refused_version > %(version)s THEN refused_at END,"
                " refused_version = CASE WHEN refused_version > %(version)s THEN refused_version END"
                " WHERE id = %(id)s",
                {"id": record_id, "version": version},
            )
            if taken:
                await conn.execute("UPDATE runner.login_refusal SET worked_version = NULL WHERE id = %s", (record_id,))
            if proven is not None:
                await conn.execute(
                    "UPDATE runner.login_refusal SET failed_version = NULL, failed_blocker = NULL, retry_at = NULL,"
                    " failed_at = NULL, login_failures = NULL WHERE id = %s AND login_hash <> %s",
                    (record_id, proven),
                )
            await _tidy(conn, record_id)
            return
        at = datetime.fromtimestamp(now, UTC)
        await conn.execute(
            "INSERT INTO runner.login_refusal AS r (id, refused_version, refused_at)"
            " VALUES (%(id)s, %(version)s, %(at)s)"
            " ON CONFLICT (id) DO UPDATE SET"
            " renewed_at = CASE WHEN r.renewed_version > EXCLUDED.refused_version THEN r.renewed_at END,"
            " renewed_version = CASE WHEN r.renewed_version > EXCLUDED.refused_version THEN r.renewed_version END,"
            " refused_version = EXCLUDED.refused_version,"
            " refused_at = CASE WHEN r.refused_version = EXCLUDED.refused_version"
            " AND EXCLUDED.refused_at - r.refused_at < make_interval(secs => %(pause)s)"
            " THEN r.refused_at ELSE EXCLUDED.refused_at END",
            {"id": record_id, "version": version, "at": at, "pause": _pause()},
        )
