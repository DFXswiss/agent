"""The request bodies of `agent_hub.workflowruns`, strict like their contracts: an unknown field or value is
`400 request_invalid`. Of a start or re-run of a workflow (`api/org-workflow-run-requests-post.request.json`) so is a
field of the other action, also with the value null; `api/org-release-branches-put.request.json` names the release
branches of an organization."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_hub.automerge.models import Branch, Repo

from .releasebranches import NAMES_MAX

WorkflowFile = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,95}\.ya?ml$")]
"""A workflow's file name below `.github/workflows/`, no path."""
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{8,64}$")]
RUN_ID_MAX = 9_007_199_254_740_991
"""The largest run ID JSON carries exactly (`agent_hub.ghmirror.checks.RUN_ID_MAX` is below it)."""
OF_THE_OTHER = {"start": frozenset({"run_id"}), "rerun": frozenset({"workflow", "branch"})}
"""The fields a body of each action never names, whatever their value."""


class RunRequest(BaseModel):
    """Body of `POST /v1/orgs/{org}/workflow-run-requests`: `start` names `workflow` and `branch`, `rerun` the run
    `run_id` and with `all` every job of it instead of only the failed ones. In a repository the hub coordinates the run
    is one the hub keeps; in any other GitHub judges it (`outside`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["start", "rerun"]
    repo: Repo
    workflow: WorkflowFile | None = None
    branch: Branch | None = None
    run_id: int | None = Field(default=None, ge=1, le=RUN_ID_MAX)
    all: bool = False
    idempotency_key: Key

    @model_validator(mode="after")
    def _fields_of_the_action(self) -> RunRequest:
        start = self.workflow is not None and self.branch is not None and not self.all
        whole = start if self.action == "start" else self.run_id is not None
        if not whole or self.model_fields_set & OF_THE_OTHER[self.action]:
            raise ValueError("a start names workflow and branch, a re-run names run_id and may name all")
        return self


class ReleaseBranchesRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/release-branches`: the whole list, each name in any case (`releasebranches.put`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    branches: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._/-]{1,100}$")]] = Field(max_length=NAMES_MAX)
