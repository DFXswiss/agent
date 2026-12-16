"""The port of auto-fix to the hub's central pull request state (ADR-1088, "Interface with the hub's central pull
request state", I-1 to I-7; task `01a273cf`, ADR-1137).

Auto-fix reads the central state only through this port: `PullState` is the read side as a protocol (I-5, and
`elsewhere` for the refusals of section 8), `Pull` a pull request, `PullTask` one task link of it. The hub binds the
adapter of ADR-1137's tables, `core_state.CoreState`, by default (`bound`); the tests bind the double
`tests/platform/hub/autofix/pulls_double.py`, and `bind(None)` unbinds.

While nothing is bound, auto-fix acts on nothing: `bound()` is None, the decider, the sweep and the reads skip, and the
hub logs once that the feature waits for the central state (`unbound_once`). It never falls back to a device's read
(I-7).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
Link = tuple[UUID, int, str]
"""A link of a task to a pull request: `(wg_id, epoch, tag)` of `hub.pr_link`."""
APP_SLUG = "dfx-agent"
"""The platform's GitHub App whose installation on a fork's owner makes the fork writable (I-6)."""
LOG = logging.getLogger("agent_hub.autofix")


@dataclass(frozen=True)
class Pull:
    """One pull request of the central state (I-1, I-5)."""

    id: UUID
    org_id: UUID
    wg_id: UUID | None
    """The workgroup of the pull request's responsible task (ADR-1137 keeps no workgroup); None without a task."""
    repo: str
    repo_id: int
    number: int
    state: str
    draft: bool
    head_repo: str | None
    head_owner_id: int | None
    head_is_fork: bool
    maintainer_can_modify: bool
    head_ref: str
    head_sha: str
    base_ref: str
    base_sha: str
    mergeable: str
    mergeable_at: datetime | None
    base_tip: str | None
    live: bool
    updated_at: datetime
    synced_at: datetime
    version: int

    @property
    def consistent(self) -> bool:
        """The row is open, GitHub's answer is known and it refers to the base branch's current tip (I-2)."""
        return self.state == "open" and self.mergeable != "unknown" and self.base_sha == self.base_tip


@dataclass(frozen=True)
class PullTask:
    """One task link of a pull request (I-3; a row of ADR-1137's `hub.core_pull_task`): the task, the role of the
    involvement that made it (`created`, `pushed`, ..., None for a link by the title), its source and time."""

    task_id: UUID
    role: str | None
    source: str
    at: datetime


class PullState(Protocol):
    """The read functions of I-5; each runs in the caller's connection and transaction and writes nothing."""

    def pulls(self, connection: Connection, ids: Iterable[UUID]) -> dict[UUID, Pull]: ...

    def conflicting(self, connection: Connection, *, limit: int) -> list[Pull]: ...

    def changed(self, connection: Connection, *, since: datetime, limit: int) -> dict[UUID, datetime]: ...

    def tasks_of(self, connection: Connection, ids: Iterable[UUID]) -> dict[UUID, list[PullTask]]: ...

    def find(
        self, connection: Connection, org_id: UUID, refs: Iterable[tuple[str, int]]
    ) -> dict[tuple[str, int], Pull]: ...

    def installed(self, connection: Connection, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]: ...

    # `elsewhere`: those of `operation_ids` a task link of the central state names for another pull request than
    # `pull_id` (another repository or number); an operation it links to no pull request is not among them
    def elsewhere(self, connection: Connection, pull_id: UUID, operation_ids: Iterable[UUID]) -> set[UUID]: ...


_lock = threading.Lock()
_DEFAULT = object()
_state: dict[str, Any] = {"bound": _DEFAULT, "told": False}


def bind(state: PullState | None) -> None:
    """Bind a central state's reads (None unbinds them)."""
    with _lock:
        _state["bound"] = state
        _state["told"] = False


def bind_default() -> None:
    """Bind ADR-1137's tables again, as at the hub's start (`bound`)."""
    with _lock:
        _state["bound"] = _DEFAULT
        _state["told"] = False


def bound() -> PullState | None:
    """The bound central state - ADR-1137's tables (`core_state.CoreState`) unless another was bound - and None while
    nothing is bound; the first unbound call logs it once."""
    if _state["bound"] is _DEFAULT:
        from .core_state import CoreState  # noqa: PLC0415 - the adapter imports this module

        bind(CoreState())
    found: PullState | None = _state["bound"]
    if found is None:
        unbound_once()
    return found


def unbound_once() -> None:
    """Log once per binding that auto-fix acts on nothing until the central state is bound (I-7)."""
    with _lock:
        if _state["told"]:
            return
        _state["told"] = True
    LOG.info("auto_fix_conflicts: the central pull request state is not bound; nothing is decided (ADR-1088 I-7)")
