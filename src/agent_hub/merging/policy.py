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
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

ANSWER_SECONDS = 30
"""The longest an assessment or a write may take: an implementation bounds its own calls by it, so each fits well
inside the executor's lease (`executor.LEASE_SECONDS`), which the executor renews right before the write."""
HEAD_CRITERIA = frozenset({"branch_protected", "checks_not_green", "approvals_missing"})
"""The refusals of the workgroup's own merge criteria (`agent_hub.mergepolicy.constraints.KeptCriteria`, ADR-1316 D-7)
that refuse exactly the pinned head on facts the hub read: the executor records the first reason of a failed
assessment as the request's reason when it is one of them (`executor._cleared`), so auto-merge takes it as a refusal of
the head and waits for new facts, as a refusal of the head always counted (`agent_hub.automerge.store._executed`)."""


@dataclass(frozen=True)
class Pinned:
    """A request as the executor hands it to the assessor and the writer: its pinned target, who asked (`person`: a
    person under a grant, else the hub's own path of `origin`) and its attempts so far. `workflows`: whether the
    pinned head changes a file below `.github/workflows/` against its base, from the kept facts of exactly that head
    (`agent_hub.automerge.hubfacts.WORKFLOWS`, read by the executor right before a write, `executor.scoped`), in three
    states: True (it does: the writer asks for the operation `merge.workflows`), False (it does not: `merge`) and None
    (not known - a cut or unread file list, facts of another head, none at all or a build without the fact: the writer
    asks for `merge.workflows` first and, when the installation refuses it for good, writes with `merge` and lets
    GitHub's own refusal decide; ADR-1759 section 3)."""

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
    workflows: bool | None = None
    check: Callable[[], None] | None = field(default=None, compare=False, repr=False)
    """The executor's check of what the write rests on (`executor._proof`): the conditions on rules documents
    (ADR-4767), no link set `off` for a merge the hub asked for by itself (`executor.OPT_OUT`), a merge owner's
    exemption, the word that lets Review 2 follow the merge, and the kept facts the head was assessed on. The writer
    calls it right before every send of the merge write - the merge call, its send again after a `401`, the one write
    more with `workflows` and the enqueue - after any token it fetched for it: it raises `ProofLost` when one of them
    holds no more, and nothing is sent (follow-up of #4526, point S4; #4601). None only before the executor set it."""


class ProofLost(Exception):
    """What a write rests on no longer holds right before its send (`Pinned.check`): nothing was sent, and the executor
    assesses the request again. The text is the reason: `executor.OWNER_CHANGED` for the merge owner's exemption (then
    under the rules of everybody else), `executor.REVIEW_CHANGED` for the word that lets Review 2 follow the merge,
    `FACTS_PENDING` for the kept facts of the head, or, each refusing the request instead, `executor.OPT_OUT` for a link
    set `off` or one of `rulesrelease.REASONS`."""


OUTSIDE = "records_outside"
"""The origin of a request for a pull request outside the core repositories (switch `pull_records_outside_hub`,
`agent_hub.merging.requests.OUTSIDE`): the hub's assessor judges it on the hub's own build of its row
(`agent_hub.records.outside_merge`)."""
FACTS_PENDING = "facts_pending"
"""The one reason of an assessment that could not judge the head because the hub has no fresh facts of it yet
(`agent_hub.mergepolicy.engine.HubAssessor`; the engine's verdict `unknown` on its rule `facts`): no fact of the head
failed, so the executor keeps the request queued and assesses it again once the reader built the facts - a live request
makes them due first (`agent_hub.automerge.hubfacts.due`) - instead of refusing it (incident of 2026-12-22: agent#2035
was refused three times for it and then merged by hand)."""
APPROVALS_MISSING = "approvals_missing"
WORKFLOWS_REFUSED = "workflows_permission_missing"
"""The code and the reason of a merge that changes a workflow file and lacks the permission `workflows` (ADR-1759
section 3): GitHub refused it for that permission (`merging.github_writer.workflows_refusal`), or the facts of the head
name a workflow change and the installation does not grant `merge.workflows` for good (`permission_missing`,
`not_granted`) while it grants `merge`. It
refuses exactly the head and ends the request at once - never put back and tried again without end - so a person sees
what is missing (`agent_hub.automerge.store.HEAD_REFUSALS`)."""
NOT_MERGEABLE = "not_mergeable"
"""The rule of the assessment that fails while GitHub does not report the head as cleanly mergeable: also while only the
approving review is missing (`agent_hub.automerge.release_hold`)."""
REVIEW_PENDING = "github_approval_pending"
"""The reason of a release request that waits for the GitHub approval of its head (ADR-1821 section 7,
`executor._review_wait`)."""
FROZEN = "frozen"
"""The first reason of an assessment that found the organization's merges frozen (the stored decision's gate
`agent_hub.evaluation.decide.FROZEN`, ADR-2363): nothing of the head failed, so the executor puts the request back to
`queued` without an attempt, as its own freeze check does (`executor.REQUEUED`), also when the freeze ended before its
second check, and never refuses it."""


