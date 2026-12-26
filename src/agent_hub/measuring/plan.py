"""The start of a measuring run and the plan of its VMs (ADR-2852), from what the hub keeps of a core repository: the
head of develop (`hub.core_branch`, ADR-1137) and its two lists there (`hub.core_list_row`, ADR-2784).

- `repositories`: the measured repositories (`agent_hub.measuring.repositories`) an organization lists.
- `begin`: starts a run of one of them or of all, or joins the one under way.
- `vms`: one VM per test run with the cores and the time of its last run, one per batch of endpoints.
- `plan_waiting`: the job `measuring.plan`, which plans the started runs one by one, outside of any request.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import vm_size
from agent_hub.db.pool import transaction
from agent_hub.measuring import repositories as config
from agent_hub.measuring import rules, store
from agent_hub.pulls.lists import TESTS, TIMES

BRANCH = "develop"
TIME_CORES = 2
"""The cores of a VM that measures endpoints one after the other."""
DEFAULT_CORES = 4
UNKNOWN_SECONDS = 1800.0
"""The time of a test run that has none yet: early in the order, because it may be a long one."""
NOT_READ = "not_read"
"""The reason of a start that gave no run: the hub does not know the head of develop yet."""

_REPOSITORIES = (
    "SELECT r.id, r.full_name, r.alias, b.head_sha FROM hub.core_repo r"
    " LEFT JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = 'develop' AND b.unlisted_at IS NULL"
    " WHERE r.org_id = %s AND r.unlisted_at IS NULL AND r.coordinated"
    " AND (r.full_name = ANY(%s) OR 'alias:' || r.alias = ANY(%s)) ORDER BY r.listed_at, r.id"
)


@dataclass(frozen=True)
class Listed:
    """A measured repository of an organization, with the head of its develop as the hub last read it."""

    id: UUID
    full_name: str | None
    alias: str | None
    head: str | None

    @property
    def named(self) -> dict[str, str | None]:
        return {"repo": self.full_name, "alias": self.alias}


@dataclass(frozen=True)
class Outcome:
    """What a start gave for one repository: the run, or the reason there is none."""

    repository: Listed
    started: store.Started | None

    @property
    def described(self) -> dict[str, Any]:
        run = self.started
        return {
            **self.repository.named,
            "id": None if run is None else str(run.run_id),
            "joined": run is not None and run.joined,
            "reason": NOT_READ if run is None else None,
        }


def repositories(connection: store.Connection, org_id: UUID, name: str | None = None) -> list[Listed]:
    """The measured repositories the organization lists; with `name` (`owner/name` in any case, or the alias) that one
    alone."""
    keys = [repo.key for repo in config.measured()]
    rows = connection.execute(_REPOSITORIES, (org_id, keys, keys)).fetchall()
    found = [Listed(*row) for row in rows]
    return found if name is None else [repo for repo in found if name.lower() in (repo.full_name, repo.alias)]


def begin(connection: store.Connection, org_id: UUID, name: str | None, person: UUID, now: datetime) -> list[Outcome]:
    """Start a run of every measured repository of the organization by hand, or of the one named."""
    return [
        Outcome(
            repo,
            None
            if repo.head is None
            else store.start(connection, org_id=org_id, repo_id=repo.id, head=repo.head, now=now, person=person),
        )
        for repo in repositories(connection, org_id, name)
    ]


def _cores(cores: int | None) -> int:
    """The smallest VM with the cores a test run had last, at most the largest one."""
    wanted = cores or DEFAULT_CORES
    return next((size for size in vm_size.ALL_SIZES if size >= wanted), vm_size.ALL_SIZES[-1])


def vms(
    repository: config.Repository, rows: Sequence[tuple[str, str, float | None, int | None]]
) -> list[store.Planned]:
    """The VMs of a run from the rows `(list, entry, duration, cores)` of its two lists."""
    tests = [
        store.Planned(rules.TEST, _cores(cores), duration or UNKNOWN_SECONDS, ((TESTS, entry),))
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


def _plan(connection: store.Connection, now: datetime) -> bool:
    """Plan the oldest run that waits for it; False when none does."""
    run = connection.execute(
        "SELECT m.id, m.repo_id, r.full_name, r.alias FROM hub.measuring_run m JOIN hub.core_repo r ON r.id = m.repo_id"
        " WHERE m.ended_at IS NULL AND m.state = %s ORDER BY m.created_at, m.id LIMIT 1",
        (rules.LISTING,),
    ).fetchone()
    if run is None:
        return False
    run_id, repo_id, full_name, alias = run
    named = next((repo for repo in config.measured() if repo.key in (full_name, f"alias:{alias}")), None)
    rows = connection.execute(
        "SELECT list, entry, duration, cores FROM hub.core_list_row"
        " WHERE repo_id = %s AND branch = %s AND gone_at IS NULL ORDER BY list, entry",
        (repo_id, BRANCH),
    ).fetchall()
    # a repository that left the file since the start has no VM, as one without a row
    store.planned(connection, run_id, [] if named is None else vms(named, rows), now)
    return True


def plan_waiting(context: Any) -> int:
    """The job `measuring.plan`: every run that waits for its plan, each in a transaction of its own."""
    count = 0
    while True:
        with transaction(context.pool) as connection:
            if not _plan(connection, context.clock()):
                return count
        count += 1
