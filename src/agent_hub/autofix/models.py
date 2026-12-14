"""Request bodies of auto-fix (ADR-1088 sections 6 and 7; contracts/changes/PR-AUTO-FIX.md)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

Uuid7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]


class OutcomeRequest(BaseModel):
    """Body of `POST /v1/device/fix-orders/{id}`: the outcome of an order the device carried out."""

    model_config = ConfigDict(extra="forbid", strict=True)
    outcome: Literal["handed", "taken", "lost", "refused"]
    session_id: Uuid7 | None = None
    code: Code | None = None


class SettingRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    setting: Literal["on", "off"]
