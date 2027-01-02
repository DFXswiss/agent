"""The start of a measuring run and the plan of its VMs (ADR-2852), from what the hub keeps of a core repository: the
head of develop whose lists it knows (`hub.core_branch.lists_sha`, ADR-1137) and these two lists
(`hub.core_list_row`, ADR-2784).

- `repositories`: the measured repositories (`agent_hub.measuring.repositories`) an organization lists.
- `measured`: those of all organizations, for the job of the night.
- `start`: starts a run of one of them by hand or for a night (`agent_hub.measuring.night`), or joins the one under way;
  `begin` does it by hand for one of them or for all.
- `vms`: one VM per test run with the cores and the time of its last run, one per batch of endpoints.
- `plan_waiting`: the job `measuring.plan`, which plans the started runs one by one, outside of any request. A run
  measures the head of develop the hub knew with its lists at the start, and is planned from the lists of exactly
  that commit: it keeps their blob IDs, and it fails when the hub holds other lists before it is planned.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import repo_names, signals, vm_size
from agent_hub.db.pool import transaction
from agent_hub.measuring import repositories as config
from agent_hub.measuring import rules, settings, store
from agent_hub.pulls.lists import LISTS, TESTS, TIMES, mark

BRANCH = "develop"
TIME_CORES = 2
"""The cores of a VM that measures endpoints one after the other."""
DEFAULT_CORES = 4
UNKNOWN_SECONDS = 1800.0
"""The time of a test run that has none yet: early in the order, because it may be a long one."""
NOT_READ = "not_read"
"""The reason of a start that gave no run: the hub does not know the newest head of develop or its lists yet, or the
head of develop of a repository beside it."""
NO_TASK = "no_task"
"""The reason of a start that gave no run: the organization has set no task for its measuring runs."""
NOT_MEASURED = "not_measured"
LISTS_NOT_READ = "lists_not_read"
LISTS_MOVED = "lists_moved"
"""The reason of a run whose lists changed on develop before the hub planned it; the next start measures them."""
LISTS_REFUSED = "lists_refused"
"""The reason of a run with a list this hub refused (`agent_hub.pulls.lists.refuse`): it does not read that file again,
so only a push that changes the file, or a hub that reads by other rules, gives the repository a run."""
LISTS_WITHIN = timedelta(minutes=15)
"""How long a run waits for the hub to hold the lists of its commit: the reader asks for the content of a
changed list at most every five minutes."""

_REPOSITORIES = (
    "SELECT r.id, r.full_name, r.alias, CASE WHEN b.head_sha = b.lists_sha THEN b.lists_sha END,"
    " ARRAY(SELECT l.seen_sha FROM hub.core_list l"
    " WHERE l.repo_id = r.id AND l.branch = 'develop' AND l.list = ANY(%s) AND l.seen_sha IS NOT NULL"
    " AND l.failed_at IS NULL ORDER BY l.list),"
    " (SELECT m.id FROM hub.measuring_run m WHERE m.repo_id = r.id AND m.ended_at IS NULL)"
    " FROM hub.core_repo r"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = 'develop' AND b.unlisted_at IS NULL"
    " WHERE r.org_id = %s AND r.unlisted_at IS NULL AND r.coordinated"
    " AND (r.full_name = ANY(%s) OR 'alias:' || r.alias = ANY(%s)) ORDER BY r.listed_at, r.id"
)


_BESIDE = (
    "SELECT r.id, b.head_sha FROM hub.core_repo r"
    " JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = 'develop' AND b.unlisted_at IS NULL"
    " WHERE r.org_id = %s AND r.unlisted_at IS NULL AND r.coordinated AND b.head_sha IS NOT NULL"
    " AND (r.full_name = ANY(%s) OR 'alias:' || r.alias = ANY(%s)) ORDER BY r.listed_at, r.id"
)


@dataclass(frozen=True)
class Listed:
    """A measured repository of an organization, with the newest head of its develop, the blob IDs of the lists there
    and the run under way. The pull reader keeps a head and its lists together; `head` is None while the hub knows a
    push the reader has not followed yet, whose lists are not known. A push that does not begin at the kept head, as
    after a lost delivery, moves the head only at the reader's next read: until then `head` is the one before it."""

    id: UUID
    full_name: str | None
    alias: str | None
    head: str | None
    lists: list[str]
    running: UUID | None

    @property
    def named(self) -> dict[str, str | None]:
        return {"repo": self.full_name, "alias": self.alias}