Generation = tuple[datetime, datetime]
"""The generation of the kept facts of a head: `built_at` and `source_read_at` of its row of `hub.core_pull_facts`,
which every build, renewal and carry writes anew."""


@dataclass(frozen=True)
class Assessment:
    """The decision engine's verdict on exactly `head_sha`: `passes` only when every condition holds."""

    passes: bool
    head_sha: str
    policy_version: str | None
    method: str | None = None
    reasons: tuple[str, ...] = ()
    blockers: tuple[str, ...] = ()
    """Every condition that blocks the head, in the order of the assessment (ADR-1822): the request keeps them when it
    is refused, so a person sees each one; empty for an assessor that names only `reasons`."""
    owned: bool = False
    """The assessment found the pull request to be a merge owner's (`agent_hub.automerge.owners`), so it lifted that
    person's exemption: the executor writes it only while that authority still holds (`executor._owner_gone`)."""
    follows: bool = False
    """It passes without a clean Review 2, which follows the merge (ADR-1153): the executor writes it only while a
    release or the organization's setting still says so (`executor._follow_gone`)."""
    generation: Generation | None = field(default=None, compare=False)
    """Which kept facts of the head the assessment judged: the executor writes the merge only while exactly they are
    kept and still decide (`executor._facts_moved`). None for an assessment that judged no kept facts of a core pull
    request (no fresh ones, a pull request outside the core repositories, a test double): nothing more is checked."""


@dataclass(frozen=True)
class Written:
    """The writer's answer: `merged` with the merge commit, `enqueued` into the base's merge queue (ADR-1471: GitHub
    merges it once its required check passed on the merge result), `refused` with GitHub's code, or `unclear` (a
    timeout or a lost answer: never retried blindly, ADR-1660 section 4)."""

    outcome: str
    merge_sha: str | None = None
    code: str | None = None
    status: int | None = None
    """GitHub's HTTP status of a refusal of the merge or the enqueue (`github_writer.refusal_cause`), None otherwise."""
    cause: str | None = None
    """The class of that refusal (`github_writer.CAUSES`): kept in the audit row only, no decision reads it."""


class Assessor(Protocol):
    def version(self, connection: Any, repo: str, base: str) -> str | None: ...

    def assess(self, request: Pinned) -> Assessment: ...


class Writer(Protocol):
    def available(self) -> bool: ...

    def merged_at(self, request: Pinned) -> str | None: ...

    def merge(self, request: Pinned, method: str) -> Written: ...

    def queued(self, request: Pinned) -> bool: ...

    def dequeue(self, request: Pinned) -> str | None: ...


REMOVED = "removed"
"""`Writer.dequeue`: the pull request is out of the merge queue because the writer took it out - GitHub's answer names
the entry it removed -, so the queue did not merge it."""
GONE = "gone"
"""`Writer.dequeue`: the pull request was not in the merge queue any more before anything was sent. Its queue may have
merged it, and GitHub's read of the pull request may not show that yet (`executor._out_of_queue`). None instead of both:
not known to be out, also where GitHub's answer to the removal does not name the entry it removed."""


def writable_orgs(writer: Writer) -> frozenset[str] | None:
    """The organizations `writer` can write for now, read from memory (`AppWriter.organizations`: the organization
    whose installation the shared provider holds while it is verified, else none); None for a writer without such a
    limit (a test double, a simulator). The executor claims only requests of these organizations (`executor._BASES`),
    so a request of an organization that cannot be written for is neither claimed, put back nor audited."""
    organizations = getattr(writer, "organizations", None)
    return None if organizations is None else frozenset(str(org) for org in organizations())


