"""The seams of the merge executor to the decision engine and to the writer (ADR-1660 sections 5 and 7).

- `Assessor`: whether exactly one pull request at exactly one head may merge now, with the trusted policy version and
  the merge method. `version` names the trusted policy version a new request is pinned to without any read (it runs
  inside a request, ADR-1191). The hub's assessor is `agent_hub.mergepolicy.engine.HubAssessor` (ADR-1688), the merge
  assessment of ADR-1658; a request recorded before it is in place is pinned to its `VERSION` all the same
  (`requests._insert`).
- `Writer`: the single write of a merge, with the pinned head as GitHub's expected head SHA, and the read whether a pull
  request is already merged at a head. The hub's writer is `agent_hub.merging.github_writer.AppWriter`, which merges
  with the one GitHub App of DFX Agent through the hub's shared credential provider (`TokenSource`, the owner's
  decision of 2026-12-19 superseding a separate merge App of ADR-1316 D-1): a token per repository and operation,
  never installation-wide; no token reaches a device, a session or a work VM.

Both ship fail-closed: `Unassessed` passes nothing (`assessment_unavailable`), `Unconfigured` is unavailable, so the
executor claims nothing. `configure` is the one place that sets others, for the hub's start and for tests. The hub's
start sets the decision engine, `agent_hub.mergepolicy.engine.HubAssessor` (ADR-1688), while it runs its jobs with the
switch `merge_executor` on; the executor's job sets the writer (`agent_hub.merging.jobs`) when the hub's start put
the shared credential provider in place.

Real DFX repositories are production's alone (the owner's rule of 2026-12-19): DEV and STG are development
environments and have no real access to a DFX repository - no read, write, token or credential of the dfx-agent App.
`set_environment` records the hub's environment at its start; `real_dfx` is true in `prd` only. Outside production the
merge path is off: the executor's writer is the `Simulator`, a test double that works on synthetic fixture repositories
(`SYNTHETIC_OWNER`) alone, never contacts GitHub and refuses every other repository (`NotProduction`); it is not
available to the executor's passes and the hub's queue only admits the repositories of the mandate, so the executor
claims nothing there. A simulator a DEV or STG hub runs end to end on synthetic fixtures does not exist yet (the queue
would have to admit a synthetic repository there). `AppWriter` refuses to exist outside production, and
`merging.jobs`, `executor.run_pass`, the coordinator's handoff (`agent_hub.prflow.handoff`) and auto-merge's hand-over
(`agent_hub.app._merging_started`) check `real_dfx` themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

ANSWER_SECONDS = 30
"""The longest an assessment or a write may take: an implementation bounds its own calls by it, so each fits well
inside the executor's lease (`executor.LEASE_SECONDS`), which the executor renews right before the write."""


@dataclass(frozen=True)
class Pinned:
    """A request as the executor hands it to the assessor and the writer: its pinned target, who asked (`person`: a
    person under a grant, else the hub's own path of `origin`) and its attempts so far."""

    id: str
    repo: str
    number: int
    base: str
    head_sha: str
    policy_version: str | None
    attempts: int
    origin: str = "api"
    person: bool = True
    org: str = ""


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
    def version(self, connection: Any, repo: str, base: str) -> str | None: ...

    def assess(self, request: Pinned) -> Assessment: ...


class Writer(Protocol):
    def available(self) -> bool: ...

    def merged_at(self, request: Pinned) -> str | None: ...

    def merge(self, request: Pinned, method: str) -> Written: ...

    def queued(self, request: Pinned) -> bool: ...

    def dequeue(self, request: Pinned) -> bool: ...


