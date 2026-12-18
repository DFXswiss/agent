"""The seams of the merge executor to the decision engine and to the writer (ADR-1660 sections 5 and 7).

- `Assessor`: whether exactly one pull request at exactly one head may merge now, with the trusted policy version and
  the merge method. `version` names the trusted policy version a new request is pinned to without any read (it runs
  inside a request, ADR-1191). The hub's assessor is `agent_hub.merging.assessor.PolicyAssessor`, the decision engine of
  ADR-1658 (`agent_hub.mergepolicy`).
- `Writer`: the single write of a merge, with the pinned head as GitHub's expected head SHA, and the read whether a pull
  request is already merged at a head. The hub's writer is `agent_hub.merging.github_writer.AppWriter`, which merges
  with the hub's own GitHub App (ADR-1316 D-1); its key stays in the hub's process, no token reaches a device, a
  session or a work VM.

Both ship fail-closed: `Unassessed` passes nothing (`assessment_unavailable`), `Unconfigured` is unavailable, so the
executor claims nothing. `configure` is the one place that sets others, for the hub's start and for tests. The hub's
start sets the decision engine, `agent_hub.mergepolicy.engine.HubAssessor` (ADR-1688), while it runs its jobs with the
switch `merge_executor` on; the executor's job sets the writer (`agent_hub.merging.jobs`) when the hub holds its
merge App (the owner's decision D-1 of ADR-1316).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Protocol

from agent_hub.automerge.rules import policy as approval
from agent_hub.mergepolicy.contract import SCHEMA

ANSWER_SECONDS = 30
"""The longest an assessment or a write may take: an implementation bounds its own calls by it, so each fits well
inside the executor's lease (`executor.LEASE_SECONDS`), which the executor renews right before the write."""


@dataclass(frozen=True)
class Pinned:
    """A request as the executor hands it to the assessor and the writer: its pinned target, who asked (`person`: a
    person under a grant, else the hub's own path of `origin`) and its attempts so far."""

    id: str
    org: str
    repo: str
    number: int
    base: str
    head_sha: str
    policy_version: str | None
    attempts: int
    origin: str = "api"
    person: bool = True


@dataclass(frozen=True)
class Assessment:
    """The decision engine's verdict on exactly `head_sha`: `passes` only when every condition holds."""

    passes: bool
    head_sha: str
    policy_version: str | None
    method: str | None = None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class Written:
    """The writer's answer: `merged` with the merge commit, `enqueued` into the base's merge queue (ADR-1471: GitHub
    merges it once its required check passed on the merge result), `refused` with GitHub's code, or `unclear` (a
    timeout or a lost answer: never retried blindly, ADR-1660 section 4)."""

    outcome: str
    merge_sha: str | None = None
    code: str | None = None


class Assessor(Protocol):
    def version(self, connection: Any, org: str, repo: str, base: str) -> str | None: ...

    def assess(self, request: Pinned) -> Assessment: ...


class Writer(Protocol):
    def available(self) -> bool: ...

    def merged_at(self, request: Pinned) -> str | None: ...

    def merge(self, request: Pinned, method: str) -> Written: ...

    def queued(self, request: Pinned) -> bool: ...

    def dequeue(self, request: Pinned) -> bool: ...


class Unassessed:
    """No decision engine: no version, so the executor refuses every request (`assessment_unavailable`) before it
    would assess it, and an assessment never passes."""

    def version(self, connection: Any, org: str, repo: str, base: str) -> str | None:
        return None

    def assess(self, request: Pinned) -> Assessment:
        return Assessment(False, request.head_sha, None, None, ("assessment_unavailable",))


class Unconfigured:
    """No merge App on the hub: never available, never writes."""

    def available(self) -> bool:
        return False

    def merged_at(self, request: Pinned) -> str | None:
        return None

    def merge(self, request: Pinned, method: str) -> Written:
        return Written("refused", code="executor_unavailable")

    def queued(self, request: Pinned) -> bool:
        return False

    def dequeue(self, request: Pinned) -> bool:
        return True


class _InUse:
    """The assessor and the writer the hub process uses (fail-closed until `configure`)."""

    assessor: Assessor = Unassessed()
    writer: Writer = Unconfigured()


def current() -> Assessor:
    """The assessor in use."""
    return _InUse.assessor


def pin(connection: Any, org: str, repo: str, base: str) -> str | None:
    """The policy version a new request is pinned to: the assessor's in use, else - before the executor is wired, or
    while it is off - the version of the rules the hub's assessor decides with (`assessor.rules_version`, without a
    read), so a request recorded early is decided under exactly those rules once the executor runs."""
    found = current().version(connection, org, repo, base)
    return rules_version() if found is None else found


MAPPING = "merging-assessor/v1"
"""The hub assessor's own mapping of verdicts (`assessor`, module docstring); part of the version."""


def rules_version() -> str:
    """The version of the rules the hub's assessor decides with (`agent_hub.merging.assessor`): the assessment's
    contract, the shipped approval policy and `MAPPING`, computed without a read (ADR-1191)."""
    shipped = json.dumps(approval.SHIPPED, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(f"{SCHEMA}\n{MAPPING}\n{shipped}".encode()).hexdigest()
    return f"{SCHEMA}+{digest[:16]}"


def writer() -> Writer:
    """The writer in use."""
    return _InUse.writer


def configure(*, assessor: Assessor | None = None, writer_: Writer | None = None) -> None:
    """Set the assessor and the writer (`None` restores the fail-closed default)."""
    _InUse.assessor = Unassessed() if assessor is None else assessor
    _InUse.writer = Unconfigured() if writer_ is None else writer_