class TokenUnavailable(Exception):
    """The shared credential provider gave no token for the asked scope: its `code` (for example `not_configured`,
    `identity_mismatch`, `scope_refused`, `not_granted`, `repo_outside_account`, `repo_outside_scope`, `throttled`,
    `unreachable`), never a token or a key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TokenSource(Protocol):
    """The hub's shared credential provider of the one GitHub App of DFX Agent (the owner's decision of 2026-12-19):
    a short-lived installation token limited to exactly one repository (`owner/name`, lower case) and
    exactly the named repository permissions - never an installation-wide token or a token with other permissions,
    also not as a fallback, and only for the organization that asked (`org`, the request's `Pinned.org`): a token for
    another organization than the one whose installation the provider holds is refused (ADR-1759 section 1). `token`
    raises `TokenUnavailable` when it cannot give exactly that; `drop` forgets a token GitHub refused (`401`), so the
    next `token` exchanges a new one for the same scope. `ready` tells from memory alone - no socket, network or
    database read - whether a token can be given now; the writer is available only while it is, so the executor
    claims nothing before (ADR-1759 section 7). `organizations` names, likewise from memory, the organizations a token
    can be given for now (empty while not ready), so the executor claims no request of another organization."""

    def ready(self) -> bool: ...

    def organizations(self) -> frozenset[str]: ...

    def token(self, repo: str, permissions: Mapping[str, str], *, org: str) -> str: ...

    def drop(self, repo: str, permissions: Mapping[str, str], token: str, *, org: str) -> None: ...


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

    def dequeue(self, request: Pinned) -> str | None:
        return GONE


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
    """Whether auto-merge hands its orders to the executor in this hub (`set_hand_over`), and where the organizations
    it may hand over for are read from (`hand_over_orgs`)."""

    on = False
    writable: Callable[[], frozenset[str]] | None = None
    watched = False


def grant_watched() -> bool:
    """Whether this hub watches the grant of the permission `workflows` for the executor's writes, from memory: the
    writer's token source is the shared provider of DFX Agent's one App (`merging.jobs.SHARED`), whose job
    `dfx_app.verify` decides auto-merge's refusals for that permission again once a verification shows the grant
    (`agent_hub.automerge.granted`). Only then does auto-merge keep such a refusal waiting for a new head or the grant
    (`agent_hub.automerge.store.LACKING_FACTS`); with the organization's own installation as the writer nothing would
    ever clear that wait, so the refusal keeps its facts and new facts order again (Review 2 of #4187 at 515e2272)."""
    return _HandOver.watched


def set_grant_watched(on: bool) -> None:
    """Set `grant_watched` at the hub's start (`agent_hub.app`, by `merging.jobs.source_of`) and back at its stop and
    in tests."""
    _HandOver.watched = on


def hands_over() -> bool:
    """Whether auto-merge hands an attempt it orders to the hub's merge executor (`agent_hub.automerge.store.decide`;
    without it the link waits `executor_unavailable`, no device merges since WP-29a): the hub runs with
    `merge_executor` and `merge_criteria_hub` on, has the shared provider of DFX Agent's one App
    (`merging.jobs.tokens_of`) and keeps the workgroups' own merge constraints (`mergepolicy.engine.keeps_criteria`;
    without them the executor refuses every request, ADR-1316 D-7, ADR-1660 section 5), which every process of the
    hub knows alike, whether it runs the executor's job or not. These are the global conditions; per link, auto-merge
    hands over only for an organization the merge writer can write for now (`hand_over_orgs`, read once per report
    from memory) and a judged workgroup (`automerge.store._writable`, `_judged`)."""
    return _HandOver.on


def set_hand_over(on: bool, *, writable: Callable[[], frozenset[str]] | None = None) -> None:
    """Set `hands_over` at the hub's start (`agent_hub.app`) and back at its stop and in tests; `writable`: the
    organizations the shared provider can give a writer's token for now (`TokenSource.organizations`, memory only),
    the same source the executor's writer reads (`writable_orgs`)."""
    _HandOver.on = on
    _HandOver.writable = writable if on else None


def hand_over_orgs() -> frozenset[str] | None:
    """The organizations auto-merge may hand an attempt over for now, from memory and with no statement: those the
    shared provider of the hub's start can give a writer's token for (`set_hand_over`), else those of the writer in
    use (`writable_orgs`, as the executor claims only their requests, `executor._BASES`); None only for a writer
    without such a limit (a test double). Empty while the provider is not ready (no key yet, a failed delivery, a
    refusal): a request of any other organization would never be claimed, so its link waits
    `executor_unavailable` (ADR-1660 section 3, WP-29a)."""
    if _HandOver.writable is not None:
        return frozenset(str(org).lower() for org in _HandOver.writable())
    found = writable_orgs(writer())
    return None if found is None else frozenset(org.lower() for org in found)


def configure(*, assessor: Assessor | None = None, writer_: Writer | None = None) -> None:
    """Set the assessor and the writer (`None` restores the fail-closed default)."""
    _InUse.assessor = Unassessed() if assessor is None else assessor
    _InUse.writer = Unconfigured() if writer_ is None else writer_
