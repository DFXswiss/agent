"""The central repository overview in the hub database (ADR-1035; migration `20261212121117_repo_overview`).

- **Watched list** (`watches`, `add_watch`, `remove_watch`): an organization's watched repositories, each in one of
  its workgroups with its name sealed under that workgroup's key (the hub never reads it). Removing sets `removed_at`
  (E-66). At most `WATCH_MAX` active entries per organization.
- **Reader** (`reader_of`, `assigned`): the hub decides which device reads GitHub for an organization - the online
  valid central executor with the smallest ID that announced `central.repo_overview` and is an active member of the
  organization (the rule of `agent_hub.central.store.route_operation`) - and answers it its entries with the open pull
  requests the hub holds and the timing it follows (`REFRESH_S`, `LIVE_REFRESH_S`, `MIN_INTERVAL_S`).
- **Report** (`report`): what one read of an entry found. A pull request or a repository snapshot gets a new version
  only when a clear field or the content's `fp` changed; the previous version is marked `superseded_at` and stays.
  Every change the hub sees on the way is appended to `hub.repo_change` (`opened`, `merged`, `closed`, `class`,
  `branch`). The time, device and error of the newest report are kept on the entry (`read_*`, metadata).
- **Read** (`overview`, `changes`): the counts per repository and in total over the workgroups the reader reads, the
  current pull requests of one repository with their task, and the changes after a time. The hub counts; the client
  computes no figure (KONZEPT E-58).
- **Ignore list** (`ignores`, `add_ignore`, `remove_ignore`; migration `20261214093443_repo_ignore`): the pull requests
  a person chose to ignore, each named by its watched entry and opaque tag. The overview leaves them out of that
  person's pull requests, counts and changes and answers how many open ones it left out (`ignored`); `ignored=1`
  lists only them. Removing sets `removed_at` (E-66). At most `IGNORE_MAX` active entries per person and organization.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.recorder import unchanged
from agent_hub.central import store as central
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.sessions.derive import ENDING

Connection = psycopg.Connection[Any]

FEATURE = "central.repo_overview"
"""What a runner announces when it carries out the reads of the overview (`agent_runner.github.overview`)."""
HINT = "repo_overview"
"""The device hint that has the reader read its assignment: after a change of the list and on every connection of a
device that announced `FEATURE` (`agent_hub.stream.service`), so the device keeps no schedule of its own (E-76)."""
WATCH_MAX = 50
"""Active watched repositories of one organization at most."""
REFRESH_S = 60
"""A full read of an entry while no webhook of its owner is live (ADR-1035 section 3)."""
LIVE_REFRESH_S = 300
"""A full read of an entry while a webhook of its owner is live: the bound for a delivery that never came."""
MIN_INTERVAL_S = 5
"""One pull request is read at most once in this many seconds on events (bursts are coalesced)."""
CHANGES_MAX = 1000
"""Changes in one answer of `since` at most (`more` when further ones exist)."""
IGNORE_MAX = 500
"""Active ignored pull requests of one person in one organization at most (the bound of `GET .../repo-ignores`)."""
BRANCHES = ("develop", "staging", "main")
COUNTS = ("open", "draft", "conflict", "red", "ready", "superseded")
"""The figures per repository and in total; each counts only the `counted` pull requests (the owner's rule)."""
CLASS_COUNT = {"draft": "draft", "conflict": "conflict", "red": "red", "ready": "ready", "superseded": "superseded"}
PULL_FIELDS = ("state", "class", "draft", "release", "counted", "ci", "mergeable", "review", "fp")
"""The fields of a pull request whose change makes a new version (with `epoch`, `sealed` and `links` it is written)."""


@dataclass(frozen=True)
class Pull:
    """One pull request of a report (ADR-1035 section 4)."""

    tag: str
    state: str
    pull_class: str
    draft: bool
    release: bool
    counted: bool
    ci: str
    mergeable: str
    review: str
    epoch: int
    sealed: str
    fp: str
    links: tuple[tuple[int, str], ...] = ()

    def values(self) -> tuple[Any, ...]:
        return (
            self.state,
            self.pull_class,
            self.draft,
            self.release,
            self.counted,
            self.ci,
            self.mergeable,
            self.review,
            self.fp,
        )


@dataclass(frozen=True)
class Snapshot:
    """The repository's state of a report: `branches` maps `develop`, `staging`, `main` to a CI state or None (the
    branch does not exist)."""

    private: bool
    open_issues: int
    branches: Mapping[str, str | None]

    def values(self) -> tuple[Any, ...]:
        return (self.private, self.open_issues, *(self.branches.get(name) for name in BRANCHES))


@dataclass(frozen=True)
class Report:
    """One report of the reader (`POST /v1/device/repo-overview/{watch}`): `snapshot` None for a read of single pull
    requests, `error` a code of a read that failed (then nothing else is kept)."""

    read_at: datetime
    snapshot: Snapshot | None = None
    pulls: tuple[Pull, ...] = ()
    error: str | None = None


def _new_id(now: datetime) -> UUID:
    return UUID(uuid7(int(now.timestamp() * 1000)))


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


# -- the reader --------------------------------------------------------------------------------------------------------


def reader_of(connection: Connection, org: UUID, root_key: bytes, now: datetime, online_seconds: int) -> UUID | None:
    """The device that reads GitHub for the organization (module docstring), None while there is none."""
    candidates = central.executors(connection, root_key)
    if not candidates:
        return None
    row = connection.execute(
        "SELECT d.id FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id AND d.state = 'active'"
        " JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE m.org_id = %s AND m.removed_seq IS NULL AND d.id = ANY(%s::uuid[]) AND %s = ANY(d.features)"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %s ORDER BY d.id LIMIT 1",
        (org, [str(found) for found in candidates], FEATURE, now - timedelta(seconds=online_seconds)),
    ).fetchone()
    return None if row is None else cast(UUID, row[0])


def _open_pulls(connection: Connection, watch_ids: Sequence[UUID]) -> dict[UUID, list[dict[str, Any]]]:
    found: dict[UUID, list[dict[str, Any]]] = {watch: [] for watch in watch_ids}
    if not watch_ids:
        return found
    rows = connection.execute(
        "SELECT watch_id, tag, epoch, sealed FROM hub.repo_item WHERE watch_id = ANY(%s::uuid[])"
        " AND superseded_at IS NULL AND state = 'open' ORDER BY watch_id, tag",
        ([str(watch) for watch in watch_ids],),
    ).fetchall()
    for watch, tag, epoch, sealed in rows:
        found[cast(UUID, watch)].append({"tag": str(tag), "epoch": int(epoch), "sealed": str(sealed)})
    return found


def assigned(
    connection: Connection, device: UUID, root_key: bytes, now: datetime, online_seconds: int
) -> dict[str, Any]:
    """`GET /v1/device/repo-overview`: the entries `device` reads (module docstring)."""
    orgs = connection.execute(
        "SELECT DISTINCT org_id FROM hub.repo_watch WHERE removed_at IS NULL ORDER BY org_id"
    ).fetchall()
    mine = [
        cast(UUID, row[0]) for row in orgs if reader_of(connection, row[0], root_key, now, online_seconds) == device
    ]
    rows = (
        connection.execute(
            "SELECT id, org_id, wg_id, epoch, sealed, added_by FROM hub.repo_watch WHERE removed_at IS NULL"
            " AND org_id = ANY(%s::uuid[]) ORDER BY org_id, added_at, id",
            ([str(org) for org in mine],),
        ).fetchall()
        if mine
        else []
    )
    open_pulls = _open_pulls(connection, [cast(UUID, row[0]) for row in rows])
    return {
        "entries": [
            {
                "watch_id": str(row[0]),
                "org_id": str(row[1]),
                "wg_id": str(row[2]),
                "epoch": int(row[3]),
                "sealed": str(row[4]),
                "added_by": str(row[5]),
                "open": open_pulls[cast(UUID, row[0])],
            }
            for row in rows
        ],
        "refresh_s": REFRESH_S,
        "live_refresh_s": LIVE_REFRESH_S,
        "min_interval_s": MIN_INTERVAL_S,
    }


# -- the report --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reported:
    """What a report changed: the entry's organization and workgroup, and whether a version or change was written."""

    org_id: UUID
    wg_id: UUID
    changed: bool


@dataclass(frozen=True)
class Entry:
    """The organization and ID of an entry: every row of the overview names both."""

    org_id: UUID
    watch_id: UUID


def _change(
    connection: Connection,
    entry: Entry,
    now: datetime,
    kind: str,
    *,
    tag: str | None = None,
    pull_id: UUID | None = None,
    branch: str | None = None,
    before: str | None = None,
    after: str | None = None,
) -> None:
    connection.execute(
        "INSERT INTO hub.repo_change (id, org_id, watch_id, at, kind, tag, item_id, ref, from_value, to_value)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (_new_id(now), entry.org_id, entry.watch_id, now, kind, tag, pull_id, branch, before, after),
    )


def _snapshot(connection: Connection, entry: Entry, found: Snapshot, now: datetime) -> bool:
    watch_id = entry.watch_id
    current = connection.execute(
        "SELECT id, private, open_issues, ci_develop, ci_staging, ci_main FROM hub.repo_snapshot"
        " WHERE watch_id = %s AND superseded_at IS NULL FOR UPDATE",
        (watch_id,),
    ).fetchone()
    if current is not None and tuple(current[1:]) == found.values():
        return False
    if current is not None:
        connection.execute("UPDATE hub.repo_snapshot SET superseded_at = %s WHERE id = %s", (now, current[0]))
    connection.execute(
        "INSERT INTO hub.repo_snapshot (id, org_id, watch_id, at, private, open_issues, ci_develop, ci_staging,"
        " ci_main) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (_new_id(now), entry.org_id, watch_id, now, *found.values()),
    )
    for index, branch in enumerate(BRANCHES):
        before = None if current is None else current[3 + index]
        after = found.branches.get(branch)
        if current is not None and before != after:
            _change(connection, entry, now, "branch", branch=branch, before=before, after=after)
    return True


def _link_set(links: Iterable[Sequence[Any]] | None) -> frozenset[tuple[int, str]]:
    """The link tags of a version as a set of `(epoch, tag)` (stored as a JSON list of pairs)."""
    return frozenset((int(epoch), str(tag)) for epoch, tag in links or ())


def _pull(connection: Connection, entry: Entry, found: Pull, now: datetime) -> bool:
    watch_id = entry.watch_id
    current = connection.execute(
        "SELECT id, state, class, draft, release, counted, ci, mergeable, review, fp, links FROM hub.repo_item"
        " WHERE watch_id = %s AND tag = %s AND superseded_at IS NULL FOR UPDATE",
        (watch_id, found.tag),
    ).fetchone()
    # new link tags alone (a key rotation: the executor computes them under every epoch, ADR-1035 section 5) are a new
    # version too, so the pull request keeps its task
    if (
        current is not None
        and tuple(current[1:-1]) == found.values()
        and _link_set(current[-1]) == _link_set(found.links)
    ):
        return False
    if current is None and found.state != "open":
        return False  # the end of a pull request the hub never held open: nothing to tell
    if current is not None:
        connection.execute("UPDATE hub.repo_item SET superseded_at = %s WHERE id = %s", (now, current[0]))
    pull_id = _new_id(now)
    connection.execute(
        "INSERT INTO hub.repo_item (id, org_id, watch_id, tag, at, state, class, draft, release, counted, ci,"
        " mergeable, review, fp, epoch, sealed, links)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            pull_id,
            entry.org_id,
            watch_id,
            found.tag,
            now,
            *found.values(),
            found.epoch,
            found.sealed,
            Jsonb([[epoch, tag] for epoch, tag in found.links]),
        ),
    )
    if current is None or current[1] != found.state:
        kind = "opened" if found.state == "open" else found.state
        _change(connection, entry, now, kind, tag=found.tag, pull_id=pull_id, after=found.pull_class)
    elif current[2] != found.pull_class:
        _change(
            connection, entry, now, "class", tag=found.tag, pull_id=pull_id, before=current[2], after=found.pull_class
        )
    return True


