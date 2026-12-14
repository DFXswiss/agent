"""The port of auto-fix to the hub's central pull request state (ADR-1088, "Interface with the hub's central pull
request state", I-5; task `01a273cf`, ADR-1137).

The central state is no module of the base yet, and #1088 imports no unmerged module at runtime. So auto-fix reads it
only through this port: `PullState` is the read side of I-5 as a protocol, `Pull` its row. The wiring pull request
(ADR-1088 "How it lands", step 2) binds the central state's store with `bind` at the hub's start; the tests bind the
double `tests/platform/hub/autofix/pulls_double.py`.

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
    wg_id: UUID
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


class PullState(Protocol):
    """The read functions of I-5; each runs in the caller's connection and transaction and writes nothing."""

    def pulls(self, connection: Connection, ids: Iterable[UUID]) -> dict[UUID, Pull]: ...

    def conflicting(self, connection: Connection, *, limit: int) -> list[Pull]: ...

    def pull_of_link(self, connection: Connection, links: Iterable[Link]) -> dict[Link, UUID]: ...

    def links_of(self, connection: Connection, ids: Iterable[UUID]) -> dict[UUID, list[Link]]: ...

    def installed(self, connection: Connection, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]: ...


_lock = threading.Lock()
_state: dict[str, Any] = {"bound": None, "told": False}


def bind(state: PullState | None) -> None:
    """Bind the central state's store (None unbinds it)."""
    with _lock:
        _state["bound"] = state
        _state["told"] = False


def bound() -> PullState | None:
    """The bound central state, None while nothing is bound; the first unbound call logs it once."""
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
