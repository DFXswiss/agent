"""The seams of the merge executor to the decision engine and to the writer (ADR-1660 sections 5 and 7).

- `Assessor`: whether exactly one pull request at exactly one head may merge now, with the trusted policy version and
  the merge method (the hub policy decision of the sibling task "Hub-only merge 1"). `version` names the trusted policy
  version a new request is pinned to, read from the hub's own records only (it runs inside a request, ADR-1191).
- `Writer`: the single write of a merge, with the pinned head as GitHub's expected head SHA, and the read whether a pull
  request is already merged at a head (after an unclear answer). Only the hub's isolated installation may hold its
  credential (ADR-1316 D-1, the owner's open decision); no token reaches a device, a session or a work VM.

Both ship fail-closed: `Unassessed` passes nothing (`assessment_unavailable`), `Unconfigured` is unavailable, so the
executor claims nothing. `configure` is the one place that sets others, for the hub's start and for tests. The hub's
start sets the decision engine, `agent_hub.mergepolicy.engine.HubAssessor` (ADR-1688), while it runs its jobs with the
switch `merge_executor` on; the writer stays `Unconfigured` until the owner's decision D-1 of ADR-1316.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

ANSWER_SECONDS = 30
"""The longest an assessment or a write may take: an implementation bounds its own calls by it, so each fits well
inside the executor's lease (`executor.LEASE_SECONDS`), which the executor renews right before the write."""


@dataclass(frozen=True)
class Pinned:
    """A request as the executor hands it to the assessor and the writer."""

    id: str
    repo: str
    number: int
    base: str
    head_sha: str
    policy_version: str | None
    attempts: int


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
    """The writer's answer: `merged` with the merge commit, `refused` with GitHub's code, or `unclear` (a timeout or
    a lost answer: never retried blindly, ADR-1660 section 4)."""

    outcome: str
    merge_sha: str | None = None
    code: str | None = None


class Assessor(Protocol):
    def version(self, connection: Any, repo: str, base: str) -> str | None: ...

    def assess(self, request: Pinned) -> Assessment: ...


class Writer(Protocol):
    def available(self) -> bool: ...

    def merged_at(self, request: Pinned) -> str | None: ...

    def merge(self, request: Pinned, method: str) -> Written: ...


class Unassessed:
    """No decision engine yet: no version, so the executor refuses every request (`assessment_unavailable`) before it
    would assess it, and an assessment never passes."""

    def version(self, connection: Any, repo: str, base: str) -> str | None:
        return None

    def assess(self, request: Pinned) -> Assessment:
        return Assessment(False, request.head_sha, None, None, ("assessment_unavailable",))


class Unconfigured:
    """No write credential on the hub (ADR-1316 D-1): never available, never writes."""

    def available(self) -> bool:
        return False

    def merged_at(self, request: Pinned) -> str | None:
        return None

    def merge(self, request: Pinned, method: str) -> Written:
        return Written("refused", code="executor_unavailable")


class _InUse:
    """The assessor and the writer the hub process uses (fail-closed until `configure`)."""

    assessor: Assessor = Unassessed()
    writer: Writer = Unconfigured()


def current() -> Assessor:
    """The assessor in use."""
    return _InUse.assessor


def writer() -> Writer:
    """The writer in use."""
    return _InUse.writer


def configure(*, assessor: Assessor | None = None, writer_: Writer | None = None) -> None:
    """Set the assessor and the writer (`None` restores the fail-closed default)."""
    _InUse.assessor = Unassessed() if assessor is None else assessor
    _InUse.writer = Unconfigured() if writer_ is None else writer_
