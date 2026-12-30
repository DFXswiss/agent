"""The request bodies of the starts of heavy checks (`agent_hub.cistart`), strict like their contracts: an unknown field
or value is `400 request_invalid`."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_hub.automerge.models import Repo

Sha = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
CheckName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
"""A check name as the comment command reads it (`agent_runner.ci.github.COMMAND`)."""
CHECKS_MAX = 20
"""The most check names one start carries (the table's `CHECK`)."""


class StartRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/ci-starts`: the checks `checks` of exactly `head_sha` of pull request `number`
    of `repo`, light or heavy, as the comment command names them; no names (absent or empty) start every heavy check
    of the base's definition. `rerun`: the named checks ended and run again on the same head, whatever their end
    was; it needs at least one name. `past_review`: an admin starts them although the head's Review 1 is missing
    (ADR-4463); a rerun needs none, so the two exclude each other."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    number: int = Field(ge=1, le=2_147_483_647)
    head_sha: Sha
    checks: list[CheckName] = Field(default_factory=list, max_length=CHECKS_MAX)
    rerun: bool = False
    past_review: bool = False

    @model_validator(mode="after")
    def _rerun_names_checks(self) -> StartRequest:
        if self.rerun and (not self.checks or self.past_review):
            raise ValueError("a rerun names the checks that run again and needs no Review 1")
        return self


class EndRequest(BaseModel):
    """Body of `POST /v1/device/ci-starts/{start}`: the controller took the start (`taken`, `reason` null) or refused
    it with a reason only it can judge (`refused`: `unknown_check`, `other_workgroup` for a start of another workgroup
    than the one that bears the head's checks, `not_from_session` for a pull request no session of the platform
    created, `pull_request_left` for a start past the review rule whose pull request it saw closed or with another
    head); the head and the open pull request the hub judges itself otherwise (`store.state_of`). Three reasons end
    nothing: `repository_not_served`, since another controller may serve the repository (`store.UNSERVED`), and
    `head_not_synced` and `archive_not_synced`, what the start waits for of the controller's regular poll
    (`store.WAITS`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["taken", "refused"]
    reason: (
        Literal[
            "unknown_check",
            "other_workgroup",
            "not_from_session",
            "pull_request_left",
            "repository_not_served",
            "head_not_synced",
            "archive_not_synced",
        ]
        | None
    )

    @model_validator(mode="after")
    def _reason_with_refused(self) -> EndRequest:
        if (self.reason is not None) != (self.outcome == "refused"):
            raise ValueError("reason is given with the outcome refused and with no other")
        return self