@dataclass(frozen=True)
class Outcome:
    """What a start gave for one repository: the run, or the reason there is none."""

    repository: Listed
    started: store.Started | None
    reason: str | None = None

    @property
    def described(self) -> dict[str, Any]:
        run = self.started
        return {
            **self.repository.named,
            "id": None if run is None else str(run.run_id),
            "joined": run is not None and run.joined,
            "reason": self.reason,
        }


def _keys(keys: Sequence[str]) -> list[str]:
    """The keys of the file with the name a renamed repository has now."""
    return [repo_names.listed(key, keys) for key in keys]


def repositories(connection: store.Connection, org_id: UUID, name: str | None = None) -> list[Listed]:
    """The measured repositories the organization lists; with `name` (`owner/name` in any case, or the alias) that one
    alone."""
    keys = _keys([repo.key for repo in config.measured()])
    rows = connection.execute(_REPOSITORIES, (list(LISTS), org_id, keys, keys)).fetchall()
    found = [Listed(*row) for row in rows]
    if name is None:
        return found
    wanted = repo_names.present(name)
    return [repo for repo in found if wanted in (repo.full_name, repo.alias)]


def measured(connection: store.Connection) -> list[tuple[UUID, UUID]]:
    """Every measured repository `(organization, repository)` of all organizations that list one, also of those without
    a setting."""
    keys = _keys([repo.key for repo in config.measured()])
    rows = connection.execute(
        "SELECT r.org_id, r.id FROM hub.core_repo r WHERE r.unlisted_at IS NULL AND r.coordinated"
        " AND (r.full_name = ANY(%s) OR 'alias:' || r.alias = ANY(%s)) ORDER BY r.org_id, r.listed_at, r.id",
        (keys, keys),
    ).fetchall()
    return [(row[0], row[1]) for row in rows]


def _configured(full_name: str | None, alias: str | None) -> config.Repository | None:
    known = {repo.key: repo for repo in config.measured()}
    found = None if full_name is None else repo_names.entry(known, full_name)
    return known.get(f"alias:{alias}") if found is None else found


def _beside(connection: store.Connection, org_id: UUID, repo: Listed) -> list[tuple[UUID, str]] | None:
    """The repositories the measured one needs beside it (`config.Repository.beside`) with the head of their develop;
    None while the hub does not know one of them."""
    named = _configured(repo.full_name, repo.alias)
    keys = [] if named is None else _keys(named.beside)
    if not keys:
        return []
    rows = connection.execute(_BESIDE, (org_id, keys, keys)).fetchall()
    return [(row[0], row[1]) for row in rows] if len(rows) == len(keys) else None


def start(
    connection: store.Connection,
    org_id: UUID,
    repo: Listed,
    now: datetime,
    *,
    person: UUID | None = None,
    night: date | None = None,
) -> Outcome:
    """Start a run of one repository by hand (`person`), for a night or, without both, to renew rows before they are too
    old (`agent_hub.measuring.renewal`); none while the organization has set no task its VMs belong to
    (`agent_hub.measuring.settings`). A run under way is joined first: it needs neither the task nor the lists of a
    newer head."""
    if repo.running is not None:
        return Outcome(repo, store.Started(repo.running, joined=True))
    if settings.read(connection, org_id) is None:
        return Outcome(repo, None, NO_TASK)
    beside = _beside(connection, org_id, repo)
    if repo.head is None or len(repo.lists) != len(LISTS) or beside is None:
        return Outcome(repo, None, NOT_READ)
    started = store.start(
        connection,
        org_id=org_id,
        repo_id=repo.id,
        head=repo.head,
        lists=repo.lists,
        now=now,
        person=person,
        night=night,
        beside=beside,
    )
    return Outcome(repo, started)


