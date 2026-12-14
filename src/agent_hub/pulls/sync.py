"""The repository sync (ADR-1137 section 1): `core_repos.json` and the aliases into `hub.core_repo` and its branches.

`sync_repos` runs at start and every 10 minutes (`agent_hub.pulls.jobs`) and writes, in one transaction under an
advisory lock (two hub processes never write the list at once), for the organization of `AGENT_HUB_CORE_REPOS_ORG`:

- every entry of the file gets its listed row: a named entry by its `owner/name` in lower case, an alias entry by its
  alias with the `owner/name` of `AGENT_HUB_CORE_REPO_ALIASES`. A new entry gets a row (`listed_at`); an entry whose
  unlisted row exists for the same name and alias is listed again on that row (`listed_at` new, `unlisted_at` cleared),
  so its pull requests stay with it.
- an alias without a mapping is kept with `full_name` NULL and `read_error` `alias_unmapped` (never skipped); once
  mapped, the error is cleared on the same row. An alias whose mapping names another repository than its row gets a
  new row and the old one is unlisted (its rows belong to the repository they were read from). An alias mapped to a
  repository the file names itself is kept unmapped and logged: one repository has one listed row.
- a listed row whose entry is no longer in the file gets `unlisted_at` (E-66: nothing is deleted).
- the branches of each entry get their rows in `hub.core_branch` the same way: new ones `listed_at`, removed ones
  `unlisted_at`, returning ones listed again.

Without `AGENT_HUB_CORE_REPOS_ORG` nothing is written. No GitHub call: the reader (ADR-1137 sections 2 and 3) fills
the GitHub facts of these rows.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import core_repos
from agent_hub.pulls.core_repos import CoreRepo

LOG = logging.getLogger("agent_hub.pulls")
LOCK_KEY = 1137_0001
"""The advisory lock of the sync (`pg_advisory_xact_lock`): one writer of the list at a time."""
ALIAS_UNMAPPED = "alias_unmapped"


@dataclass(frozen=True)
class SyncResult:
    """What one pass changed: the keys of the entries (`CoreRepo.key`) and of the unlisted rows."""

    listed: tuple[str, ...] = ()
    relisted: tuple[str, ...] = ()
    unlisted: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()


def new_id(now: datetime) -> str:
    """A UUIDv7 of the hub clock's time."""
    return uuid7(int(now.timestamp() * 1000))


def _row_key(full_name: str | None, alias: str | None) -> str:
    return f"alias:{alias}" if alias is not None else str(full_name)


def _target(entry: CoreRepo, aliases: Mapping[str, str], named: set[str]) -> str | None:
    """The `owner/name` of an entry; None for an alias without a usable mapping."""
    if entry.alias is None:
        return str(entry.repo).lower()
    mapped = aliases.get(entry.alias)
    if mapped is not None and mapped in named:
        LOG.warning("pulls.sync alias=%s maps to a repository the list names itself; kept unmapped", entry.alias)
        return None
    return mapped


def _list_repo(connection: Any, org_id: str, entry: CoreRepo, full_name: str | None, now: datetime) -> tuple[str, str]:
    """The listed row of an entry (`id`, how it came): `kept`, `listed` or `relisted`."""
    alias = entry.alias
    if alias is not None:
        current = connection.execute(
            "SELECT id, full_name FROM hub.core_repo WHERE org_id = %s AND alias = %s AND unlisted_at IS NULL",
            (org_id, alias),
        ).fetchone()
    else:
        current = connection.execute(
            "SELECT id, full_name FROM hub.core_repo"
            " WHERE org_id = %s AND full_name = %s AND alias IS NULL AND unlisted_at IS NULL",
            (org_id, full_name),
        ).fetchone()
    error = ALIAS_UNMAPPED if full_name is None else None
    if current is not None:
        row_id, row_name = str(current[0]), current[1]
        if row_name == full_name:
            return row_id, "kept"
        if row_name is None:
            # an alias mapped now: its row named no repository and was never read, it takes the name
            connection.execute(
                "UPDATE hub.core_repo SET full_name = %s, read_error = NULL WHERE id = %s", (full_name, row_id)
            )
            return row_id, "kept"
        # the alias names another repository now, or none: the old row is unlisted, its rows stay with it
        connection.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", (now, row_id))
    again = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND alias IS NOT DISTINCT FROM %s"
        " AND full_name IS NOT DISTINCT FROM %s AND unlisted_at IS NOT NULL ORDER BY unlisted_at DESC, id DESC LIMIT 1",
        (org_id, alias, full_name),
    ).fetchone()
    if again is not None:
        connection.execute("UPDATE hub.core_repo SET listed_at = %s, unlisted_at = NULL WHERE id = %s", (now, again[0]))
        return str(again[0]), "relisted"
    row_id = new_id(now)
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, listed_at, read_error)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (row_id, org_id, full_name, alias, now, error),
    )
    return row_id, "listed"


