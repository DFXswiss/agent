"""The stand-ins of the GitHub identity resolution for a read no task operation makes (ADR-078, ADR-636): a person's own
read of pull requests (`Reader`) in a scope (`Scope`), used by the repository overview (`github.overview`), and the
nil ID of a stand-in (`NIL`, also the keeper's, `github.keeper`)."""

from __future__ import annotations

from dataclasses import dataclass

NIL = "00000000-0000-0000-0000-000000000000"
READ_TYPE = "github.get_pull_request"
"""The operation type the stand-in operation names: a read of pull requests (`credentials.acting.needs`)."""


@dataclass(frozen=True)
class Reader:
    """The stand-in operation of the identity resolution: a person's own read of pull requests (`owner_id` the person,
    `own_read`: no release needed; `credentials.acting.Acting`)."""

    actor_id: str
    type: str = READ_TYPE
    id: str = NIL
    own_read: bool = True
    """A person's own read: no task acts, so no release is needed (`credentials.acting`)."""

    @property
    def owner_id(self) -> str:
        """The person whose identities the read uses (`credentials.acting.identity_user`): the person who reads for
        themselves."""
        return self.actor_id


@dataclass(frozen=True)
class Scope:
    """The stand-in session of the identity resolution: the task (NIL when none is known) in its workgroup, a main
    session without a stored choice of its own (`github.selection.choices`)."""

    task_id: str
    org_id: str
    wg_id: str
    id: str = NIL
    depth: int = 0
    parent_id: str | None = None
