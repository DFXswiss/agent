"""Request bodies of auto-fix (ADR-1088; contracts/changes/PR-AUTO-FIX.md): the `auto_fix` of an item of
`POST /v1/device/pr-watch` and the body of `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix`."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from agent_hub.autofix import store

Uuid7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
OpaqueKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")]
SealedStep = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,4000}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class FactsModel(BaseModel):
    """`auto_fix_facts`: flags, keys and words only, never a name of the repository."""

    model_config = ConfigDict(extra="forbid", strict=True)
    head_key: OpaqueKey
    writable: bool
    unwritable: Literal["fork_unwritable", "branch_protected", "repo_not_allowed", "identity", "not_connected"] | None
    sealed_step: SealedStep | None

    def facts(self) -> store.Facts:
        return store.Facts(self.head_key, self.writable, self.unwritable, self.sealed_step)


class OutcomeModel(BaseModel):
    """`auto_fix_outcome`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: Uuid7
    outcome: Literal["handed", "taken", "outdated", "lost", "refused"]
    session_id: Uuid7 | None
    code: Code | None

    def outcome_of(self) -> store.Outcome:
        session = None if self.session_id is None else UUID(self.session_id)
        return store.Outcome(UUID(self.id), self.outcome, session, self.code)


class ReportModel(BaseModel):
    """`auto_fix_report`: the facts of a conflict and the outcome of an order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    facts: FactsModel | None
    outcome: OutcomeModel | None

    def report(self) -> store.Report:
        return store.Report(
            None if self.facts is None else self.facts.facts(),
            None if self.outcome is None else self.outcome.outcome_of(),
        )


class SettingRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-fix`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    setting: Literal["on", "off"]


class RecheckRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/recheck`: empty."""

    model_config = ConfigDict(extra="forbid", strict=True)