def ready(connection: store.Connection, org_id: UUID, repo: Listed) -> bool:
    """Whether a run of the repository could start and be planned now, but for one under way."""
    if settings.read(connection, org_id) is None or repo.head is None:
        return False
    return _beside(connection, org_id, repo) is not None and held(connection, repo.id, repo.lists) is None


def unread(connection: store.Connection, org_id: UUID, repo_id: UUID, night: date, now: datetime) -> bool:
    """Keep a night whose run could not start (`NOT_READ`) as a failed run at the last head of develop the hub knows, so
    that it is seen; False when the hub knows none or the night has its run."""
    head = connection.execute(
        "SELECT head_sha FROM hub.core_branch WHERE repo_id = %s AND name = %s AND unlisted_at IS NULL",
        (repo_id, BRANCH),
    ).fetchone()
    if head is None or head[0] is None:
        return False
    run = store.start(connection, org_id=org_id, repo_id=repo_id, head=head[0], lists=[], now=now, night=night)
    return not run.joined and store.unplanned(connection, run.run_id, LISTS_NOT_READ, now)


def begin(connection: store.Connection, org_id: UUID, name: str | None, person: UUID, now: datetime) -> list[Outcome]:
    """Start a run of every measured repository of the organization by hand, or of the one named."""
    return [start(connection, org_id, repo, now, person=person) for repo in repositories(connection, org_id, name)]


def _cores(cores: int | None, least: int) -> int:
    """The smallest VM with the cores a test run had last and the fewest of its repository, at most the largest one."""
    wanted = max(cores or DEFAULT_CORES, least)
    return next((size for size in vm_size.ALL_SIZES if size >= wanted), vm_size.ALL_SIZES[-1])


def vms(
    repository: config.Repository, rows: Sequence[tuple[str, str, float | None, int | None]]
) -> list[store.Planned]:
    """The VMs of a run from the rows `(list, entry, duration, cores)` of its two lists."""
    tests = [
        store.Planned(
            rules.TEST,
            _cores(cores, repository.fewest_cores(entry)),
            UNKNOWN_SECONDS if duration is None else duration,
            ((TESTS, entry),),
        )
        for name, entry, duration, cores in rows
        if name == TESTS
    ]
    entries = sorted(entry for name, entry, *_ in rows if name == TIMES)
    size = repository.endpoints_per_vm
    batches = [entries[at : at + size] for at in range(0, len(entries), size)]
    return tests + [
        store.Planned(
            rules.TIME,
            TIME_CORES,
            float(len(batch) * repository.seconds_per_endpoint),
            tuple((TIMES, entry) for entry in batch),
        )
        for batch in batches
    ]


@dataclass(frozen=True)
class Waiting:
    """A run that waits for its plan."""

    id: UUID
    repo_id: UUID
    full_name: str | None
    alias: str | None
    created_at: datetime
    lists: list[str]


def unheld(connection: store.Connection, org_id: UUID, repo: Listed) -> str | None:
    """Why the hub does not hold what a run of the repository begins with, None when it does: `LISTS_REFUSED`, or
    `LISTS_NOT_READ` while it does not know the newest head of develop, that of a repository beside it, or their lists.
    It only looks and takes no lock."""
    reason = held(connection, repo.id, repo.lists, locks=False)
    if reason is None and repo.head is not None and _beside(connection, org_id, repo) is not None:
        return None
    return LISTS_REFUSED if reason == LISTS_REFUSED else LISTS_NOT_READ


