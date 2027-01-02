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
  (`quota.own_logins`). It is no mark of a reading: it stays with windows of the same version, whose token may only be
  about to end, and with those of a later version that needs a login as well (`settled`, `over`), for example one whose
  name alone was changed.

A settled reading of a version ends the marks up to that version (`settled`): windows, a `403` of a version that no
`401` refused, and a record of the second program without a token or an account
(`program_quota.ProgramQuotaPoller.poll`) end both; a refusal that stands (a settled `401`, a `403` of the refused
version) ends `renewed` and sets `refused`. A document without windows settles nothing. The mark of a renewal that still
waits for its write names a later version and stays: a late answer for the login it replaces says nothing about it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.orgs.db import session as store_session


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

    def settles(self, version: int, now: float) -> bool:
        """A `401` for `version` says that the login is refused: it is the renewed one, or it was refused already."""
        marks = ((self.renewed, self.renewed_at), (self.refused, self.refused_at))
        return any(version == marked and now - at < _pause() for marked, at in marks)


async def known(context: Any, record_id: str) -> Known:
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT renewed_version, renewed_at, refused_version, refused_at, failed_version, failed_blocker, retry_at"
            " FROM runner.login_refusal WHERE id = %s",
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


async def own_login_failed(context: Any, record_id: str, version: int, blocker: str, retry_at: float) -> None:
    """The platform's own login of `version` failed (`Known.failed`)."""
    async with store_session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.login_refusal (id, failed_version, failed_blocker, retry_at) VALUES (%s, %s, %s, %s)"
            " ON CONFLICT (id) DO UPDATE SET failed_version = EXCLUDED.failed_version,"
            " failed_blocker = EXCLUDED.failed_blocker, retry_at = EXCLUDED.retry_at",
            (record_id, version, blocker, datetime.fromtimestamp(retry_at, UTC)),
        )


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


async def own_login_worked(context: Any, record_id: str) -> None:
    """The platform logged the record in: its last failure is over."""
    async with store_session(context.pool) as conn, conn.transaction():
        await conn.execute(
            "UPDATE runner.login_refusal SET failed_version = NULL, failed_blocker = NULL, retry_at = NULL"
            " WHERE id = %s",
            (record_id,),
        )
        await _tidy(conn, record_id)


async def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): its versions count from 1 again, so no
    mark of the former one holds."""
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.login_refusal WHERE id = %s", (record_id,))


async def _tidy(conn: AsyncConnection[Any], record_id: str) -> None:
    """Delete the row once it holds nothing."""
    await conn.execute(
        "DELETE FROM runner.login_refusal WHERE id = %s"
        " AND renewed_version IS NULL AND refused_version IS NULL AND failed_version IS NULL",
        (record_id,),
    )


async def settled(context: Any, record_id: str, version: int, now: float, *, refused: bool, over: bool = True) -> None:
    """A reading of `version` settled; `refused`: it stands refused. The marks up to that version end, one of a later
    version stays, and so does a failed own login of this version (module docstring); `over` False: also one of an
    earlier version. The time of a refusal stays while the same version is only read again within the pause
    (`_pause`)."""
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
            if over:
                await conn.execute(
                    "UPDATE runner.login_refusal SET failed_version = NULL, failed_blocker = NULL, retry_at = NULL"
                    " WHERE id = %s AND failed_version < %s",
                    (record_id, version),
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
