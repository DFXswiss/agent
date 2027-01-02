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
  reading: it stays with windows of the same login, whose token may only be about to end, and with those of a later
  version that needs a login as well (`settled`, `over`), for example one whose name alone was changed. It is written
  when the login starts (`own_login_begins`) and again when it ends, so a restart in between costs that try.
- `worked`: the version the last own login started for when it worked, until the endpoint takes its token: a refusal of
  that token is the failure of that login, also after a restart.
- `sig`: which stored login `failed` or `worked` is of. A lower version of the record, or the same one with another
  signature, is a login stored in the place of a removed one (`Known.of_former`), and nothing of the former holds.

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

from agent_runner.credentials.subscriptions import Login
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
    failed_at: float | None = None
    """When that login ended; None for a row of an older release."""
    failures: int | None = None
    """The own logins that failed in a row; None for a row of an older release."""
    worked: int | None = None
    """The version the last own login started for when it worked, until the endpoint takes its token."""
    sig: str | None = None
    """The signature of the login `failed` or `worked` is of."""

    def of_former(self, login: Login) -> bool:
        """What is kept of the own logins is of another login than `login`, which took its place under the record ID."""
        _record_id, version, sig = login
        kept = self.worked if self.failed is None else self.failed[0]
        if kept is None or version > kept:
            return False
        return version < kept or (None not in (sig, self.sig) and sig != self.sig)

    def settles(self, version: int, now: float) -> bool:
        """A `401` for `version` says that the login is refused: it is the renewed one, or it was refused already."""
        marks = ((self.renewed, self.renewed_at), (self.refused, self.refused_at))
        return any(version == marked and now - at < _pause() for marked, at in marks)


async def known(context: Any, record_id: str) -> Known:
    async with store_session(context.pool) as conn:
        cur = await conn.execute(
            "SELECT renewed_version, renewed_at, refused_version, refused_at, failed_version, failed_blocker, retry_at,"
            " failed_at, login_failures, worked_version, login_sig FROM runner.login_refusal WHERE id = %s",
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
        sig=row[10],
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
    "INSERT INTO runner.login_refusal (id, login_sig, login_failures, failed_version, failed_blocker, retry_at,"
    " failed_at, worked_version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET"
    " login_sig = EXCLUDED.login_sig, login_failures = EXCLUDED.login_failures,"
    " failed_version = EXCLUDED.failed_version, failed_blocker = EXCLUDED.failed_blocker,"
    " retry_at = EXCLUDED.retry_at, failed_at = EXCLUDED.failed_at, worked_version = EXCLUDED.worked_version"
)
"""What is kept of the last own login of a record, whole: it replaces what the one before it left."""


async def _keep(context: Any, login: Login, failure: Failure) -> None:
    record_id, version, sig = login
    times = datetime.fromtimestamp(failure.retry_at, UTC), datetime.fromtimestamp(failure.at, UTC)
    async with store_session(context.pool) as conn:
        await conn.execute(_ATTEMPT, (record_id, sig, failure.count, version, failure.blocker, *times, None))


async def own_login_failed(context: Any, login: Login, failure: Failure) -> None:
    """The platform's own login of the record that held `login` failed (`Known.failed`)."""
    await _keep(context, login, failure)


async def own_login_begins(context: Any, login: Login, failure: Failure) -> None:
    """The platform's own login of the record that holds `login` starts: until it ends it counts as `failure`, so a
    daemon that restarts during it has used the try."""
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


async def own_login_worked(context: Any, login: Login, failures: int) -> None:
    """The platform logged the record that held `login` in (`Known.worked`). The `failures` in a row before it count on
    until the endpoint takes the new token."""
    record_id, version, sig = login
    async with store_session(context.pool) as conn:
        await conn.execute(_ATTEMPT, (record_id, sig, failures, None, None, None, None, version))


async def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): its versions count from 1 again, so no
    mark of the former one holds."""
    async with store_session(context.pool) as conn:
        await conn.execute("DELETE FROM runner.login_refusal WHERE id = %s", (record_id,))


async def _tidy(conn: AsyncConnection[Any], record_id: str) -> None:
    """Delete the row once it holds nothing."""
    await conn.execute(
        "DELETE FROM runner.login_refusal WHERE id = %s"
        " AND renewed_version IS NULL AND refused_version IS NULL AND failed_version IS NULL"
        " AND worked_version IS NULL",
        (record_id,),
    )


async def settled(
    context: Any, login: Login, now: float, *, refused: bool, over: bool = True, taken: bool = True
) -> None:
    """A reading of `login` settled; `refused`: it stands refused. The marks up to its version end and one of a later
    version stays. `over`: the record needs no login, so a failed own login is over as well, but the one of this very
    login (module docstring). `taken`: the endpoint did not refuse the token an own login brought (`Known.worked`). The
    time of a refusal stays while the same version is only read again within the pause (`_pause`)."""
    record_id, version, sig = login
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
            if over:
                await conn.execute(
                    "UPDATE runner.login_refusal SET failed_version = NULL, failed_blocker = NULL, retry_at = NULL,"
                    " failed_at = NULL, login_failures = NULL WHERE id = %(id)s AND (failed_version <> %(version)s"
                    " OR (%(sig)s::text IS NOT NULL AND login_sig IS DISTINCT FROM %(sig)s))",
                    {"id": record_id, "version": version, "sig": sig},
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
