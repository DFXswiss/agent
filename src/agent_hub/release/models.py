"""The request body of the release approvals (ADR-1821), strict like its contract: an unknown field or value is
`400 request_invalid`."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub.auth.fields import Uuid7

Credential = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,1400}$")]
"""An approval key's credential ID (`auth.approval_keys`), unpadded base64url (at most 1023 bytes)."""
Text = Annotated[str, StringConstraints(min_length=1, max_length=1024)]
Armored = Annotated[str, StringConstraints(min_length=1, max_length=16384)]
"""An armored SSHSIG (`deploy.sshsig.MAX_SIGNATURE_BYTES`)."""

CheckName = Annotated[str, StringConstraints(min_length=1, max_length=2100)]
"""The name of a check as `release.exception.label` makes it."""


class ExceptedCheck(BaseModel):
    """One check an exception names, with the state the page showed the person."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: CheckName
    state: Literal["failed", "missing", "running", "skipped"]


class ApprovalBody(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/release-approvals`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    target: Uuid7
    seq: int = Field(ge=1, le=9_223_372_036_854_775_807)
    text: Text
    proposal_sig: Armored
    credential_id: Credential
    signature: Armored
    exception: list[ExceptedCheck] | None = Field(default=None, min_length=1, max_length=50)
    """The checks of the head that did not pass and that the person excepts, as the overview names them (ADR-1821
    section 12)."""
    review: dict[str, Any] | None = None
    """The device request envelope of kind `github.release_review` (form checked by `requests.store`)."""
