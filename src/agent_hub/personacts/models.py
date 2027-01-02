"""The request bodies of the acts of a person on GitHub (ADR-3726), strict like their contracts: an unknown field or
value is `400 request_invalid`, and so is a field that belongs to another act."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from agent_hub.automerge.models import Branch, Repo
from agent_hub.errors import HubError
from agent_hub.workflowruns.models import RUN_ID_MAX, WorkflowFile

Condition = Annotated[str, StringConstraints(min_length=1, max_length=2112)]
"""One condition as the page names it: a code, or `<state>: <check>` of a release (`release.exception.label`)."""
Head = Annotated[str, StringConstraints(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
Node = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_=+/-]{1,128}$")]
RecordSig = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{85}[AQgw]$")]
"""The signature of the person's sealed `github` record (`crypto.credential`): it names exactly one stored version, and
the hub holds it with the record."""
CONDITIONS_MAX = 80
"""The conditions one act passes over at most (`hub.person_act.passed_over`)."""
PassedOver = Annotated[list[Condition], Field(max_length=CONDITIONS_MAX)]
ACCOUNT_MAX = 9_007_199_254_740_991
PULL_FIELDS = frozenset({"number", "base", "head_sha"})
FIELDS = {
    "merge": PULL_FIELDS | {"method"},
    "ready": PULL_FIELDS,
    "approve": PULL_FIELDS,
    "close": PULL_FIELDS,
    "reopen": PULL_FIELDS,
    "rerun": frozenset({"run_id"}),
    "dispatch": frozenset({"workflow", "branch"}),
}
"""The fields of each act; every other one is absent."""
SIGNED = frozenset({"node_id"})
OPTIONAL = {"rerun": frozenset({"failed_only"}), "merge": SIGNED, "ready": SIGNED}
"""The fields an act may name besides: the re-run of the failed jobs alone, and the pull request's node ID, which an
agent names so its person signs it (the browser's own request holds it sealed)."""
ASKED_CHARS = 8192
"""The characters of all conditions of an act an agent asks for: a person reads them before they confirm, and the list
of open confirmations stays small. The conditions of a pull request are short codes."""
COMMON = frozenset({"act", "repo", "passed_over", "request", "account_id"})


class PersonActBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/person-acts`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    act: Literal["merge", "ready", "approve", "close", "reopen", "rerun", "dispatch"]
    repo: Repo
    number: int | None = Field(default=None, ge=1, le=2_147_483_647)
    base: Branch | None = None
    head_sha: Head | None = None
    method: Literal["merge", "squash", "rebase"] | None = None
    run_id: int | None = Field(default=None, ge=1, le=RUN_ID_MAX)
    workflow: WorkflowFile | None = None
    branch: Branch | None = None
    failed_only: bool | None = None
    node_id: Node | None = None
    passed_over: PassedOver
    request: dict[str, Any] | None
    """The device request envelope of kind `github.person_act` (form checked by `requests.store`), sealed and signed in
    the person's browser or by the person's agent with full access (ADR-4749); null from an agent that asks the person,
    whose request takes the envelope of the confirmation."""
    account_id: int | None = Field(default=None, ge=1, le=ACCOUNT_MAX)
    """The GitHub account the page or the confirmation named to the person; another one by now refuses
    (`store.ACCOUNT_CHANGED`). An agent always names it (`asked`)."""

    @model_validator(mode="after")
    def _fields_of_the_act(self) -> PersonActBody:
        named = {field for field in self.model_fields_set - COMMON if getattr(self, field) is not None}
        if named - OPTIONAL.get(self.act, frozenset()) != FIELDS[self.act]:
            raise ValueError("the fields of the act")
        return self


def asked(body: bytes) -> dict[str, Any]:
    """The act an agent asks its person for (`stepconfirm.gate`): every field of the act and the conditions it passes
    over, as the person sees them and as their browser seals them, and the account that writes it, which the person sees
    too; `400 request_invalid` for a body out of form, for one that brings a sealed request of its own and for one that
    names no account."""
    try:
        found = PersonActBody.model_validate_json(body)
    except ValidationError:
        raise HubError("request_invalid") from None
    if found.request is not None:
        raise HubError("request_invalid", detail={"pointers": ["/request"]})
    if found.account_id is None:
        raise HubError("request_invalid", detail={"pointers": ["/account_id"]})
    if sum(map(len, found.passed_over)) > ASKED_CHARS:
        raise HubError("request_invalid", detail={"pointers": ["/passed_over"]})
    shown = found.model_dump(exclude={"request"})
    return {**shown, "repo": found.repo.lower(), "failed_only": found.failed_only is True}


class PullBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/person-pulls`: a pull request the person asks the hub to read."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    number: int = Field(ge=1, le=2_147_483_647)
    conditions: int | None = Field(default=None, ge=1, le=CONDITIONS_MAX)
    """How many of the conditions it passed over each of the newest acts of the answer holds, as of `GET`."""


class RulesReleaseBody(BaseModel):
    """Body of `POST /v1/orgs/{org}/pulls/{owner}/{name}/{number}/rules-release` (ADR-4767): the head the person
    releases, which must be the pull request's present one."""

    model_config = ConfigDict(extra="forbid", strict=True)
    head_sha: Head


class AccountBody(BaseModel):
    """Body of `PUT /v1/me/github-account`: the number of the person's connected GitHub account, which the person's
    client - the browser or the person's agent - reads from the sealed record."""

    model_config = ConfigDict(extra="forbid", strict=True)
    account_id: int = Field(ge=1, le=ACCOUNT_MAX)


class ProofBody(AccountBody):
    """Body of `POST /v1/device/requests/{id}/github-account`: the account GitHub named and the record whose token it
    was asked with."""

    record_sig: RecordSig


class AskBody(AccountBody):
    """Body of `POST /v1/device/requests/{id}/person-act`: the account of the record the executor opened, and that
    record; an executor from before the proof of a record names none (`store.ask`). With `permitted` the executor holds
    the permission of this request and asks, directly before its write, whether it still stands (`store.stands`)."""

    record_sig: RecordSig | None = None
    permitted: Literal[True] | None = None
