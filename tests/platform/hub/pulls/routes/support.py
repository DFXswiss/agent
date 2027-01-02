"""Rows of the core pull requests for the read tests (ADR-1137 section 4), written as the reader of part 3 will write
them; IDs are UUIDv7 (the contracts accept only those)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation.hold import Hub
from agent_hub.pulls import counts
from agent_hub.pulls.redbranch import store
from tests.platform.hub.pulls.decisions import JUDGE, judge, settle
from tests.platform.hub.seeding import storing

SHA_A, SHA_B, SHA_C = "a" * 40, "b" * 40, "c" * 64


COUNTED = re.compile(r"(INTO|UPDATE) hub\.core_(repo|pull|pull_ignore|review)\b")
"""The statements after which the job `pulls.counts` counts again."""


def new_id(at: datetime) -> str:
    return uuid7(int(at.timestamp() * 1000))


def count(connection: Any, now: datetime, *, records: bool = False) -> int:
    """What the job `pulls.counts` stores of every organization; how many rows changed."""
    orgs = connection.execute(counts.ORGS).fetchall()
    return sum(len(counts.store(connection, org, now, records=records)) for (org,) in orgs)


class Seed:
    """Writes rows into the hub's tables with one pooled connection per call, whose commit does not wait for the disk
    (`storing`): a stall of the test machine's disk under the seed is no slow statement of the hub."""

    def __init__(self, pool: Any, org: str, now: datetime) -> None:
        self.pool, self.org, self.now = pool, org, now
        self._made = 0

    def id(self) -> str:
        """A UUIDv7 one millisecond after the previous one: rows sort in the order the test writes them."""
        self._made += 1
        return new_id(self.now + timedelta(milliseconds=self._made))

    def run(self, query: str, params: dict[str, Any]) -> None:
        with storing(self.pool) as connection:
            connection.execute(query, params)
            if COUNTED.search(query):
                count(connection, self.now)

    def count(self, *, records: bool = False) -> int:
        """What the job `pulls.counts` stores after a change a test made by a route or a statement of its own; how many
        rows changed. `run` does it for the seeded rows."""
        with storing(self.pool) as connection:
            return count(connection, self.now, records=records)

    def repo(self, full_name: str | None, *, alias: str | None = None, org: str | None = None, **values: Any) -> str:
        """A repository the hub reads (`reader` `ok`) unless the test says otherwise: what the hub cannot read holds
        every merge (`agent_hub.evaluation.hold.REBUILT`)."""
        reads = {} if full_name is None or "reader" in values else {"reader": "ok", "reconcile_seconds": 60}
        row = {
            **reads,
            "id": self.id(),
            "org_id": org or self.org,
            "full_name": full_name,
            "alias": alias,
            "listed_at": self.now,
            "read_error": None if full_name is not None else "alias_unmapped",
            **values,
        }
        self.insert("core_repo", row)
        return str(row["id"])

    def branch(self, repo: str, name: str, **values: Any) -> None:
        """A branch, with what the job of the verdicts stores on its repository for it (`redbranch.store.block`)."""
        self.insert(
            "core_branch",
            {"id": self.id(), "org_id": self.org, "repo_id": repo, "name": name, "listed_at": self.now, **values},
        )
        with storing(self.pool) as connection:
            store.block(connection, UUID(repo))

    def pull(self, repo: str, number: int, **values: Any) -> str:
        row: dict[str, Any] = {
            "id": self.id(),
            "org_id": self.org,
            "repo_id": repo,
            "number": number,
            "title": f"Pull {number}",
            "author": "someone",
            "draft": False,
            "state": "open",
            "base": "develop",
            "head": f"feature-{number}",
            "head_sha": SHA_A,
            "created_at": self.now - timedelta(days=1),
            "updated_at": self.now,
            "class": "waiting",
            "counted": True,
            "merge_ready": False,
            "release": False,
            "read_at": self.now,
            "written_by": "reconcile",
            **values,
        }
        self.insert("core_pull", row)
        return str(row["id"])

    def insert(self, table: str, row: dict[str, Any]) -> None:
        columns = ", ".join(row)
        values = ", ".join(f"%({name})s" for name in row)
        self.run(f"INSERT INTO hub.{table} ({columns}) VALUES ({values})", row)

    def judge(self, repo: str | None = None, number: int | None = None, **values: Any) -> None:
        """The stored merge decision of the pull requests (`tests.platform.hub.pulls.decisions`), or of those of
        `repo` and `number`, and what then holds each (`settle`)."""
        with storing(self.pool) as connection:
            connection.execute(JUDGE, judge(self.now, repo=repo, number=number, **values))
        self.settle()

    def settle(self, now: datetime | None = None, **hub: Any) -> int:
        """What the job `evaluation.hold` stores at `now` on a hub of the fields `hub` (`agent_hub.evaluation.hold.Hub`,
        by default one whose gates are open and whose executor merges); how many rows it changed."""
        with storing(self.pool) as connection:
            changed = settle(connection, now or self.now, Hub(**{"records": False, **hub}))
            count(connection, self.now, records=bool(hub.get("records")))
        return changed

    def child(self, task: str, wg: str, owner: str, state: str) -> None:
        """A subagent session of `task` below its main session, newer than it."""
        self.run(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state,"
            " created_at) SELECT %(id)s, %(task)s, %(org)s, %(wg)s, %(owner)s, s.id, 1, %(state)s, %(at)s"
            " FROM hub.session s WHERE s.task_id = %(task)s AND s.depth = 0",
            {
                "id": self.id(),
                "task": task,
                "org": self.org,
                "wg": wg,
                "owner": owner,
                "state": state,
                "at": self.now + timedelta(minutes=1),
            },
        )

    def task(self, wg: str, owner: str, state: str = "working", session: str | None = "working") -> str:
        task = self.id()
        self.run(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at,"
            " closed_at) VALUES (%(id)s, %(org)s, %(wg)s, %(owner)s, %(state)s, %(now)s, %(now)s, %(now)s,"
            " CASE WHEN %(state)s = 'closed' THEN %(now)s::timestamptz END)",
            {"id": task, "org": self.org, "wg": wg, "owner": owner, "state": state, "now": self.now},
        )
        if session is not None:
            self.run(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
                " VALUES (%(id)s, %(task)s, %(org)s, %(wg)s, %(owner)s, 0, %(state)s, %(now)s)",
                {
                    "id": self.id(),
                    "task": task,
                    "org": self.org,
                    "wg": wg,
                    "owner": owner,
                    "state": session,
                    "now": self.now,
                },
            )
        return task