def report(
    connection: Connection,
    device: UUID,
    watch_id: UUID,
    found: Report,
    *,
    root_key: bytes,
    now: datetime,
    online_seconds: int,
) -> Reported:
    """`POST /v1/device/repo-overview/{watch}` (module docstring); `not_found` for an entry that is not active or
    whose reader the device is not."""
    row = connection.execute(
        "SELECT org_id, wg_id, read_error FROM hub.repo_watch WHERE id = %s AND removed_at IS NULL FOR UPDATE",
        (watch_id,),
    ).fetchone()
    if row is None or reader_of(connection, row[0], root_key, now, online_seconds) != device:
        raise HubError("not_found")
    org_id, wg_id = cast(UUID, row[0]), cast(UUID, row[1])
    epochs = _epochs(connection, wg_id)
    for index, pull in enumerate(found.pulls):
        # a body sealed, or a link tag made, under an epoch the workgroup does not have opens for nobody
        if pull.epoch not in epochs:
            raise HubError("params_invalid", detail={"pointers": [f"/pulls/{index}/epoch"]})
        if any(epoch not in epochs for epoch, _tag in pull.links):
            raise HubError("params_invalid", detail={"pointers": [f"/pulls/{index}/links"]})
    unchanged()  # the reader's report is its metadata (as the conflict watch's, ADR-608): `repo_change` is its record
    connection.execute(
        "UPDATE hub.repo_watch SET read_at = %s, read_error = %s, read_by = %s WHERE id = %s",
        (found.read_at, found.error, device, watch_id),
    )
    changed = row[2] != found.error
    if found.error is not None:
        return Reported(org_id, wg_id, changed)
    entry = Entry(org_id, watch_id)
    if found.snapshot is not None:
        changed = _snapshot(connection, entry, found.snapshot, now) or changed
    for pull in sorted(found.pulls, key=lambda item: item.tag):
        changed = _pull(connection, entry, pull, now) or changed
    return Reported(org_id, wg_id, changed)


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


