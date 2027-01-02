"""The scene of the tests of the covered repositories (ADR-4518, `agent_hub.pulls.covered`): a real PostgreSQL, one hub
clock, the organization's scope as GitHub last answered it, and the rows of the hub these tests start from. Every
owner, repository and person is invented."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import MappingProxyType, SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import github_access
from agent_hub.dfx_app.provider import RepositoryFacts
from agent_hub.pulls import sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.covered import repos, store
from tests.platform.hub.conftest import FixedClock

ORG = "01a2742e-0000-7000-8000-0000000000aa"
OTHER_ORG = "01a2742e-0000-7000-8000-0000000000bb"
HOME = "home-org/core"
HEAD = "a" * 40
OTHER = "b" * 40

Connection = psycopg.Connection[Any]

BLOCKED = (
    "SELECT count(*) FROM unnest(%s::integer[]) AS worker(pid) WHERE %s = ANY(pg_catalog.pg_blocking_pids(worker.pid))"
)
"""How many of these backends wait for a lock the backend of that PID holds, by the database's own word of who blocks
whom. It reads the locks as they are now, also inside an open transaction of the asking connection."""


class Workers:
    """A pool as a job gets it, which keeps the backend of every connection it lends (`pids`)."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.pids: set[int] = set()

    @contextmanager
    def connection(self, *given: Any, **named: Any) -> Iterator[Connection]:
        with self.pool.connection(*given, **named) as connection:
            self.pids.add(connection.info.backend_pid)
            yield connection


def waits_for(asking: Connection, holder: int, workers: Collection[int]) -> bool:
    """Whether a backend of `workers` waits for a lock the backend `holder` holds (`BLOCKED`), asked on `asking`. Not
    whether anybody in the cluster waits for anything: a waiter of another test or of the server itself would answer
    that before the work under test took a lock."""
    row = asking.execute(BLOCKED, (list(workers), holder)).fetchone()
    return row is not None and row[0] > 0


def until_blocked(
    asking: Connection, holder: int, workers: Collection[int], thread: threading.Thread, what: str
) -> None:
    """Return once the work on `thread`, whose backends `workers` names as it takes them, waits for a lock the
    backend `holder` holds; fail when it ends without waiting or never does."""
    ends = time.monotonic() + 30
    while not waits_for(asking, holder, workers):
        assert time.monotonic() < ends, f"{what} never waited for the held row"
        assert thread.is_alive(), f"{what} ended without waiting for the held row"
        time.sleep(0.005)


