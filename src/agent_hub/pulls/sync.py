"""The repository sync (ADR-1137 section 1): `core_repos.json` and the aliases into `hub.core_repo` and its branches.

`sync_repos` runs at start and every 10 minutes (`agent_hub.pulls.jobs`) and writes, in one transaction under an
advisory lock (two hub processes never write the list at once), for the organization of `AGENT_HUB_CORE_REPOS_ORG`.

A row stands for one pair of alias and repository: a named entry is `(None, owner/name)` with the name in lower case,
an alias entry `(alias, owner/name)` with the repository of `AGENT_HUB_CORE_REPO_ALIASES`, or `(alias, None)` while the
alias has no mapping (`read_error` `alias_unmapped`: kept, never skipped). A pass:

1. computes the pair of every entry first. An alias mapped to a repository the file names itself, or to one an earlier
   alias already takes, counts as unmapped and is logged: one repository has one listed row (`agent_hub.config`
   refuses both at the start, so this only guards the sync's own input);
2. unlists every listed row whose pair is no pair of the file any more (`unlisted_at`; E-66: nothing is deleted),
   with its listed branches, in the same transaction - before it lists anything, so no new or returning row meets a
   listed row with its name or alias (the unique indexes `core_repo_listed_name` and `core_repo_listed_alias`);
3. lists every pair: a listed row with the pair stays; else the newest unlisted row with the pair is listed again
   (`listed_at` new, `unlisted_at` cleared), so its pull requests stay with it; else a new row is inserted. An alias
   mapped to another repository, mapped for the first time or no longer mapped is therefore a new pair: the old row is
   unlisted with what it read, and the new pair takes its own row.
4. lists the branches of each entry the same way in `hub.core_branch`: new ones `listed_at`, removed ones
   `unlisted_at`, returning ones listed again.

Without `AGENT_HUB_CORE_REPOS_ORG` nothing is written. No GitHub call: the reader (ADR-1137 sections 2 and 3) fills
the GitHub facts of these rows.

The overview setting of that organization (`hub.core_pull_overview`, ADR-1516 section 2) adds the repositories it names
that no entry of the file takes (a named entry or a mapped alias, compared in lower case): each is one more pair
`(None, owner/name)` without branches, listed with `coordinated` false, so the reader reads it and no coordination of
A38 takes it. Every pair of the file is `coordinated`; a repository that moves between the file and the setting keeps
its row and only changes `coordinated`. A repository the setting no longer names is unlisted like one the file drops.
The setting of any other organization lists nothing: the reader reads with the App of the core organization only.
`sync_in` writes the list inside a caller's transaction, so an admin's change of the setting reaches the reader at once,
without waiting for the next pass.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.pulls import core_repos, overview
from agent_hub.pulls.core_repos import CoreRepo

LOG = logging.getLogger("agent_hub.pulls")
LOCK_KEY = 1137_0001
"""The advisory lock of the sync (`pg_advisory_xact_lock`): one writer of the list at a time."""
ALIAS_UNMAPPED = "alias_unmapped"

Pair = tuple[str | None, str | None]
"""(alias, full_name) of a row."""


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


def _row_key(pair: Pair) -> str:
    alias, full_name = pair
    return f"alias:{alias}" if alias is not None else str(full_name)


def targets(entries: Sequence[CoreRepo], aliases: Mapping[str, str]) -> list[tuple[CoreRepo, Pair]]:
    """The pair of every entry (module docstring, step 1)."""
    taken = {str(entry.repo).lower() for entry in entries if entry.alias is None}
    found: list[tuple[CoreRepo, Pair]] = []
    for entry in entries:
        if entry.alias is None:
            found.append((entry, (None, str(entry.repo).lower())))
            continue
        mapped = aliases.get(entry.alias)
        if mapped is not None and mapped in taken:
            LOG.warning("pulls.sync alias=%s maps to a repository another entry takes; kept unmapped", entry.alias)
            mapped = None
        if mapped is None:
            LOG.warning("pulls.sync alias=%s has no mapping (read_error alias_unmapped)", entry.alias)
        else:
            taken.add(mapped)
        found.append((entry, (entry.alias, mapped)))
    return found


def overview_entries(names: Sequence[str], wanted: Sequence[tuple[CoreRepo, Pair]]) -> list[CoreRepo]:
    """The repositories of the overview setting that no pair of the file takes (module docstring), each once, in the
    setting's order, as entries without branches."""
    taken = {full_name for _, (_, full_name) in wanted if full_name is not None}
    found: list[CoreRepo] = []
    for name in names:
        lower = name.lower()
        if lower not in taken:
            taken.add(lower)
            found.append(CoreRepo(lower, None, (), ()))
    return found


