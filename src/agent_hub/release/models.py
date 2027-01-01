"""The request body of the release approvals (ADR-1821), strict like its contract: an unknown field or value is
`400 request_invalid`."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_hub.auth.fields import B64u64, Uuid7
from agent_hub.personacts.models import ACCOUNT_MAX, PassedOver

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


class ActBody(BaseModel):
    """The person's own act beside the approval (ADR-3726, `personacts.release`): the conditions passed over, and the
    device request envelope of kind `github.person_act` for the merge; null for the rollout of a release that was
    merged on GitHub. `account_id` is the GitHub account the page named."""

    model_config = ConfigDict(extra="forbid", strict=True)
    passed_over: PassedOver
    request: dict[str, Any] | None
    account_id: int | None = Field(default=None, ge=1, le=ACCOUNT_MAX)


class AgentProof(BaseModel):
    """The proof of an agent with full access for its approval (`agents.proof`, ADR-5312): the challenge the hub
    issued for exactly this release text, and the signature of the agent's own key over its statement."""

    model_config = ConfigDict(extra="forbid", strict=True)
    proof_id: Uuid7
    signature: B64u64


class ApprovalBody(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/release-approvals`. A person sends `credential_id` and `signature`. Their agent
    with full access sends neither to get the challenge of its proof, and then `signature` - the SSHSIG of its own key
    over the text - with `agent_proof`; it names no credential, since its approval key is its own key."""

    model_config = ConfigDict(extra="forbid", strict=True)
    target: Uuid7
    seq: int = Field(ge=1, le=9_223_372_036_854_775_807)
    text: Text
    proposal_sig: Armored
    credential_id: Credential | None = None
    signature: Armored | None = None
    agent_proof: AgentProof | None = None
    exception: list[ExceptedCheck] | None = Field(default=None, min_length=1, max_length=50)
    """The checks of the head that did not pass and that the person excepts, as the overview names them (ADR-1821
    section 12)."""
    review: dict[str, Any] | None = None
    """The device request envelope of kind `github.release_review` (form checked by `requests.store`)."""
    act: ActBody | None = None

    @model_validator(mode="after")
    def _one_way(self) -> ApprovalBody:
        if self.act is not None and (self.exception is not None or self.review is not None):
            raise ValueError("act")
        if self.credential_id is not None and (self.signature is None or self.agent_proof is not None):
            raise ValueError("credential_id")
        if self.agent_proof is not None and self.signature is None:
            raise ValueError("agent_proof")
        return self


class UpdateReport(BaseModel):
    """Body of `POST /v1/device/release-update/report` (ADR-1821 section 14): a reason belongs to `failed` alone, the
    release the runner runs to `done` alone."""

    model_config = ConfigDict(extra="forbid", strict=True)
    request: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    state: Literal["started", "done", "failed"]
    reason: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")] | None
    exit: Annotated[int, Field(ge=0, le=255)] | None
    runner: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")] | None

    @model_validator(mode="after")
    def _fits(self) -> UpdateReport:
        if (self.state == "failed") != (self.reason is not None):
            raise ValueError("reason")
        if (self.runner is not None and self.state != "done") or (self.exit is not None and self.state == "started"):
            raise ValueError("state")
        return self
