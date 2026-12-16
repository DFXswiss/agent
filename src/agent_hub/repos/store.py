"""The central repository overview in the hub database (ADR-1035; migration `20261212121117_repo_overview`).

- **Watched list** (`watches`, `add_watch`, `remove_watch`): an organization's watched repositories, each in one of
  its workgroups with its name sealed under that workgroup's key (the hub never reads it). Removing sets `removed_at`
  (E-66). At most `WATCH_MAX` active entries per organization.
- **Read** (`overview`, `changes`): the counts per repository and in total over the workgroups the reader reads, the
  current pull requests of one repository with their task, and the changes after a time. The hub counts; the client
  computes no figure (KONZEPT E-58).

The device reader of ADR-1035 sections 2 to 4 (its assignment and its reports) is removed (ADR-1137 section 9):
nothing writes `hub.repo_item`, `hub.repo_snapshot`, `hub.repo_change` or the `read_*` columns of an entry any more,
and their rows stay (E-66).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions.derive import ENDING

Connection = psycopg.Connection[Any]

WATCH_MAX = 50
"""Active watched repositories of one organization at most."""
CHANGES_MAX = 1000
"""Changes in one answer of `since` at most (`more` when further ones exist)."""
BRANCHES = ("develop", "staging", "main")
COUNTS = ("open", "draft", "conflict", "red", "ready", "superseded")
"""The figures per repository and in total; each counts only the `counted` pull requests (the owner's rule)."""
CLASS_COUNT = {"draft": "draft", "conflict": "conflict", "red": "red", "ready": "ready", "superseded": "superseded"}


# -- the watched list -------------------------------------------------------------------------------------------------


def _watch_item(row: Sequence[Any]) -> dict[str, Any]:
    watch_id, wg_id, epoch, sealed, added_by, added_at, read_at, read_error = row
    return {
        "id": str(watch_id),
        "wg_id": str(wg_id),
        "epoch": int(epoch),
        "sealed": str(sealed),
        "added_by": str(added_by),
        "added_at": format_time(added_at),
        "read_at": None if read_at is None else format_time(read_at),
        "read_error": read_error,
    }


WATCH_COLUMNS = "w.id, w.wg_id, w.epoch, w.sealed, w.added_by, w.added_at, w.read_at, w.read_error"


def readable_wgs(connection: Connection, org: UUID, user: UUID) -> set[UUID]:
    """The workgroups of the organization's active watched entries that `user` reads."""
    rows = connection.execute(
        "SELECT DISTINCT wg_id FROM hub.repo_watch WHERE org_id = %s AND removed_at IS NULL", (org,)
    ).fetchall()
    return {
        cast(UUID, row[0]) for row in rows if rights.can(connection, user, rights.WG_READ, wg_id=cast(UUID, row[0]))
    }


def watches(connection: Connection, org: UUID, user: UUID) -> list[dict[str, Any]]:
    """`GET /v1/orgs/{org}/repo-watches`: the active entries of the workgroups `user` reads, oldest first."""
    readable = readable_wgs(connection, org, user)
    rows = connection.execute(
        f"SELECT {WATCH_COLUMNS} FROM hub.repo_watch w WHERE w.org_id = %s AND w.removed_at IS NULL"
        " ORDER BY w.added_at, w.id",
        (org,),
    ).fetchall()
    return [_watch_item(row) for row in rows if row[1] in readable]


def _epochs(connection: Connection, wg: UUID) -> frozenset[int]:
    """The epochs the workgroup has (`hub.scope_epoch`, the check of `contexts.store` for a pull request link)."""
    rows = connection.execute(
        "SELECT epoch FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s", (wg,)
    ).fetchall()
    return frozenset(int(row[0]) for row in rows)


def _known_epoch(connection: Connection, wg: UUID, epoch: int) -> bool:
    return epoch in _epochs(connection, wg)


def add_watch(
    connection: Connection,
    org: UUID,
    watch_id: UUID,
    *,
    wg: UUID,
    epoch: int,
    sealed: str,
    user: UUID,
    now: datetime,
) -> UUID:
    """A new active entry with the ID the client made (its sealed name is bound to it); `params_invalid` for a
    workgroup of another organization or an epoch the workgroup does not have (as `hub.pr_link`), `quota_exceeded`
    beyond `WATCH_MAX`, `id_conflict` for an ID that exists."""
    if rights.wg_org(connection, wg) != org:
        raise HubError("params_invalid", detail={"pointers": ["/wg_id"]})
    if not _known_epoch(connection, wg, epoch):
        raise HubError("params_invalid", detail={"pointers": ["/epoch"]})
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.repo_watch'), hashtext(%s))", (str(org),))
    count = connection.execute(
        "SELECT count(*) FROM hub.repo_watch WHERE org_id = %s AND removed_at IS NULL", (org,)
    ).fetchone()
    if int(cast(Sequence[Any], count)[0]) >= WATCH_MAX:
        raise HubError("quota_exceeded")
    inserted = connection.execute(
        "INSERT INTO hub.repo_watch (id, org_id, wg_id, epoch, sealed, added_by, added_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id",
        (watch_id, org, wg, epoch, sealed, user, now),
    ).fetchone()
    if inserted is None:
        raise HubError("id_conflict")
    return watch_id


def remove_watch(connection: Connection, org: UUID, watch_id: UUID, user: UUID, now: datetime) -> UUID | None:
    """End an active entry of the organization; its workgroup, None when there is no such active entry."""
    row = connection.execute(
        "UPDATE hub.repo_watch SET removed_at = %s, removed_by = %s WHERE id = %s AND org_id = %s"
        " AND removed_at IS NULL RETURNING wg_id",
        (now, user, watch_id, org),
    ).fetchone()
    return None if row is None else cast(UUID, row[0])


# -- the read ----------------------------------------------------------------------------------------------------------


def _zero() -> dict[str, int]:
    return dict.fromkeys((*COUNTS, "open_issues"), 0)


def _counts(connection: Connection, watch_ids: list[UUID]) -> dict[UUID, dict[str, int]]:
    found = {watch: _zero() for watch in watch_ids}
    if not watch_ids:
        return found
    rows = connection.execute(
        "SELECT watch_id, class, count(*) FROM hub.repo_item WHERE watch_id = ANY(%s::uuid[])"
        " AND superseded_at IS NULL AND state = 'open' AND counted GROUP BY watch_id, class",
        ([str(watch) for watch in watch_ids],),
    ).fetchall()
    for watch, pull_class, count in rows:
        figures = found[cast(UUID, watch)]
        figures["open"] += int(count)
        if pull_class in CLASS_COUNT:
            figures[CLASS_COUNT[pull_class]] += int(count)
    return found


def _snapshots(connection: Connection, watch_ids: list[UUID]) -> dict[UUID, tuple[Any, ...]]:
    if not watch_ids:
        return {}
    rows = connection.execute(
        "SELECT watch_id, private, open_issues, ci_develop, ci_staging, ci_main, at FROM hub.repo_snapshot"
        " WHERE watch_id = ANY(%s::uuid[]) AND superseded_at IS NULL",
        ([str(watch) for watch in watch_ids],),
    ).fetchall()
    return {cast(UUID, row[0]): tuple(row[1:]) for row in rows}


def _repo(row: Sequence[Any], figures: dict[str, int], snapshot: tuple[Any, ...] | None) -> dict[str, Any]:
    item = _watch_item(row)
    branches = dict.fromkeys(BRANCHES) if snapshot is None else dict(zip(BRANCHES, snapshot[2:5], strict=True))
    figures = {**figures, "open_issues": 0 if snapshot is None else int(snapshot[1])}
    item.update(
        {
            "private": None if snapshot is None else bool(snapshot[0]),
            "branches": branches,
            "blocked": branches["develop"] == "failure" or branches["staging"] == "failure",
            "counts": figures,
        }
    )
    return item


PULLS = (
    "SELECT p.tag, p.state, p.class, p.draft, p.release, p.counted, p.ci, p.mergeable, p.review, p.epoch, p.sealed,"
    " p.at, p.links FROM hub.repo_item p WHERE p.watch_id = %s AND p.superseded_at IS NULL AND p.state = 'open'"
    " AND p.release = %s ORDER BY p.at DESC, p.tag"
)
TASKS = (
    "SELECT l.epoch, l.tag, t.id, t.number, t.state, (SELECT s.state FROM hub.session s WHERE s.task_id = t.id"
    " AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1) FROM hub.pr_link l JOIN hub.task t"
    " ON t.id = l.task_id WHERE l.wg_id = %s AND (l.epoch, l.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
    " ORDER BY l.created_at DESC"
)


def _tasks(connection: Connection, wg_id: UUID, links: Iterable[tuple[int, str]]) -> dict[tuple[int, str], Any]:
    wanted = sorted(set(links))
    if not wanted:
        return {}
    rows = connection.execute(
        TASKS, (wg_id, [epoch for epoch, _tag in wanted], [tag for _epoch, tag in wanted])
    ).fetchall()
    found: dict[tuple[int, str], Any] = {}
    for epoch, tag, task_id, number, state, session_state in rows:
        found.setdefault(
            (int(epoch), str(tag)),
            {
                "id": str(task_id),
                "number": None if number is None else int(number),
                "state": str(state),
                "living": state != "closed" and session_state is not None and session_state not in ENDING,
            },
        )
    return found


def _pulls(connection: Connection, watch_id: UUID, wg_id: UUID, release: bool) -> list[dict[str, Any]]:
    rows = connection.execute(PULLS, (watch_id, release)).fetchall()
    links = [(int(epoch), str(tag)) for row in rows for epoch, tag in row[12]]
    tasks = _tasks(connection, wg_id, links)
    found = []
    for row in rows:
        task = next((tasks[(int(e), str(t))] for e, t in row[12] if (int(e), str(t)) in tasks), None)
        found.append(
            {
                "tag": row[0],
                "state": row[1],
                "class": row[2],
                "draft": row[3],
                "release": row[4],
                "counted": row[5],
                "ci": row[6],
                "mergeable": row[7],
                "review": row[8],
                "epoch": int(row[9]),
                "sealed": row[10],
                "changed_at": format_time(row[11]),
                "task": task,
            }
        )
    return found


def overview(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    watch: UUID | None = None,
    pulls: bool = False,
    release: bool = False,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/repo-overview` (module docstring); `not_found` for a `watch` the reader does not read."""
    readable = readable_wgs(connection, org, user)
    rows = [
        row
        for row in connection.execute(
            f"SELECT {WATCH_COLUMNS} FROM hub.repo_watch w WHERE w.org_id = %s AND w.removed_at IS NULL"
            " ORDER BY w.added_at, w.id",
            (org,),
        ).fetchall()
        if row[1] in readable and (watch is None or row[0] == watch)
    ]
    if watch is not None and not rows:
        raise HubError("not_found")
    ids = [cast(UUID, row[0]) for row in rows]
    counts, snapshots = _counts(connection, ids), _snapshots(connection, ids)
    repos = [_repo(row, counts[cast(UUID, row[0])], snapshots.get(cast(UUID, row[0]))) for row in rows]
    totals = _zero()
    for repo in repos:
        for name, value in repo["counts"].items():
            totals[name] += value
    if pulls:
        for repo, row in zip(repos, rows, strict=True):
            repo["pulls"] = _pulls(connection, cast(UUID, row[0]), cast(UUID, row[1]), release)
    return {
        "repos": repos,
        "totals": totals,
        "blocked": sum(1 for repo in repos if repo["blocked"]),
    }


AT_MS = "date_trunc('milliseconds', c.at)"
"""A change's time as the answer names it (`format_time`, milliseconds): the clock writes microseconds, and a page that
compared those with the millisecond time of its last change would answer the rest of that millisecond again."""

CHANGES = (
    "SELECT c.id, c.watch_id, c.at, c.kind, c.tag, c.ref, c.from_value, c.to_value, p.epoch, p.sealed"
    " FROM hub.repo_change c LEFT JOIN hub.repo_item p ON p.id = c.item_id"
    f" WHERE c.watch_id = ANY(%s::uuid[]) AND {{after}} ORDER BY {AT_MS}, c.id LIMIT %s"
)


def changes(
    connection: Connection,
    org: UUID,
    user: UUID,
    since: datetime,
    *,
    watch: UUID | None = None,
    after: UUID | None = None,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/repo-overview?since=&after=`: the changes after `since` of the repositories the reader reads,
    oldest first (by time, then ID), at most `CHANGES_MAX` (`more`), each with the sealed body of the version it was
    seen on. The next page names the time and ID of the last change it got (`since`, `after`): one report writes many
    changes with the same time, so a page that ends inside them goes on with the rest."""
    readable = readable_wgs(connection, org, user)
    rows = connection.execute(
        "SELECT id, wg_id FROM hub.repo_watch WHERE org_id = %s AND removed_at IS NULL", (org,)
    ).fetchall()
    ids = [str(row[0]) for row in rows if row[1] in readable and (watch is None or row[0] == watch)]
    if watch is not None and not ids:
        raise HubError("not_found")
    cursor = (f"{AT_MS} > %s", (since,)) if after is None else (f"({AT_MS}, c.id) > (%s, %s)", (since, after))
    query = CHANGES.format(after=cursor[0])
    found = connection.execute(query, (ids, *cursor[1], CHANGES_MAX + 1)).fetchall() if ids else []
    items = []
    for change_id, watch_id, at, kind, tag, branch, old, new, epoch, sealed in found[:CHANGES_MAX]:
        item: dict[str, Any] = {
            "id": str(change_id),
            "watch_id": str(watch_id),
            "at": format_time(at),
            "kind": kind,
            "from": old,
            "to": new,
        }
        if branch is not None:
            item["branch"] = branch
        else:
            item.update({"tag": tag, "epoch": int(epoch), "sealed": sealed})
        items.append(item)
    return {"changes": items, "more": len(found) > CHANGES_MAX}
