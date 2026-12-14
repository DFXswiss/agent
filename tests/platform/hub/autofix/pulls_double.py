"""The double of the central pull request state's read functions (ADR-1088 I-5; `agent_hub.autofix.pulls.PullState`).

The real store (task `01a273cf`, ADR-1137) is not merged; auto-fix is built and tested against this double, and the
wiring pull request runs the same tests against the real store. The double keeps its rows in memory: `put` writes a pull
request (raising its `version` like the central state's every write), `link` maps a task's link to it (I-3), `install`
sets what the hub knows of the platform's App on an owner (I-6). Every read answers the shapes of I-5, writes nothing.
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
        self.links: dict[UUID, list[port.Link]] = {}
        self.installs: dict[int, bool | None] = {}
        self.calls: list[str] = []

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

    def link(self, pull: port.Pull, wg: Any, epoch: int, tag: str) -> None:
        """Map the link `(wg, epoch, tag)` of a task to the pull request (I-3)."""
        self.links.setdefault(pull.id, []).append((UUID(str(wg)), epoch, tag))

    def install(self, owner_id: int, installed: bool | None) -> None:
        self.installs[owner_id] = installed

    # -- PullState

    def pulls(self, connection: Any, ids: Iterable[UUID]) -> dict[UUID, port.Pull]:
        self.calls.append("pulls")
        return {pull_id: self.rows[pull_id] for pull_id in ids if pull_id in self.rows}

    def conflicting(self, connection: Any, *, limit: int) -> list[port.Pull]:
        self.calls.append("conflicting")
        found = [pull for pull in self.rows.values() if pull.consistent and pull.mergeable == "conflict" and pull.live]
        return sorted(found, key=lambda pull: str(pull.id))[:limit]

    def pull_of_link(self, connection: Any, links: Iterable[port.Link]) -> dict[port.Link, UUID]:
        self.calls.append("pull_of_link")
        wanted = set(links)
        return {link: pull_id for pull_id, found in self.links.items() for link in found if link in wanted}

    def links_of(self, connection: Any, ids: Iterable[UUID]) -> dict[UUID, list[port.Link]]:
        self.calls.append("links_of")
        return {pull_id: list(self.links[pull_id]) for pull_id in ids if pull_id in self.links}

    def installed(self, connection: Any, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]:
        self.calls.append("installed")
        assert app_slug == port.APP_SLUG
        return {owner: self.installs.get(owner) for owner in owner_ids}


@contextmanager
def bound() -> Iterator[PullsDouble]:
    """A fresh double bound as the central state for the block (unbound after it)."""
    double = PullsDouble()
    port.bind(double)
    try:
        yield double
    finally:
        port.bind(None)
