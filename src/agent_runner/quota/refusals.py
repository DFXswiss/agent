"""What a `401` of the usage endpoint already led to, per version of a login (05-runner.md section 10.6a;
`runner.login_refusal`, one row per record ID; for both programs, a person's and an organization's records alike).

After a `401` a login is renewed once, and only a `401` for the renewed login settles that it is refused
(`quota.renewal`, step 5a). Both marks belong to one version of the record, never to the record: a login that replaced
the renewed or the refused one gets its own renewal.

- `renewed`: the version a renewal after a `401` writes. It is noted together with the pending renewal, in one
  transaction (`note_renewed`), so it holds when the hub takes the write later and through a restart. It moves with the
  row when the row is merged into a newer version (`moved`), and goes when another login won (`dropped`).
- `refused`: the version whose `401` settled, and when. A `403` for the same version keeps its need, one for another
  version withdraws it. A login that settled as refused is not renewed again before its regular reading after
  `subscription.UNAVAILABLE_S`, whatever reads it earlier (a restart, the end of the platform's own login).

A settled reading of a version ends the marks up to that version (`settled`). The mark of a renewal that still waits
for its write names a later version and stays: a late answer for the login it replaces says nothing about it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.orgs.db import session as store_session


def _pause() -> float:
    """How long a refused login is not renewed again: the time until its regular reading."""
    from agent_runner.quota.subscription import UNAVAILABLE_S  # noqa: PLC0415 - it imports this module

    return UNAVAILABLE_S


@dataclass(frozen=True)
class Known:
    """The row of one record; empty without one."""

    renewed: int | None = None
    refused: int | None = None
    refused_at: float = float("-inf")

    def settles(self, version: int, now: float) -> bool:
        """A `401` for `version` says that the login is refused: it is the renewed one, or it was refused already."""
        return version == self.renewed or (version == self.refused and now - self.refused_at < _pause())


async def known(context: Any, record_id: str) -> Known:
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT renewed_version, refused_version, refused_at FROM runner.login_refusal WHERE id = %s", (record_id,)
        )
        row = await cur.fetchone()
    if row is None:
        return Known()
    return Known(row[0], row[1], float("-inf") if row[2] is None else row[2].timestamp())


async def note_renewed(conn: AsyncConnection[Any], record_id: str, version: int) -> None:
    """The renewal after a `401` writes `version` (in the caller's transaction)."""
    await conn.execute(
        "INSERT INTO runner.login_refusal (id, renewed_version) VALUES (%s, %s)"
        " ON CONFLICT (id) DO UPDATE SET renewed_version = EXCLUDED.renewed_version",
        (record_id, version),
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
        "UPDATE runner.login_refusal SET renewed_version = NULL WHERE id = %s AND renewed_version = %s",
        (record_id, version),
    )


async def settled(context: Any, record_id: str, version: int, now: float, *, refused: bool) -> None:
    """A reading of `version` settled; `refused`: it stands refused. The marks up to that version end, one of a later
    version stays (module docstring). The time of a refusal stays while the same version is only read again before its
    regular reading."""
    async with store_session(context.pool) as conn, conn.transaction():
        if not refused:
            await conn.execute(
                "UPDATE runner.login_refusal SET"
                " renewed_version = CASE WHEN renewed_version > %(version)s THEN renewed_version END,"
                " refused_at = CASE WHEN refused_version > %(version)s THEN refused_at END,"
                " refused_version = CASE WHEN refused_version > %(version)s THEN refused_version END"
                " WHERE id = %(id)s",
                {"id": record_id, "version": version},
            )
            await conn.execute(
                "DELETE FROM runner.login_refusal"
                " WHERE id = %s AND renewed_version IS NULL AND refused_version IS NULL",
                (record_id,),
            )
            return
        at = datetime.fromtimestamp(now, UTC)
        await conn.execute(
            "INSERT INTO runner.login_refusal AS r (id, refused_version, refused_at)"
            " VALUES (%(id)s, %(version)s, %(at)s)"
            " ON CONFLICT (id) DO UPDATE SET"
            " renewed_version = CASE WHEN r.renewed_version > EXCLUDED.refused_version THEN r.renewed_version END,"
            " refused_version = EXCLUDED.refused_version,"
            " refused_at = CASE WHEN r.refused_version = EXCLUDED.refused_version"
            " AND EXCLUDED.refused_at - r.refused_at < make_interval(secs => %(pause)s)"
            " THEN r.refused_at ELSE EXCLUDED.refused_at END",
            {"id": record_id, "version": version, "at": at, "pause": _pause()},
        )