def held(connection: store.Connection, repo_id: UUID, lists: list[str], *, locks: bool = True) -> str | None:
    """Whether the hub holds the rows of these lists of a repository, read by its own rules
    (`agent_hub.pulls.lists.mark`): None when it does, else the reason of a run that waited for them too long, or one
    no wait changes: `LISTS_MOVED` and `LISTS_REFUSED`. `lists` lacks a list the hub has not read (`_REPOSITORIES`),
    which is no change of the lists: `LISTS_NOT_READ`.

    The reader keeps the blob IDs of the lists with the head they belong to, and the rows of a list with its ID in
    another transaction (`agent_hub.pulls.reader`); both write the row of the list. This transaction holds these rows,
    so until it ends the IDs and the rows it reads belong together. It skips a row that is held, so it never waits.
    Without `locks` it holds none, for a caller that plans nothing (`unheld`)."""
    kept = connection.execute(
        "SELECT seen_sha, blob_sha, failed_at IS NOT NULL, refused_sha FROM hub.core_list"
        " WHERE repo_id = %s AND branch = %s AND list = ANY(%s) ORDER BY list"
        + (" FOR SHARE SKIP LOCKED" if locks else ""),
        (repo_id, BRANCH, list(LISTS)),
    ).fetchall()
    if len(kept) != len(LISTS) or len(lists) != len(LISTS):
        return LISTS_NOT_READ
    if [row[0] for row in kept] != lists:
        return LISTS_MOVED
    # every ID is there: they are those of `lists`
    lacking = [(mark(seen), failed, refused) for seen, blob, failed, refused in kept if failed or mark(seen) != blob]
    if any(not failed and own == refused for own, failed, refused in lacking):
        return LISTS_REFUSED
    return LISTS_NOT_READ if lacking else None


def _plan(
    connection: store.Connection, run: Waiting, now: datetime, only: Collection[tuple[str, str]] | None = None
) -> bool:
    """Plan one run, of every row or of `only` these `(list, entry)`; False while its lists are not there."""
    named = _configured(run.full_name, run.alias)
    if named is None:  # it left the file since the start
        return store.unplanned(connection, run.id, NOT_MEASURED, now)
    reason = held(connection, run.repo_id, run.lists)
    if reason is not None:
        ends = reason in (LISTS_MOVED, LISTS_REFUSED) or now - run.created_at >= LISTS_WITHIN
        return ends and store.unplanned(connection, run.id, reason, now)
    rows = connection.execute(
        "SELECT list, entry, duration, cores FROM hub.core_list_row"
        " WHERE repo_id = %s AND branch = %s AND gone_at IS NULL ORDER BY list, entry",
        (run.repo_id, BRANCH),
    ).fetchall()
    chosen = rows if only is None else [row for row in rows if (row[0], row[1]) in only]
    return store.planned(connection, run.id, vms(named, chosen), now)


def _waiting(connection: store.Connection, run_id: UUID | None = None) -> list[Waiting]:
    """The runs that wait for their plan, or that one."""
    rows = connection.execute(
        "SELECT m.id, m.repo_id, r.full_name, r.alias, m.created_at, m.lists FROM hub.measuring_run m"
        " JOIN hub.core_repo r ON r.id = m.repo_id WHERE m.ended_at IS NULL AND m.state = %s"
        " AND (%s::uuid IS NULL OR m.id = %s) ORDER BY m.created_at, m.id",
        (rules.LISTING, run_id, run_id),
    ).fetchall()
    return [Waiting(*row) for row in rows]


def plan_run(
    connection: store.Connection, run_id: UUID, now: datetime, only: Collection[tuple[str, str]] | None = None
) -> bool:
    """Plan the run its caller started in the same transaction, of every row or of `only` these; False while its lists
    are not there. A run of some rows is planned here alone: `plan_waiting` plans every row."""
    return all(_plan(connection, run, now, only) for run in _waiting(connection, run_id))


def plan_waiting(context: Any) -> int:
    """The job `measuring.plan`: every run that waits for its plan, each in a transaction of its own; the number of
    runs that left `listing`."""
    with transaction(context.pool) as connection:
        found = _waiting(connection)
    count = 0
    for run in found:
        with transaction(context.pool) as connection:
            left = _plan(connection, run, context.clock())
        if left:
            signals.emit(rules.MOVED, run_id=run.id)
        count += left
    return count
