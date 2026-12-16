"""Request bodies of auto-fix (ADR-1088 sections 6 and 7; contracts/changes/PR-AUTO-FIX.md)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

Uuid7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class OutcomeRequest(BaseModel):
    """Body of `POST /v1/device/fix-orders/{id}`: the outcome of an order the device carried out (ADR-1088 section 13):
    `session_id` the order's session with every outcome, `code` the guest's refusal code with `refused` and null with
    every other outcome."""

    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["handed", "taken", "lost", "refused"]
    session_id: Uuid7
    code: Code | None

    @model_validator(mode="after")
    def _code_with_refused(self) -> OutcomeRequest:
        if (self.code is not None) != (self.outcome == "refused"):
            raise ValueError("code is given with the outcome refused and with no other")
        return self


class SettingRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    setting: Literal["on", "off"]