class TokenUnavailable(Exception):
    """The shared credential provider gave no token for the asked scope: its `code` (for example `unconfigured`,
    `identity_mismatch`, `scope_refused`, `repository_refused`, `throttled`, `unreachable`), never a token or a key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TokenSource(Protocol):
    """The hub's shared credential provider of the one GitHub App of DFX Agent (the owner's decision of 2026-12-19,
    task #2218): a short-lived installation token limited to exactly one repository (`owner/name`, lower case) and
    exactly the named repository permissions - never an installation-wide token or a token with other permissions,
    also not as a fallback. `token` raises `TokenUnavailable` when it cannot give exactly that; `drop` forgets a token
    GitHub refused (`401`), so the next `token` exchanges a new one for the same scope."""

    def token(self, repo: str, permissions: Mapping[str, str]) -> str: ...

    def drop(self, repo: str, permissions: Mapping[str, str], token: str) -> None: ...


class Unassessed:
    """No decision engine: no version, so the executor refuses every request (`assessment_unavailable`) before it
    would assess it, and an assessment never passes."""

    def version(self, connection: Any, repo: str, base: str) -> str | None:
        return None

    def assess(self, request: Pinned) -> Assessment:
        return Assessment(False, request.head_sha, None, None, ("assessment_unavailable",))


class Unconfigured:
    """No shared credential provider on the hub (`TokenSource`): never available, never writes."""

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


PRODUCTION = "prd"
"""The one environment with real access to DFX repositories (module docstring)."""
SYNTHETIC_OWNER = "synthetic-dfx"
"""The owner of the synthetic fixture repositories the `Simulator` works on; no such owner exists on GitHub for DFX."""


class NotProduction(Exception):
    """A real DFX operation asked for outside production (module docstring): `code` `not_production`."""

    code = "not_production"


class _Environment:
    """The environment of this hub process (`set_environment`); `local` until the hub's start sets it."""

    name = "local"


def set_environment(name: str) -> None:
    """Record the hub's environment at its start (`agent_hub.app`), and in tests."""
    _Environment.name = name


def environment() -> str:
    """The hub's environment (`set_environment`)."""
    return _Environment.name


def real_dfx() -> bool:
    """Whether this hub may reach a real DFX repository: in production only (module docstring)."""
    return _Environment.name == PRODUCTION


def synthetic(repo: str) -> bool:
    """Whether `repo` (`owner/name`) is a synthetic fixture repository (`SYNTHETIC_OWNER`)."""
    return repo.lower().startswith(SYNTHETIC_OWNER + "/")


class Simulator:
    """The executor's writer outside production (module docstring), a test double: it works on synthetic fixture
    repositories alone and in memory, never contacts GitHub, and refuses every other repository with `NotProduction`.
    It is not available to the executor's passes, whose queue holds only the repositories of the mandate, so outside
    production the merge path is off and a hub claims nothing; only tests call it."""

    touches_github = False

    def __init__(self) -> None:
        self.merged: dict[tuple[str, int], str] = {}

    def available(self) -> bool:
        return False

    @staticmethod
    def _check(request: Pinned) -> None:
        if not synthetic(request.repo):
            raise NotProduction(request.repo)

    def merged_at(self, request: Pinned) -> str | None:
        self._check(request)
        return self.merged.get((request.repo.lower(), request.number))

    def merge(self, request: Pinned, method: str) -> Written:
        self._check(request)
        sha = f"{request.head_sha[:32]}{request.number:08x}"[:40]
        self.merged[(request.repo.lower(), request.number)] = sha
        return Written("merged", merge_sha=sha)

    def queued(self, request: Pinned) -> bool:
        self._check(request)
        return False

    def dequeue(self, request: Pinned) -> bool:
        self._check(request)
        return True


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


class _HandOver:
    """Whether auto-merge hands its orders to the executor in this hub (`set_hand_over`)."""

    on = False


def hands_over() -> bool:
    """Whether auto-merge hands an attempt it orders to the hub's merge executor instead of the device
    (`agent_hub.automerge.store.decide`): the hub runs with `merge_executor` and `merge_criteria_hub` on, has the
    shared provider of DFX Agent's one App (`merging.jobs.tokens_of`) and keeps the workgroups' own merge constraints
    (`mergepolicy.engine.keeps_criteria`; without them the executor refuses every request, ADR-1316 D-7, ADR-1660
    section 5), which every process of the hub knows alike, whether it runs the executor's job or not. Never outside
    production (`real_dfx`), whatever was set."""
    return _HandOver.on and real_dfx()


def set_hand_over(on: bool) -> None:
    """Set `hands_over` at the hub's start (`agent_hub.app`) and back at its stop and in tests."""
    _HandOver.on = on


def configure(*, assessor: Assessor | None = None, writer_: Writer | None = None) -> None:
    """Set the assessor and the writer (`None` restores the fail-closed default)."""
    _InUse.assessor = Unassessed() if assessor is None else assessor
    _InUse.writer = Unconfigured() if writer_ is None else writer_