IGNORED_OPEN = (
    "SELECT p.watch_id, p.tag, p.class, p.counted FROM hub.repo_ignore i JOIN hub.repo_item p"
    " ON p.watch_id = i.watch_id AND p.tag = i.tag AND p.superseded_at IS NULL AND p.state = 'open'"
    " WHERE i.user_id = %s AND i.removed_at IS NULL AND i.watch_id = ANY(%s::uuid[])"
)
"""The open pull requests `user` ignores: the person's active rows (index `repo_ignore_user`) joined with the current
version of each (`repo_item_current`), so the read stays one indexed step whatever the repository holds."""


def _ignored_open(connection: Connection, user: UUID, watch_ids: list[UUID]) -> dict[UUID, list[tuple[str, str, bool]]]:
    """Per entry the `(tag, class, counted)` of the open pull requests `user` ignores."""
    found: dict[UUID, list[tuple[str, str, bool]]] = {watch: [] for watch in watch_ids}
    if not watch_ids:
        return found
    rows = connection.execute(IGNORED_OPEN, (user, [str(watch) for watch in watch_ids])).fetchall()
    for watch, pull_tag, pull_class, counted in rows:
        found[cast(UUID, watch)].append((str(pull_tag), str(pull_class), bool(counted)))
    return found


def _leave_out(repo: dict[str, Any], ignored: list[tuple[str, str, bool]]) -> None:
    """Take the ignored pull requests out of a repository's counts (each count is the hub's figure of the counted
    ones) and name how many open ones the reader ignores."""
    figures = repo["counts"]
    for _tag, pull_class, counted in ignored:
        if counted:
            figures["open"] -= 1
            if pull_class in CLASS_COUNT:
                figures[CLASS_COUNT[pull_class]] -= 1
    repo["ignored"] = len(ignored)