class World:
    """One hub process with the database, the clock and what GitHub said of the installations of `ORG`."""

    def __init__(self, writer: Connection, pool: Any) -> None:
        self.writer = writer
        self.pool = pool
        self.clock = FixedClock()
        self.scope: github_access.Scope | None = github_access.Scope(ORG)
        self.facts: dict[str, RepositoryFacts] = {}
        self.context: Any = SimpleNamespace(pool=pool, clock=self.clock, config=SimpleNamespace())
        self.seq = 0

    # --- what the hub holds

    def hook(self, owner: str, *, kind: str = "owner", retired_at: datetime | None = None) -> UUID:
        found = uuid4()
        self.writer.execute(
            "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at, kind, app_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                found,
                owner,
                b"\x01" * 32,
                self.clock() - timedelta(days=9),
                uuid4(),
                retired_at,
                kind,
                None if kind == "owner" else 7,
            ),
        )
        return found

    def retire_hook(self, owner: str) -> None:
        self.writer.execute("UPDATE hub.github_hook SET retired_at = %s WHERE owner = %s", (self.clock(), owner))

    def core(self, *names: str, org: str = ORG) -> None:
        """The organization lists exactly these core repositories."""
        entries = tuple(CoreRepo(name, None, ("main",)) for name in names)
        with self.writer.transaction():
            sync.write_list(self.writer, org, entries, MappingProxyType({}), self.clock())

    def reach(self, *names: str, partial: bool = False, org: str = ORG) -> None:
        """GitHub answers now that the organization's installations reach these repositories; the synchronizer keeps
        it."""
        if org == ORG:
            assert self.scope is not None
            self.scope._publish(self.scope._number(), 0.0, (frozenset(names), partial))
        self.writer.execute(
            "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)"
            " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, read_at = EXCLUDED.read_at",
            (org, sorted(names), self.clock()),
        )

    def delivered(
        self,
        hook: UUID,
        repository: str | None,
        event: str = "push",
        action: str | None = None,
        *,
        github_id: int | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> None:
        """A stored delivery of the hook, whose body names GitHub's ID of the repository when one is given; `payload` is
        the whole body of a test that hands the delivery to the relay."""
        self.seq += 1
        found = {} if github_id is None else {"repository": {"id": github_id}}
        body = json.dumps(found if payload is None else payload).encode()
        self.writer.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers,"
            " body, size, digest, received_at) VALUES (%s, %s, %s, %s, %s, NULL, %s, %s, %s, %s, %s, %s)",
            (
                self.seq,
                f"d-{self.seq}",
                hook,
                event,
                action,
                repository,
                Jsonb({}),
                body,
                len(body),
                b"\x00" * 32,
                self.clock(),
            ),
        )

    def lend(self) -> set[int]:
        """From now on the jobs of this world take their connections from a pool that keeps the backend of each
        (`Workers`): the set of those backends, which grows as the jobs work."""
        lent = Workers(self.pool)
        self.context.pool = lent
        return lent.pids

    def pass_(self, seconds: float = 0) -> int:
        """One pass of the job `pulls.covered_repos`."""
        self.clock.advance(seconds)
        return repos.run_job(self.context)

    # --- what it says of them

    def one(self, sql: str, *params: Any) -> Any:
        row = self.writer.execute(sql, params).fetchone()
        assert row is not None
        return row

    def states(self, org: str = ORG) -> dict[str, str]:
        rows = self.writer.execute("SELECT full_name, state FROM hub.covered_repo WHERE org_id = %s", (org,)).fetchall()
        return {row[0]: row[1] for row in rows}

    def repo(self, name: str) -> store.Repo:
        (found,) = [repo for repo in store.named(self.writer, name) if str(repo.org_id) == ORG]
        return found

    def pull(self, number: int, columns: str) -> Any:
        return self.one(f"SELECT {columns} FROM hub.covered_pull WHERE number = %s", number)

    def countable(self) -> list[tuple[str, bool]]:
        found = repos.countable(self.writer, UUID(ORG), self.clock())
        return [(name, current) for name, _repo, current in found]

    def unreadable(self) -> list[tuple[str, str]]:
        return repos.unreadable(self.writer, UUID(ORG))

    def pending(self) -> list[tuple[str, str]]:
        return repos.pending(self.writer, UUID(ORG))

    # --- rows of the platform about a pull request

    def task(self, number: int = 1) -> UUID:
        """An open task whose ID begins with eight digits of its number."""
        found = UUID(f"{number:08x}-0000-7000-8000-000000000001")
        self.writer.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', now(), now(), now())",
            (found, ORG, ORG, ORG),
        )
        return found

    def recorded_pull(self, name: str, number: int, task: UUID, head: str = HEAD) -> UUID:
        """The platform's record of a pull request outside the core repositories."""
        found = uuid4()
        at = self.clock()
        self.writer.execute(
            "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
            " updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (found, ORG, ORG, name, number, head, task, at, at, at),
        )
        return found

    def review(self, pull: UUID, run: int, *, blockers: int = 0, head: str = HEAD, model: str = "model-a") -> None:
        """A review record of the platform about it."""
        self.writer.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 1, 'review', %s, %s, %s, %s, %s, 1,"
            " %s, %s, 0, 0)",
            (uuid4(), ORG, ORG, pull, head, uuid4(), uuid4(), self.clock(), run, [model], blockers),
        )

    def linked(self, name: str, number: int, task: UUID, tag: str) -> None:
        """An open link of the task to the pull request."""
        tag = tag * 42 + "A"
        self.writer.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
            " VALUES (%s, 1, %s, %s, %s, %s)",
            (ORG, tag, task, uuid4(), self.clock()),
        )
        self.writer.execute(
            "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
            " VALUES (%s, 1, %s, %s, %s, %s, 'device', %s)",
            (ORG, tag, ORG, name, number, self.clock()),
        )


def fact(**change: Any) -> RepositoryFacts:
    values: dict[str, Any] = {"github_id": 70, "private": True, "archived": False, "default_branch": "main"}
    return RepositoryFacts(**{**values, **change})
