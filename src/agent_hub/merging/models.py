"""The request bodies of merge grants, merge requests, merge managers and the merge freeze (ADR-1660), strict like
their contracts: an unknown field or value is `400 request_invalid`."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub.auth.fields import Uuid7
from agent_hub.automerge.models import Branch, Repo, Time

Sha = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]


class GrantRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/merge-grants`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    person_id: Uuid7
    repo: Repo
    base: Branch
    release: bool = False
    until: Time | None = None


class MergeRequestBody(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/merge-requests`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    number: int = Field(ge=1, le=2_147_483_647)
    base: Branch
    head_sha: Sha
    idempotency_key: Key


class ManagerRequest(BaseModel):
    """Body of `POST /v1/orgs/{org}/merge-managers` (owner decision of 2026-12-18)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    person_id: Uuid7


class FreezeRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/merge-freeze`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    frozen: bool