def _list_repo(
    connection: Any, org_id: str, pair: Pair, listed: Mapping[Pair, str], now: datetime, *, coordinated: bool
) -> tuple[str, str]:
    """The listed row of `pair` (`id`, how it came): `kept`, `relisted` or `listed` (module docstring, step 3), with
    `coordinated` as given."""
    if pair in listed:
        connection.execute(
            "UPDATE hub.core_repo SET coordinated = %s WHERE id = %s AND coordinated <> %s",
            (coordinated, listed[pair], coordinated),
        )
        return listed[pair], "kept"
    alias, full_name = pair
    again = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND alias IS NOT DISTINCT FROM %s"
        " AND full_name IS NOT DISTINCT FROM %s AND unlisted_at IS NOT NULL ORDER BY unlisted_at DESC, id DESC LIMIT 1",
        (org_id, alias, full_name),
    ).fetchone()
    if again is not None:
        connection.execute(
            "UPDATE hub.core_repo SET listed_at = %s, unlisted_at = NULL, coordinated = %s WHERE id = %s",
            (now, coordinated, again[0]),
        )
        return str(again[0]), "relisted"
    row_id = new_id(now)
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, alias, listed_at, read_error, coordinated)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (row_id, org_id, full_name, alias, now, ALIAS_UNMAPPED if full_name is None else None, coordinated),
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
    connection: Any,
    org_id: str,
    entries: Sequence[CoreRepo],
    aliases: Mapping[str, str],
    now: datetime,
    *,
    overview_names: Sequence[str] = (),
) -> SyncResult:
    """Write `entries` and the repositories of the overview setting `overview_names` for `org_id` (module docstring) in
    the caller's transaction."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    core = targets(entries, aliases)
    extra = [(entry, (None, str(entry.repo))) for entry in overview_entries(overview_names, core)]
    wanted = [*core, *extra]
    coordinated = {pair: True for _, pair in core} | {pair: False for _, pair in extra}
    pairs = {pair for _, pair in wanted}
    listed: dict[Pair, str] = {}
    unlisted: list[str] = []
    rows = connection.execute(
        "SELECT id, alias, full_name FROM hub.core_repo WHERE org_id = %s AND unlisted_at IS NULL"
        " ORDER BY alias NULLS FIRST, full_name",
        (org_id,),
    ).fetchall()
    for row_id, alias, full_name in rows:
        pair = (alias, full_name)
        if pair in pairs:
            listed[pair] = str(row_id)
        else:
            connection.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", (now, row_id))
            connection.execute(
                "UPDATE hub.core_branch SET unlisted_at = %s WHERE repo_id = %s AND unlisted_at IS NULL", (now, row_id)
            )
            unlisted.append(_row_key(pair))
    added: list[str] = []
    relisted: list[str] = []
    for entry, pair in wanted:
        row_id, how = _list_repo(connection, org_id, pair, listed, now, coordinated=coordinated[pair])
        if how == "listed":
            added.append(entry.key)
        elif how == "relisted":
            relisted.append(entry.key)
        _list_branches(connection, org_id, row_id, entry.branches, now)
    unmapped = tuple(entry.key for entry, (_, full_name) in wanted if full_name is None)
    return SyncResult(tuple(added), tuple(relisted), tuple(unlisted), unmapped)


def sync_repos(context: Any) -> SyncResult | None:
    """One pass of the job `pulls.sync_repos`; None without `AGENT_HUB_CORE_REPOS_ORG`."""
    org_id = context.config.core_repos_org
    if org_id is None:
        return None
    entries = core_repos.load()
    with transaction(context.pool) as connection:
        result = write_list(
            connection,
            org_id,
            entries,
            context.config.core_repo_aliases,
            context.clock(),
            overview_names=_locked_setting(connection, org_id),
        )
    _log(result)
    return result


def _locked_setting(connection: Any, org_id: UUID | str) -> list[str]:
    """The overview setting of `org_id`, read under the lock of the list: a change of the setting that commits while a
    pass waits for the lock is the one the pass writes, never an older setting read before it (the lock is reentrant
    within the transaction, so `write_list` takes it again without waiting)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    return overview.setting(connection, org_id)


def sync_in(connection: Any, config: Any, org_id: UUID, now: datetime) -> SyncResult | None:
    """Write the list of the core organization inside the caller's transaction after a change of its overview
    setting (module docstring); None for every other organization and without `AGENT_HUB_CORE_REPOS_ORG`."""
    if config.core_repos_org is None or str(org_id) != str(config.core_repos_org):
        return None
    result = write_list(
        connection,
        str(org_id),
        core_repos.load(),
        config.core_repo_aliases,
        now,
        overview_names=_locked_setting(connection, org_id),
    )
    _log(result)
    return result


def _log(result: SyncResult) -> None:
    if result.listed or result.relisted or result.unlisted:
        LOG.info(
            "pulls.sync listed=%d relisted=%d unlisted=%d",
            len(result.listed),
            len(result.relisted),
            len(result.unlisted),
        )