def overview(
    connection: Connection,
    org: UUID,
    user: UUID,
    *,
    watch: UUID | None = None,
    pulls: bool = False,
    release: bool = False,
    ignored: bool = False,
) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/repo-overview` (module docstring); `not_found` for a `watch` the reader does not read. The
    pull requests `user` ignores are left out of the counts and of `pulls` (each pull request says `ignored` false),
    `ignored` per repository names how many open ones were left out; with `ignored` `pulls` lists only those (release or
    not, each `ignored` true)."""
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
    left_out = _ignored_open(connection, user, ids)
    repos = [_repo(row, counts[cast(UUID, row[0])], snapshots.get(cast(UUID, row[0]))) for row in rows]
    for repo in repos:
        _leave_out(repo, left_out[UUID(repo["id"])])
    totals = _zero()
    for repo in repos:
        for name, value in repo["counts"].items():
            totals[name] += value
    if pulls:
        for repo, row in zip(repos, rows, strict=True):
            mine = {pull_tag for pull_tag, _class, _counted in left_out[cast(UUID, row[0])]}
            if ignored:
                found = [
                    *_pulls(connection, cast(UUID, row[0]), cast(UUID, row[1]), False),
                    *_pulls(connection, cast(UUID, row[0]), cast(UUID, row[1]), True),
                ]
                repo["pulls"] = [{**item, "ignored": True} for item in found if item["tag"] in mine]
            else:
                found = _pulls(connection, cast(UUID, row[0]), cast(UUID, row[1]), release)
                repo["pulls"] = [{**item, "ignored": False} for item in found if item["tag"] not in mine]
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
    " WHERE c.watch_id = ANY(%s::uuid[]) AND NOT EXISTS (SELECT 1 FROM hub.repo_ignore i WHERE i.user_id = %s"
    " AND i.watch_id = c.watch_id AND i.tag = c.tag AND i.removed_at IS NULL)"
    f" AND {{after}} ORDER BY {AT_MS}, c.id LIMIT %s"
)
"""The changes of the reader's entries without those of the pull requests the reader ignores (a branch change has no
tag and always stays); filtered in the query, so a page, its cursor and `more` count only what the reader gets."""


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
    seen on, without the changes of the pull requests the reader ignores (`CHANGES`). The next page names the time and
    ID of the last change it got (`since`, `after`): one report writes many changes with the same time, so a page that
    ends inside them goes on with the rest."""
    readable = readable_wgs(connection, org, user)
    rows = connection.execute(
        "SELECT id, wg_id FROM hub.repo_watch WHERE org_id = %s AND removed_at IS NULL", (org,)
    ).fetchall()
    ids = [str(row[0]) for row in rows if row[1] in readable and (watch is None or row[0] == watch)]
    if watch is not None and not ids:
        raise HubError("not_found")
    cursor = (f"{AT_MS} > %s", (since,)) if after is None else (f"({AT_MS}, c.id) > (%s, %s)", (since, after))
    query = CHANGES.format(after=cursor[0])
    found = connection.execute(query, (ids, user, *cursor[1], CHANGES_MAX + 1)).fetchall() if ids else []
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


# -- the ignore list ---------------------------------------------------------------------------------------------------


def _readable_watch(connection: Connection, org: UUID, user: UUID, watch_id: UUID) -> UUID | None:
    """The workgroup of an active entry of the organization that `user` reads, None for any other."""
    row = connection.execute(
        "SELECT wg_id FROM hub.repo_watch WHERE id = %s AND org_id = %s AND removed_at IS NULL", (watch_id, org)
    ).fetchone()
    if row is None or not rights.can(connection, user, rights.WG_READ, wg_id=cast(UUID, row[0])):
        return None
    return cast(UUID, row[0])


def ignores(connection: Connection, org: UUID, user: UUID) -> list[dict[str, Any]]:
    """`GET /v1/orgs/{org}/repo-ignores`: the active rows of `user` whose entry is active and readable, oldest first."""
    readable = readable_wgs(connection, org, user)
    rows = connection.execute(
        "SELECT i.id, i.watch_id, i.tag, i.created_at, w.wg_id FROM hub.repo_ignore i JOIN hub.repo_watch w"
        " ON w.id = i.watch_id AND w.removed_at IS NULL WHERE i.org_id = %s AND i.user_id = %s"
        " AND i.removed_at IS NULL ORDER BY i.created_at, i.id",
        (org, user),
    ).fetchall()
    return [
        {"id": str(row[0]), "watch_id": str(row[1]), "tag": str(row[2]), "created_at": format_time(row[3])}
        for row in rows
        if row[4] in readable
    ]


@dataclass(frozen=True)
class Ignored:
    """The row of an ignored pull request, the workgroup of its entry and whether this call wrote or ended it."""

    id: UUID
    wg_id: UUID
    changed: bool


def add_ignore(
    connection: Connection, org: UUID, user: UUID, watch_id: UUID, *, pull_tag: str, now: datetime
) -> Ignored:
    """`user` ignores the pull request `pull_tag` of the entry: its active row when there is one already (`changed`
    false), else a new one; `not_found` for an entry that is not active in the organization or not readable,
    `quota_exceeded` beyond `IGNORE_MAX`."""
    wg = _readable_watch(connection, org, user, watch_id)
    if wg is None:
        raise HubError("not_found")
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.repo_ignore'), hashtext(%s))", (str(user),))
    current = connection.execute(
        "SELECT id FROM hub.repo_ignore WHERE user_id = %s AND watch_id = %s AND tag = %s AND removed_at IS NULL",
        (user, watch_id, pull_tag),
    ).fetchone()
    if current is not None:
        unchanged()  # an idempotent repeat: the row and its audit row are there already
        return Ignored(cast(UUID, current[0]), wg, False)
    # the quota counts the rows the person sees and can end - those `ignores` lists - never the rows of an entry that
    # was removed or that the person no longer reads
    if len(ignores(connection, org, user)) >= IGNORE_MAX:
        raise HubError("quota_exceeded")
    ignore_id = _new_id(now)
    connection.execute(
        "INSERT INTO hub.repo_ignore (id, org_id, user_id, watch_id, tag, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (ignore_id, org, user, watch_id, pull_tag, now),
    )
    return Ignored(ignore_id, wg, True)


def remove_ignore(connection: Connection, org: UUID, user: UUID, ignore_id: UUID, now: datetime) -> Ignored | None:
    """End an active row of `user` in the organization (the entry's workgroup), None when `user` has no such row."""
    row = connection.execute(
        "UPDATE hub.repo_ignore i SET removed_at = %s, removed_by = %s FROM hub.repo_watch w WHERE i.id = %s"
        " AND i.org_id = %s AND i.user_id = %s AND i.removed_at IS NULL AND w.id = i.watch_id RETURNING w.wg_id",
        (now, user, ignore_id, org, user),
    ).fetchone()
    return None if row is None else Ignored(ignore_id, cast(UUID, row[0]), True)
