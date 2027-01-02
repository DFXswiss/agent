"""The request bodies of auto-merge (contracts/api/objects.json `auto_merge_report`, the PUT bodies of
`agent_hub.automerge.routes`), strict like their contracts: an unknown field or value is `400 request_invalid`."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from agent_hub.auth.fields import B64u32, Uuid7
from agent_hub.automerge.conditions import Conditions, Facts
from agent_hub.automerge.store import Outcome, Report
from agent_hub.crypto.encoding import parse_time

Time = Annotated[
    str,
    StringConstraints(
        pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$"
    ),
]
CheckName = Annotated[str, StringConstraints(pattern=r"^[!-~]([ -~]{0,198}[!-~])?$")]
"""1-200 characters of printable ASCII, no space at either end (`api/objects.json#/$defs/auto_merge_check_name`)."""


class FactsModel(BaseModel):
    """`auto_merge_facts`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    head_key: B64u32
    facts_key: B64u32
    open: bool
    draft: bool
    fork: bool
    draft_hold: Literal["none", "held", "unavailable", "pending"]
    base_listed: bool
    base_release: bool
    base_default: bool
    base_excluded: bool
    base_release_rule: bool
    guard: Literal["success", "failure", "pending", "missing"]
    review2: Literal["clean", "defects", "missing", "waived"]
    checks: Literal["success", "failure", "pending", "none"]
    migrations: Literal["success", "failure", "pending", "missing", "undeclared"]
    mergeable: bool
    changes_requested: bool
    criteria: bool
    protected: bool
    approvals: int = Field(ge=0, le=100)
    named_checks: Literal["success", "failure", "pending", "missing", "none"]
    head_at: Time
    change_class: Literal["markdown", "tests", "none"] | None = None
    """Optional (ADR-695 addendum of 2026-12-14): for an item whose assignment carried `by_class`."""
    review1: Literal["clean", "defects", "missing"] | None = None
    """Optional, like the other facts below (owner decision of 2026-12-14): only for an item whose assignment carried
    `finished`; absent, each fails closed (`agent_hub.automerge.conditions`), so the report of an older device that
    sends none of them is taken and holds its pull request."""
    head_release: bool | None = None
    """Absent counts as a release (`conditions._release`)."""
    guard_source: Literal["status", "approval"] | None = None
    migration_files: bool | None = None
    wording: bool | None = None
    merge_methods: list[Literal["merge", "squash", "rebase"]] | None = Field(default=None, max_length=3)
    light_missing: bool | None = None
    red_checks: bool | None = None

    @field_validator("merge_methods")
    @classmethod
    def _methods_once(cls, value: list[str] | None) -> list[str] | None:
        if value is not None and len(set(value)) != len(value):
            raise ValueError("a merge method is named twice")
        return value

    def facts(self) -> Facts:
        found = self.model_dump()
        methods = found["merge_methods"]
        return Facts(
            **{
                **found,
                "head_at": parse_time(self.head_at),
                "merge_methods": None if methods is None else tuple(methods),
            }
        )


class OutcomeModel(BaseModel):
    """`auto_merge_outcome`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: Uuid7
    outcome: Literal["merged", "refused", "outdated"]
    code: Literal["rights_denied", "merge_outdated", "github_not_connected", "upstream_error", "timeout"] | None


class ReadErrorModel(BaseModel):
    """`auto_merge_read_error`: why an older device's read of the facts failed - taken in its form and ignored."""

    model_config = ConfigDict(extra="forbid", strict=True)
    code: Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
    status: int | None = Field(default=None, ge=100, le=599)
    remaining: int | None = Field(default=None, ge=0)
    reset_at: Time | None = None


class ReportModel(BaseModel):
    """`auto_merge_report`: the outcome of an attempt. The facts and the `read_error` an older runner still sends are
    taken in their form and ignored (ADR-1316 P5: the hub builds the facts itself, `agent_hub.automerge.hubfacts`, and
    names why it has none from its own records, `agent_hub.automerge.reads`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    facts: FactsModel | None = None
    attempt: OutcomeModel | None
    read_error: ReadErrorModel | None = None

    @model_validator(mode="after")
    def _error_without_facts(self) -> ReportModel:
        if self.read_error is not None and self.facts is not None:
            raise ValueError("a read error goes only with a report without facts")
        return self

    def report(self) -> Report:
        attempt = self.attempt
        return Report(attempt=None if attempt is None else Outcome(UUID(attempt.id), attempt.outcome, attempt.code))


class ReleaseRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/auto-merge`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool
    identity_id: Uuid7 | None


class ConditionsModel(BaseModel):
    """The extra conditions of a link (decision D1); an absent field adds nothing."""

    model_config = ConfigDict(extra="forbid", strict=True)
    github_approvals: int = Field(default=0, ge=0, le=10)
    checks: list[CheckName] = Field(default_factory=list, max_length=20)
    quiet_minutes: int = Field(default=0, ge=0, le=1440)

    @field_validator("checks")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("a check is named twice")
        return value

    def conditions(self) -> Conditions:
        return Conditions(self.github_approvals, tuple(self.checks), self.quiet_minutes)


Repo = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
"""`owner/name` of a GitHub repository (`api/workgroup-merge-orders-post.request.json`)."""
Branch = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._/-]{1,255}$")]


class OrderRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/merge-orders` (ADR-1433, `agent_hub.automerge.orders`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    person_id: Uuid7
    repo: Repo
    base: Branch = "develop"
    until: Time | None = None


class MergeRuleRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/merge-rules`: one whole rule (`agent_hub.automerge.mergerules`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    base: Branch
    merge_after: Literal["review1", "both", "release_gate"]
    pulls: Literal["all", "admins"]
    repair_ignores: bool | None = None
    """Absent: as it is stored (ADR-3374)."""
    verified_rows: bool | None = None
    """Absent: as it is stored (ADR-3478)."""
    database_notice: bool | None = None
    """Absent: as it is stored (ADR-3826, amendment of 2026-12-28)."""
    merge_result: bool | None = None
    """Absent: as it is stored (ADR-1660 section 4)."""

    @field_validator("repair_ignores", "verified_rows", "database_notice", "merge_result")
    @classmethod
    def _named(cls, value: bool | None) -> bool:
        if value is None:
            raise ValueError("a named value is true or false")
        return value


class MergeReleaseRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/merge-release` and of
    `PUT /v1/tasks/{task}/merge-release`: `review1` releases, `inherit` takes back
    (`agent_hub.automerge.mergereleases`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    merge_after: Literal["review1", "inherit"]


class MergeOwnerRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/merge-owners`: one person, and whether the hub merges their finished pull requests at
    once (`agent_hub.automerge.owners`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    person_id: Uuid7
    merges: bool


class LinkRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    setting: Literal["on", "off", "inherit"]
    conditions: ConditionsModel | None = None
