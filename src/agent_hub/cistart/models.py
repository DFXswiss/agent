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
    of the base's definition."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    number: int = Field(ge=1, le=2_147_483_647)
    head_sha: Sha
    checks: list[CheckName] = Field(default_factory=list, max_length=CHECKS_MAX)


class EndRequest(BaseModel):
    """Body of `POST /v1/device/ci-starts/{start}`: the controller took the start (`taken`, `reason` null) or refused
    it with the one reason only it can judge (`refused`, `unknown_check`); the head and the open pull request the hub
    judges itself (`store.state_of`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["taken", "refused"]
    reason: Literal["unknown_check"] | None

    @model_validator(mode="after")
    def _reason_with_refused(self) -> EndRequest:
        if (self.reason is not None) != (self.outcome == "refused"):
            raise ValueError("reason is given with the outcome refused and with no other")
        return self


class LightEndRequest(BaseModel):
    """Body of `POST /v1/device/light-starts/{start}`: the device dispatched the light workflows (`taken`, `reason`
    null) or refused the start with the one reason only it can judge (`refused`, `records.DEVICE_REASONS`); the head
    the hub judges itself (`records.state_of`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["taken", "refused"]
    reason: Literal["no_light_workflows", "not_dispatchable", "workflow_changed"] | None

    @model_validator(mode="after")
    def _reason_with_refused(self) -> LightEndRequest:
        if (self.reason is not None) != (self.outcome == "refused"):
            raise ValueError("reason is given with the outcome refused and with no other")
        return self
