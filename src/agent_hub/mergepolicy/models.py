"""The request body of a publication of a workgroup's merge constraints (ADR-1316 D-7,
`agent_hub.mergepolicy.constraints`), strict like its contract: an unknown field or value is `400 request_invalid`."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub.auth.fields import Uuid7
from agent_hub.mergepolicy.constraints import MAX_PATTERNS, Constraints

Profile = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Pattern = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._/*+-]{1,200}$")]
"""A protected-branch pattern as the settings contract allows it (`contracts/events/settings.workgroup.json`)."""
COUNT_MAX = 2_147_483_647
SEQ_MAX = 2**53 - 1


class CriteriaBody(BaseModel):
    """`merge_criteria` with every field named (the settings' defaults filled in by the publisher)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    passed_verdicts: int = Field(ge=0, le=COUNT_MAX)
    verdict_profile: Profile
    checks_green: bool
    github_approvals: int = Field(ge=0, le=COUNT_MAX)


class ConstraintsBody(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/merge-constraints` and `PUT /v1/device/workgroups/{wg}/merge-constraints`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    scope_seq: int = Field(ge=0, le=SEQ_MAX)
    event_id: Uuid7 | None
    merge_criteria: CriteriaBody
    separate_duties: bool
    protected_branches: list[Pattern] = Field(max_length=MAX_PATTERNS)

    def constraints(self) -> Constraints:
        criteria = self.merge_criteria
        return Constraints(
            passed_verdicts=criteria.passed_verdicts,
            verdict_profile=criteria.verdict_profile,
            checks_green=criteria.checks_green,
            github_approvals=criteria.github_approvals,
            separate_duties=self.separate_duties,
            protected_branches=tuple(self.protected_branches),
        )
