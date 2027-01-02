"""The tickets for the Git mirror in the answer of a registration (ADR-4717, ADR-5951).

A runner names the repository of an operation that passed its local checks in plaintext, only toward a hub that says
`limits.git_mirror` (`published`):

- `git_mirror: {"repo": "owner/name"}` of a `github.checkout`, `github.bundle` or `github.merge_base`, to a hub of
  `limits.api` 24: a ticket for reads of the mirrored repository. Those local checks ask GitHub, with the identity's own
  token, whether the identity may read the repository; the hub adds nothing to that and takes nothing from it.
- `git_session: {"repo": "owner/name"}` to a hub of `limits.api` 26: a ticket for the git data of the registering
  session in that repository - to write it for a `github.commit` or `github.push`, to read it for the three types above
  (`SESSION_USES`). The namespace is the one of the session's own row at the hub, never one the device names.

The hub answers `{"url", "ticket"}` under the same name (`answer`, `session_answer`) only when all of these hold, and
nothing otherwise, so the device reads from GitHub and keeps what it has to send:

- the mirror's origin is configured;
- the operation is accepted, of one of the types, and names its repository;
- the registering device is a platform device - its kind was read with its key, before the request;
- the repository is covered (`agent_hub.config.GitMirror.repos`), public or not.

An answer costs one signature (`agent_hub.gitmirror.ticket`): no database statement and no request. The route adds it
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
"""The types that read whole commits by their SHA, whose registration may name `git_mirror`."""
FIELD = "git_mirror"
"""The field of the registration, of its answer and of the device state's `limits`."""
SESSION_USES = {
    "github.commit": ticket.SESSION_WRITE,
    "github.push": ticket.SESSION_WRITE,
    **dict.fromkeys(TYPES, ticket.SESSION_READ),
}
"""What a ticket for the git data of the session is for, by the types whose registration may name `git_session`."""
SESSION_FIELD = "git_session"


class GitMirrorFacts(Strict):
    """`git_mirror` and `git_session` of a registration (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]


def published(mirror: GitMirror | None, kind: object) -> bool:
    """Whether a device of `kind` may be answered a ticket at all: what `limits.git_mirror` says, so a runner names no
    repository to a hub that would do nothing with the name."""
    return mirror is not None and kind == PLATFORM


def _covered(
    mirror: GitMirror | None, facts: GitMirrorFacts | None, decided: Mapping[str, Any], kind: object
) -> str | None:
    """The repository in lower case when every condition of the module docstring holds. The type was checked with the
    registration's form."""
    if mirror is None or facts is None or kind != PLATFORM or decided.get("state") != "accepted":
        return None
    repo = facts.repo.lower()
    return repo if repo in mirror.repos else None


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
    module docstring is missing."""
    repo = _covered(mirror, facts, decided, kind)
    if mirror is None or repo is None:
        return {}
    signed = ticket.fetch(signer, repo, device=str(device), operation=operation, now=now.timestamp())
    return {FIELD: {"url": mirror.origin, "ticket": signed}}


def session_answer(
    mirror: GitMirror | None,
    signer: HubSigner,
    facts: GitMirrorFacts | None,
    decided: Mapping[str, Any],
    *,
    holder: Mapping[str, str],
    device: UUID,
    kind: object,
    operation: str,
    operation_type: str,
    now: datetime,
) -> dict[str, Any]:
    """As `answer`, `{"git_session": {...}}` for the git data of the session `holder` names."""
    repo = _covered(mirror, facts, decided, kind)
    if mirror is None or repo is None:
        return {}
    signed = ticket.session(
        signer,
        SESSION_USES[operation_type],
        repo,
        holder=holder,
        device=str(device),
        operation=operation,
        now=now.timestamp(),
    )
    return {SESSION_FIELD: {"url": mirror.origin, "ticket": signed}}
