"""The skill source settings of this device's organizations (ADR-433 section 1).

An org admin writes a `settings.skills` event (org scope): header `ref` the organization ID names the organization's
source, a workgroup ID that workgroup's override; body `{source: {repo, ref, manifest} | null}`. The inbox consumer
`skills.settings` (`skills.consumers`) keeps the newest verified event per `(organization, ref)` as received with the
author's verified signing key in `runner.skill_settings` (migration `0076_skill_settings`), one row per target;
"newest" is the hub's scope order (`scope_seq`).

`load(conn, storage_key, org_id, wg_id)` is the setting of one session start: the workgroup's override when the
workgroup has one with a source, else the organization's source; `None` when neither names a source (an override of
`source: null` removes only the override). A stored event that no longer opens or whose body is outside the contract
may have named a source, so it is never read as "no source": `Unreadable` (the start fails `settings_unreadable`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.operations.stored import open_stored
from agent_runner.skills.manifest import SkillError, Source, source_of


@dataclass(frozen=True)
class Setting:
    """The source of one start: `origin` `org` or `wg`, the ID of the event that named it."""

    origin: str
    setting: str
    source: Source


@dataclass(frozen=True)
class Unreadable:
    """A stored event of `origin` that does not open or parse; `setting` None when no event came yet
    (`session_request._caught_up`)."""

    origin: str
    setting: str | None


async def keep(
    conn: AsyncConnection[Any],
    *,
    org_id: str,
    target_id: str,
    event_id: str,
    scope_seq: int,
    author_sig: str,
    sealed: Mapping[str, object],
) -> bool:
    """Store the event when it is later than the stored one of its target; True when it was stored."""
    cur = await conn.execute(
        "INSERT INTO runner.skill_settings (org_id, target_id, event_id, scope_seq, author_sig, sealed)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, target_id) DO UPDATE SET"
        " event_id = EXCLUDED.event_id, scope_seq = EXCLUDED.scope_seq, author_sig = EXCLUDED.author_sig,"
        " sealed = EXCLUDED.sealed WHERE runner.skill_settings.scope_seq < EXCLUDED.scope_seq",
        (org_id, target_id, event_id, scope_seq, author_sig, Jsonb(dict(sealed))),
    )
    return cur.rowcount == 1


async def _row(
    conn: AsyncConnection[Any], storage_key: bytes, org_id: str, target_id: str, origin: str
) -> Setting | Unreadable | None:
    cur = await conn.execute(
        "SELECT event_id, author_sig, sealed FROM runner.skill_settings WHERE org_id = %s AND target_id = %s",
        (org_id, target_id),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    setting = str(row[0])
    body = await open_stored(conn, storage_key, org_id, row[2], str(row[1]), scope="org")
    try:
        source = source_of(body)
    except SkillError:
        return Unreadable(origin, setting)
    return None if source is None else Setting(origin, setting, source)


async def load(conn: AsyncConnection[Any], storage_key: bytes, org_id: str, wg_id: str) -> Setting | Unreadable | None:
    """The source of a session of the workgroup (module docstring)."""
    override = await _row(conn, storage_key, org_id, wg_id, "wg")
    if override is not None:
        return override
    return await _row(conn, storage_key, org_id, org_id, "org")
