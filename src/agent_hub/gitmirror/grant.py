"""The ticket for the Git mirror in the answer of a registration (ADR-4717).

A runner names the repository of a `github.checkout`, `github.bundle` or `github.merge_base` that passed its local
checks in plaintext (`git_mirror: {"repo": "owner/name"}`, `GitMirrorFacts`), only toward a hub of `limits.api` 24 that
says `limits.git_mirror` (`published`). Those local checks ask GitHub, with the identity's own token, whether the
identity may read the repository; the hub adds nothing to that and takes nothing from it.

The hub answers `git_mirror: {"url", "ticket"}` (`answer`) only when all of these hold, and nothing otherwise, so the
device reads from GitHub:

- the mirror's origin is configured;
- the operation is accepted, of one of `TYPES`, and names its repository;
- the registering device is a platform device - its kind was read with its key, before the request;
- the repository is covered (`agent_hub.config.GitMirror.repos`), public or not.

The answer costs one signature (`agent_hub.gitmirror.ticket`): no database statement and no request. The route adds it
after the commit, so no lock is held for it, and a repetition of the registration gets a fresh ticket the same way.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import StringConstraints

from agent_core.signing import HubSigner
from agent_hub.auth.fields import Strict
from agent_hub.config import GitMirror
from agent_hub.gitmirror import ticket
from agent_hub.models.dfx import PLATFORM

TYPES = frozenset({"github.checkout", "github.bundle", "github.merge_base"})
"""The types that read whole commits by their SHA, whose registration may name the fact."""
FIELD = "git_mirror"
"""The field of the registration, of its answer and of the device state's `limits`."""


class GitMirrorFacts(Strict):
    """`git_mirror` of a registration (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]


def published(mirror: GitMirror | None, kind: object) -> bool:
    """Whether a device of `kind` may be answered a ticket at all: what `limits.git_mirror` says, so a runner names no
    repository to a hub that would do nothing with the name."""
    return mirror is not None and kind == PLATFORM


def answer(
    mirror: GitMirror | None,
    signer: HubSigner,
    facts: GitMirrorFacts | None,
    decided: Mapping[str, Any],
    *,
    device: UUID,
    kind: object,
    operation: str,
    now: datetime,
) -> dict[str, Any]:
    """The field of the answer `decided` of a registration (`{"git_mirror": {...}}`), empty when a condition of the
    module docstring is missing. The type was checked with the registration's form."""
    if mirror is None or facts is None or kind != PLATFORM or decided.get("state") != "accepted":
        return {}
    repo = facts.repo.lower()
    if repo not in mirror.repos:
        return {}
    signed = ticket.fetch(signer, repo, device=str(device), operation=operation, now=now.timestamp())
    return {FIELD: {"url": mirror.origin, "ticket": signed}}
