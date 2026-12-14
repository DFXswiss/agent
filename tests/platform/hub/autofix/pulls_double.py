"""The double of the central pull request state's read functions (ADR-1088 I-5; `agent_hub.autofix.pulls.PullState`).

The unit suites of auto-fix run against this double; the adapter of ADR-1137's tables (`agent_hub.autofix.core_state`)
has its own suite, `test_core_state.py`, against real rows of `hub.core_*`. The double keeps its rows in memory: `put`
writes a pull request (raising its `version` like every write of the central state), `task` links a task to it (I-3,
ADR-1137's `core_pull_task`), `change` adds a row of the change feed (I-4), `install` sets what the hub knows of the
platform's App on an owner (I-6); `find` answers a pull request by repository and number.
Every read answers the shapes of I-5 and writes nothing.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from agent_hub.autofix import pulls as port
from agent_hub.crypto.ids import uuid7

HEAD = "1" * 40
HEAD2 = "2" * 40
BASE = "a" * 40
BASE2 = "b" * 40
AT = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)


class PullsDouble:
    """An in-memory `PullState` (module docstring)."""

    def __init__(self) -> None:
        self.rows: dict[UUID, port.Pull] = {}
        self.tasks: dict[UUID, list[port.PullTask]] = {}
        self.changes: dict[UUID, datetime] = {}
        self.installs: dict[int, bool | None] = {}
        self.operations: dict[UUID, tuple[str, int]] = {}

    def new(self, org: Any, wg: Any, **changes: Any) -> port.Pull:
        """A new open, consistent, conflicting pull request of a live repository (`changes` replace fields)."""
        pull = port.Pull(
            id=UUID(uuid7()),
            org_id=UUID(str(org)),
            wg_id=UUID(str(wg)),
            repo="dfxswiss/agent",
            repo_id=1001,
            number=len(self.rows) + 1,
            state="open",
            draft=False,
            head_repo="dfxswiss/agent",
            head_owner_id=4242,
            head_is_fork=False,
            maintainer_can_modify=True,
            head_ref="feature/x",
            head_sha=HEAD,
            base_ref="develop",
            base_sha=BASE,
            mergeable="conflict",
            mergeable_at=AT,
            base_tip=BASE,
            live=True,
            updated_at=AT,
            synced_at=AT,
            version=1,
        )
        pull = dataclasses.replace(pull, **changes)
        self.rows[pull.id] = pull
        return pull

    def put(self, pull: port.Pull, **changes: Any) -> port.Pull:
        """The central state writes the pull request: the changed fields, a version one higher."""
        found = dataclasses.replace(self.rows[pull.id], **changes)
        found = dataclasses.replace(found, version=found.version + 1)
        self.rows[pull.id] = found
        return found

    def task(self, pull: port.Pull, task: Any, role: str | None = "created", at: datetime = AT) -> None:
        """Link a task to the pull request (I-3): an involvement in `role`, or a link by the title (`role` None)."""
        source = "title" if role is None else "operation"
        self.tasks.setdefault(pull.id, []).append(port.PullTask(UUID(str(task)), role, source, at))

    def change(self, pull: port.Pull, at: datetime) -> None:
        """A row of the change feed for the pull request at `at` (I-4)."""
        self.changes[pull.id] = at

    def install(self, owner_id: int, installed: bool | None) -> None:
        self.installs[owner_id] = installed

    def operation(self, operation_id: Any, repo: str, number: int) -> None:
        """A task link of the central state that names the operation's pull request (`core_pull_task.operation_id`)."""
        self.operations[UUID(str(operation_id))] = (repo, number)

    # -- PullState

    def pulls(self, connection: Any, ids: Iterable[UUID]) -> dict[UUID, port.Pull]:
        return {pull_id: self.rows[pull_id] for pull_id in ids if pull_id in self.rows}

    def conflicting(self, connection: Any, *, limit: int) -> list[port.Pull]:
        found = [pull for pull in self.rows.values() if pull.consistent and pull.mergeable == "conflict" and pull.live]
        return sorted(found, key=lambda pull: str(pull.id))[:limit]

    def changed(self, connection: Any, *, since: datetime, limit: int) -> dict[UUID, datetime]:
        found = sorted((at, pull_id) for pull_id, at in self.changes.items() if at >= since)
        return {pull_id: at for at, pull_id in found[:limit]}

    def tasks_of(self, connection: Any, ids: Iterable[UUID]) -> dict[UUID, list[port.PullTask]]:
        return {pull_id: list(self.tasks[pull_id]) for pull_id in ids if pull_id in self.tasks}

    def find(self, connection: Any, org_id: UUID, refs: Iterable[tuple[str, int]]) -> dict[tuple[str, int], port.Pull]:
        wanted = set(refs)
        return {
            (pull.repo, pull.number): pull
            for pull in self.rows.values()
            if pull.org_id == org_id and (pull.repo, pull.number) in wanted
        }

    def installed(self, connection: Any, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]:
        assert app_slug == port.APP_SLUG
        return {owner: self.installs.get(owner) for owner in owner_ids}

    def elsewhere(self, connection: Any, pull_id: UUID, operation_ids: Iterable[UUID]) -> set[UUID]:
        pull = self.rows[pull_id]
        return {
            operation
            for operation in operation_ids
            if operation in self.operations and self.operations[operation] != (pull.repo, pull.number)
        }


@contextmanager
def bound() -> Iterator[PullsDouble]:
    """A fresh double bound as the central state for the block (ADR-1137's tables bound again after it)."""
    double = PullsDouble()
    port.bind(double)
    try:
        yield double
    finally:
        port.bind_default()