def _list_branches(connection: Any, org_id: str, repo_id: str, branches: Sequence[str], now: datetime) -> None:
    rows = connection.execute(
        "SELECT id, name, unlisted_at FROM hub.core_branch WHERE repo_id = %s", (repo_id,)
    ).fetchall()
    known = {name: (str(row_id), unlisted_at) for row_id, name, unlisted_at in rows}
    for name in branches:
        found = known.get(name)
        if found is None:
            connection.execute(
                "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at) VALUES (%s, %s, %s, %s, %s)",
                (new_id(now), org_id, repo_id, name, now),
            )
        elif found[1] is not None:
            connection.execute(
                "UPDATE hub.core_branch SET listed_at = %s, unlisted_at = NULL WHERE id = %s", (now, found[0])
            )
    for name, (row_id, unlisted_at) in known.items():
        if name not in branches and unlisted_at is None:
            connection.execute("UPDATE hub.core_branch SET unlisted_at = %s WHERE id = %s", (now, row_id))


def write_list(
    connection: Any, org_id: str, entries: Sequence[CoreRepo], aliases: Mapping[str, str], now: datetime
) -> SyncResult:
    """Write `entries` for `org_id` (module docstring) in the caller's transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    named = {str(entry.repo).lower() for entry in entries if entry.alias is None}
    listed: list[str] = []
    relisted: list[str] = []
    unmapped: list[str] = []
    keep: set[str] = set()
    for entry in entries:
        full_name = _target(entry, aliases, named)
        if full_name is None:
            unmapped.append(entry.key)
            LOG.warning("pulls.sync alias=%s has no mapping (read_error alias_unmapped)", entry.alias)
        row_id, how = _list_repo(connection, org_id, entry, full_name, now)
        keep.add(row_id)
        if how == "listed":
            listed.append(entry.key)
        elif how == "relisted":
            relisted.append(entry.key)
        _list_branches(connection, org_id, row_id, entry.branches, now)
    unlisted: list[str] = []
    rows = connection.execute(
        "SELECT id, full_name, alias FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL ORDER BY id",
        (org_id,),
    ).fetchall()
    for row_id, full_name, alias in rows:
        if str(row_id) not in keep:
            connection.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", (now, row_id))
            unlisted.append(_row_key(full_name, alias))
    return SyncResult(tuple(listed), tuple(relisted), tuple(unlisted), tuple(unmapped))


def sync_repos(context: Any) -> SyncResult | None:
    """One pass of the job `pulls.sync_repos`; None without `AGENT_HUB_CORE_REPOS_ORG`."""
    org_id = context.config.core_repos_org
    if org_id is None:
        return None
    entries = core_repos.load()
    with transaction(context.pool) as connection:
        result = write_list(connection, org_id, entries, context.config.core_repo_aliases, context.clock())
    if result.listed or result.relisted or result.unlisted:
        LOG.info(
            "pulls.sync listed=%d relisted=%d unlisted=%d",
            len(result.listed),
            len(result.relisted),
            len(result.unlisted),
        )
    return result
