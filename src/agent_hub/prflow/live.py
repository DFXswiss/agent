"""Step 5 of ADR-1661: the hub carries out the GitHub writes its orchestration recorded (`prflow.live`).

Every `LIVE_INTERVAL_SECONDS` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the hub's writer
is available (`WRITER`), one pass takes the recorded intents that are a GitHub write of this job (`KINDS`: `status`,
`draft_hold`, `ci_dispatch`, `ci_recover`, `ci_rerun`, `ci_cancel`, `ci_approve`), recorded in the mode `live` within
`LIVE_WINDOW` and without any row in `hub.core_pull_intent_run`, oldest first, in pages of `LIVE_LIMIT` after the last
one it read: it reads the next page while the page was full and fewer than `LIVE_LIMIT` intents got an outcome, at most
`PAGES` pages, so intents deferred for want of data (step 1) never starve newer ones. An intent recorded in the mode
`shadow` is never carried out: the shadow job records `live` only while `hub_pr_live` is on and the pull request's own
organization has a registered writer (`jobs.sweep`, `OrgWriters.registered`), so a head planned before keeps its shadow
record and is written from its next change.

Two writes have a job of their own, so each is written by exactly one path:

- **Ready.** The planner's own `ready` is always a record (`store.record_new` keeps it `shadow`) and this job never
  takes one. The hub marks a pull request ready only through `prflow.ready`, on the decision of auto-merge or of a
  session's request (`agent_hub.operations.readying`), which honour the pull request's setting, the workgroup's switch,
  a hold and the wait of a pull request and compensate a head that moved meanwhile. The planner reads none of that.
- **The start of the light checks while the review records decide** (`plan.hub_starts`): it is always recorded `live`,
  and the job `prflow.dispatch` alone carries it out, through this module's claim (`_one`) and without `hub_pr_live`;
  this job's pending read leaves it out (`_PENDING`), so it runs at most once.

While the records do not decide, the CI gate starts the light checks on the Review 1 comment. An unmarked `ci_dispatch`
therefore waits `GATE_SECONDS` after its record, and is written only when the light checks are still missing then.

Which repositories the hub may write to is the decision of each organization, never of this module (the owner's
clarification of 2026-12-19): the hub writes only through the writer its start registered for the intent's own
organization (`OrgWriters`), over that organization's existing connection or installation and its authorized
repository scope, in every environment alike. `WRITER` and `run_pass` take only an `OrgWriters`, so no single writer
can write for every organization. No organization has a writer until the start registers one, so a hub whose
configuration names none - DEV and STG, which never receive a real DFX credential - writes nothing, and a writer never
writes for another organization than its own.

Each intent is carried out at most once:

1. In a first transaction the job takes the hub's advisory lock of its key without waiting (another hub process that
   holds it carries it out) and, holding it, skips the intent when another process claimed or recorded it since the
   pending read. It revalidates the intent against the reader's newest row of the pull request (`store.read_pull`), in a
   repository still listed and coordinated: an intent whose repository belongs to another organization than the intent
   is recorded `refused:foreign_org` (`FOREIGN`) and never written; an intent of another head than the current one, or
   of a pull request that is no longer open, is `stale`, and so is a `draft_hold` of a draft; a `ci_cancel`, made for
   exactly a head the pull request left or a closed pull request, is `stale` the other way round, once the pull request
   is open at that head again. A `draft_hold`, `ci_dispatch`, `ci_recover`, `ci_rerun` or `ci_approve` is decided on the
   assessment of the head, so the job asks the assessor (`jobs.ASSESSOR`, the hub's own facts) again (`RECHECK`): a
   draft hold needs a hold, a dispatch or recovery a clean Review 1 and missing light checks (the second start after a
   time limit, a recovery with the detail `reason` = `plan.TIME_LIMIT`, needs light checks that only their time limit
   ended instead, `_time_limited`), a re-run failed light checks, the approval of a fork's held runs
   `fork_approval_allowed`. An assessment of exactly the head that refuses makes the intent `stale`; without one (the
   facts are not fresh, the assessor failed or answered another head) nothing is recorded and the intent is tried again
   by the next pass, until `LIVE_WINDOW` ends (`deferred`). The write then gets what it names from kept data only
   (`_filled`): the node ID the central reader keeps, and the runs `runs.py` picks from the mirror
   (`agent_hub.ghmirror.runs`). While either is missing or not current the intent is `deferred` as well, never guessed.
   An approval nothing kept proves is claimed and refused with the reason. A stale intent is recorded at once; any other
   is claimed (`claimed`), and the transaction commits.
2. The job hands the claimed write to the writer outside every database transaction, so a call to GitHub holds no row
   and no lock a request waits for (ADR-1191 section 3).
3. In a second transaction it records the outcome: `done`, `refused:<code>` (`WriteRefused`) or `failed` (any other
   error, logged with the key).

An intent with a claim is never run again, whether or not its outcome was recorded: a hub that stopped after the call,
or a second transaction that failed, leaves the claim, which counts as carried out at its time (`store.read_done`).
So a write happens at most once, never twice; the next head is planned and recorded anew.

**A writer that is registered but not ready** - right after a start, before the provider's first verification, or while
GitHub does not answer - loses no write: this job leaves the intents of its organization without a record (`waits`), and
the shadow job records no new write of it but a cancellation, so the planner plans it again in every pass until the
writer is ready (`jobs.decide`). An organization without a registered writer is refused as before (`ORG_REFUSED`).

**No write reads GitHub** (KONZEPT E-93), before, during or after the call. GitHub's `403` to an approval, which it also
answers for a run another approver released meanwhile, is therefore recorded as that refusal and not looked into.

The status `CONTEXT` (`agent/hub`) is always posted with the state `success` (`STATUS_STATE`), the explanation in its
description: until part 6 of ADR-1661 retires the A38 guard, readers still count every commit status as a check - the
guard's lifecycle (`agent_cli.pr_lifecycle`), the hub's derived class of a pull request (`agent_hub.pulls.derive`) and
the merge and approval gates of older runners - so a pending or failed explanation would hold a pull request or send it
back to draft. `state_of` is the state each explanation is to carry once that holds no more; it is not posted yet.

All GitHub functions of the agent run under one existing GitHub App, the DFX Agent App `dfx-agent` (the owner's
decision of 2026-12-19, which supersedes a separate merge App), each with its own least-privilege operation scope; no
new App or installation and no copied key. A `GitHubWriter`'s one authenticated call (`Call`) is handed to it by the
hub's start from the existing installation of the organization it is registered for, scoped to the writes of this
module (commit statuses, Ready and draft, the dispatch and re-run of the light workflows, the cancel, the approval of a
fork's held runs); this module adds no configuration key, environment variable or secret of its own and never a second
credential. Until the hub's start registers an organization's writer the job reads nothing and writes nothing, and
every recorded intent stays as it is (`OrgWriters` without any organization is not available). A `GitHubWriter`
never holds a token itself, and no token reaches a device, a session or a work VM. A merge is never written here: a
`merge_request` goes to the single merge executor (`handoff`, ADR-1660).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Protocol, cast
from uuid import UUID

from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import HUB_PR_LIVE, HUB_PR_ORCHESTRATION
from agent_hub.ghmirror import ci as mirror_ci
from agent_hub.ghmirror import runs as mirror_runs
from agent_hub.jobs import Job

from . import runs, store
from .assessors import Assessor
from .facts import FactsAssessor
from .plan import CONTEXT, RECORDS, TIME_LIMIT, WRITES, Assessment, IntentKind

LOG = logging.getLogger("agent_hub.prflow")
ORG_REFUSED = "org_not_authorized"
"""The refusal of a write whose organization has no registered writer (`OrgWriters`)."""
LIVE_INTERVAL_SECONDS = 30.0
LIVE_LIMIT = 100
LIVE_WINDOW = store.LIVE_WINDOW
DESCRIPTION_MAX = 140
"""GitHub's limit of a commit status description, in characters."""
LOCK = 1661_0005
"""The advisory lock class of a key being claimed (`pg_try_advisory_xact_lock(LOCK, hashtext(key))`)."""
CLAIMED = "claimed"
"""The row a write gets before its GitHub call (module docstring, step 1)."""
KINDS: frozenset[IntentKind] = WRITES - {"ready"}
"""The writes this job carries out; the hub's Ready has its own job (module docstring, `prflow.ready`)."""
RUN_KINDS = frozenset({"ci_cancel", "ci_rerun", "ci_approve"})
"""The writes that name workflow runs (`runs`)."""
START_KINDS = frozenset({"ci_dispatch", "ci_recover", "ci_rerun"})
"""The writes that need the light workflows of the repository."""
GATE_SECONDS = 120
"""How long an unmarked `ci_dispatch` waits for the CI gate's own start of the light checks (module docstring)."""
STATUS_STATE = "success"
"""The only state the hub posts its status `CONTEXT` with until part 6 of ADR-1661 (module docstring)."""
SUCCESS = frozenset({"merge_allowed", "ready_allowed", "release_needs_person"})
"""The explanations `state_of` maps to `success`; a hold, a defect, a failure or an off-route pull request maps to
`failure` (`FAILURE_MARKS`), everything else to `pending`."""
FAILURE_MARKS = ("held:", "defects", "failed", "refused", "not_a_route", "back_merge", "conflict")
FOREIGN = "refused:foreign_org"
"""The outcome of an intent whose repository belongs to another organization than the intent: never written."""
DEFERRED = "deferred"
"""The count of an intent the pass left for the next one: no assessment of exactly its head, data it needs missing or
not current, or a writer that is not ready (module docstring)."""


def _light_missing(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "missing"


def _time_limited(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "failed" and assessment.light_timed_out


def restarts(kind: str, detail: Mapping[str, Any]) -> bool:
    """The intent is the second start of a light run that only its time limit ended (`plan.TIME_LIMIT`). It and the
    recovery of a lost start never stand for each other, so a head gets one start for one reason (`_time_limited`)."""
    return kind == "ci_recover" and detail.get("reason") == TIME_LIMIT


RECHECK: Mapping[str, Callable[[Assessment], bool]] = {
    "draft_hold": lambda assessment: bool(assessment.holds),
    "ci_dispatch": _light_missing,
    "ci_recover": _light_missing,
    "ci_rerun": lambda assessment: assessment.light == "failed",
    "ci_approve": lambda assessment: assessment.fork_approval_allowed,
}
"""The writes decided on the assessment of the head, and what the assessment must still say right before the write
(module docstring, step 1); the second start after a time limit has a check of its own (`restarts`)."""

PAGES = 10
"""The most pages of `LIVE_LIMIT` pending intents one pass reads, so deferred intents never starve newer ones for a
whole pass and a pass still ends (module docstring)."""

_PENDING = (
    "SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail, i.recorded_at, i.id"
    " FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND (i.recorded_at, i.id) > (%s, %s) AND i.kind = ANY(%s) AND i.mode = 'live'"
    " AND (i.detail ->> 'records') IS DISTINCT FROM 'true'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s"
)
"""The next page of pending intents after a position (`recorded_at`, `id`) of the pass; never a start of the light
checks marked while the review records decide (`plan.RECORDS`), which only `prflow.dispatch` carries out, so this job
cannot claim it first with its own writer (Review 2 of #2441)."""
NODE = "SELECT node_id FROM hub.core_pull WHERE repo_id = %s AND number = %s"
"""GitHub's node ID of the pull request as the central reader keeps it (`agent_hub.pulls.graphql.Pull.node_id`, E-93;
the primary key of the reader's row)."""
LINEAR = (
    "SELECT linear_since, pushed_sha <> head_sha FROM hub.core_branch"
    " WHERE repo_id = %s AND name = %s AND unlisted_at IS NULL"
)
"""Since when the base only moved by pushes that were not forced (`agent_hub.pulls.handoff.LINEAR`), and whether the
reader keeps another head than the newest delivered push left; no row for a branch that is not listed."""
_RAN = "SELECT 1 FROM hub.core_pull_intent_run WHERE org_id = %s AND key = %s LIMIT 1"
_RUN = (
    "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT DO NOTHING"
)


class WriteRefused(Exception):
    """The writer or GitHub refused the write; `code` names why (lower case, at most 40 characters)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Write:
    """One recorded intent to carry out: the repository, the number, the head branch and the head it is for, and the
    organization the repository belongs to (None: no organization, which no `OrgWriters` writes for) and the base the
    reader's row names at the revalidation (`base`; an approval reads it, and the dispatch of a light workflow that
    takes it, `_inputs`). `runs` are the IDs of the workflow runs a cancellation, a re-run or an approval names,
    `unproven` why an approval left a held run out (`runs.Selection`), and `workflows` the light workflows the
    repository's trusted file names, for a repository `light.LIGHT` does not name."""

    repo: str
    number: int
    head_ref: str
    head_sha: str
    kind: str
    detail: Mapping[str, Any]
    org: UUID | None = None
    base: str = ""
    runs: tuple[int, ...] = ()
    unproven: str | None = None
    workflows: tuple[str, ...] = ()


class Writer(Protocol):
    def available(self) -> bool:
        """The writer holds the call of the agent's one GitHub App installation (module docstring)."""

    def write(self, write: Write) -> str | None:
        """Carry the write out; `WriteRefused` with a code when it cannot. A Ready answers the head GitHub marked ready
        (`_READY`), every other write None."""


class Unconfigured:
    """The writer until the hub's start hands it the call of the agent's one GitHub App installation (module
    docstring): never available."""

    def available(self) -> bool:
        return False

    def write(self, write: Write) -> None:
        raise WriteRefused("unconfigured")


class OrgWriters:
    """The writers of the organizations the hub's start registered, each over that organization's own existing
    connection or installation and its authorized repository scope (module docstring). A write goes only to the writer
    of its own organization (`Write.org`); one without an organization, of an organization without a registered writer
    or whose writer is not available is refused (`ORG_REFUSED`) before any call, so no organization's connection ever
    writes for another organization."""

    def __init__(self, writers: Mapping[UUID, Writer] | None = None) -> None:
        self._writers = dict(writers or {})

    def writer_of(self, org: UUID | None) -> Writer | None:
        """The available writer of `org`, None when it has none."""
        found = None if org is None else self._writers.get(org)
        return found if found is not None and found.available() else None

    def registered(self, org: UUID) -> bool:
        """The hub's start registered a writer of `org`, whether or not it can write now."""
        return org in self._writers

    def waits(self, org: UUID) -> bool:
        """`org` has a registered writer that is not ready now: its writes wait (module docstring)."""
        return self.registered(org) and self.writer_of(org) is None

    def available(self) -> bool:
        return any(writer.available() for writer in self._writers.values())

    def write(self, write: Write) -> str | None:
        writer = self.writer_of(write.org)
        if writer is None:
            raise WriteRefused(ORG_REFUSED)
        return writer.write(write)


WRITER: list[OrgWriters] = [OrgWriters()]
"""The writer of the passes: an `OrgWriters` without any organization until the hub's start registers the writer of the
installation's organization (`ready_writer.register`), which sends a `GitHubWriter`'s requests over that organization's
existing installation (module docstring); no other credential is ever set here."""

Call = Callable[[str, str, Mapping[str, Any] | None], tuple[int, Any]]
"""One authenticated call of the agent's one GitHub App installation (`dfx-agent`, scoped to this module's writes):
method, path below `https://api.github.com`, JSON body; the status and the parsed answer."""


def state_of(explanation: str) -> str:
    """The state the hub's explanation is to carry once part 6 of ADR-1661 retires the guard (`SUCCESS`,
    `FAILURE_MARKS`); until then every status is posted with `STATUS_STATE` (module docstring)."""
    if explanation in SUCCESS:
        return "success"
    if any(mark in explanation for mark in FAILURE_MARKS):
        return "failure"
    return "pending"


_READY = (
    "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id})"
    " { pullRequest { headRefOid isDraft } } }"
)
"""The Ready, answered with the head GitHub marked ready (the write's own answer, no read of its own, E-93): the hub's
job compares it with the head it decided (`prflow.ready`, ADR-1939 section 2), because the mutation takes no expected
head."""
_HEAD = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { clientMutationId } }"
_NODE_ID = re.compile(r"[A-Za-z0-9_=+/-]{1,128}")
"""The form of a node ID the central reader keeps (`hub.core_pull.node_id`)."""
_ENDED = 409
"""GitHub's answer to a cancellation or re-run of a run that already ended or already runs again: nothing left to do."""
PLATFORM_CI = "platform_ci"
"""The refusal of a start or re-run of GitHub workflows of a repository whose light checks the platform runs itself
(`light.PLATFORM`): the CI controller starts them on the Review 1 record, and no runner takes its GitHub jobs."""
PLATFORM_KINDS = frozenset({"ci_dispatch", "ci_recover", "ci_rerun"})
"""The writes that start a workflow again (`GitHubWriter.write`); a cancellation or approval starts none."""


def _answered_head(answer: object) -> str | None:
    """The head of `markPullRequestReadyForReview`'s answer (`pullRequest.headRefOid`); None when the answer names none
    in form (the hub then falls back to the reader, `readying.revert`)."""
    data = answer.get("data") if isinstance(answer, Mapping) else None
    marked = data.get("markPullRequestReadyForReview") if isinstance(data, Mapping) else None
    pull = marked.get("pullRequest") if isinstance(marked, Mapping) else None
    head = pull.get("headRefOid") if isinstance(pull, Mapping) else None
    return head if isinstance(head, str) and _HEAD.fullmatch(head) else None


class GitHubWriter:
    """The writer over the agent's App installation (module docstring). It sends exactly the requests of the write and
    never reads GitHub: a lifecycle write names the node ID in its detail (`no_node_id` without one), a cancellation, a
    re-run and an approval the IDs of their runs (`Write.runs`). `light` names the light workflow files of each
    repository (`owner/name` in lower case) that a dispatch starts with the inputs `head` and `pr` (and `base` where the
    workflow takes it, `_inputs`), as the CI gate of ADR-902 dispatches them; a repository it does not name refuses it
    (`no_light_workflows`). An approval posts the runs that were proven and then raises why a held one was left out
    (`Write.unproven`). A write of several runs or workflows goes on over all of them after a refusal, takes GitHub's
    `409` (the run already ended) as done, and raises the first other refusal after the last one."""

    def __init__(self, call: Call, light: Mapping[str, Sequence[str]]) -> None:
        self._call = call
        self._light = {repo.lower(): tuple(files) for repo, files in light.items()}

    def available(self) -> bool:
        return True

    def _ok(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
        status, answer = self._call(method, path, body)
        if status >= 400:
            raise WriteRefused(f"github_{status}")
        return answer

    def _each(self, posts: Iterable[tuple[str, Mapping[str, Any] | None]]) -> None:
        """Every post of `posts`, also after a refusal; the first refusal other than `_ENDED` after the last one."""
        refused: WriteRefused | None = None
        for path, body in posts:
            status, _ = self._call("POST", path, body)
            if status >= 400 and status != _ENDED and refused is None:
                refused = WriteRefused(f"github_{status}")
        if refused is not None:
            raise refused

    def write(self, write: Write) -> str | None:
        handlers: dict[str, Callable[[Write], str | None]] = {
            "status": self._status,
            "ready": self._lifecycle,
            "draft_hold": self._lifecycle,
            "ci_cancel": lambda found: self._posted(found, "cancel"),
            "ci_rerun": lambda found: self._posted(found, "rerun-failed-jobs"),
            "ci_dispatch": self._dispatch,
            "ci_recover": self._dispatch,
            "ci_approve": self._approve,
        }
        # The planner no longer emits these intents for a manual retry. Refuse older queued writes too.
        # The one retry that is the hub's: the second start of a run that only its time limit ended (`TIME_LIMIT`).
        manual = light.manual_retry(write.repo) and not restarts(write.kind, write.detail)
        if write.kind in {"ci_rerun", "ci_recover"} and manual:
            raise WriteRefused("manual_retry")
        # nor for a repository whose light checks the platform runs itself: no GitHub workflow of it is started
        if write.kind in PLATFORM_KINDS and light.platform_runs(write.repo):
            raise WriteRefused(PLATFORM_CI)
        handler = handlers.get(write.kind)
        if handler is None:
            raise WriteRefused("unknown_kind")
        return handler(write)

    def _status(self, write: Write) -> None:
        explanation = str(write.detail.get("description", ""))
        body = {"state": STATUS_STATE, "context": CONTEXT, "description": explanation[:DESCRIPTION_MAX]}
        self._ok("POST", f"/repos/{write.repo}/statuses/{write.head_sha}", body)

    def _lifecycle(self, write: Write) -> str | None:
        query = _READY if write.kind == "ready" else _DRAFT
        node = write.detail.get("node_id")  # the central reader's (E-93)
        if not isinstance(node, str) or _NODE_ID.fullmatch(node) is None:
            raise WriteRefused("no_node_id")
        answer = self._ok("POST", "/graphql", {"query": query, "variables": {"id": node}})
        if isinstance(answer, Mapping) and answer.get("errors"):
            raise WriteRefused("graphql_error")
        return _answered_head(answer) if write.kind == "ready" else None

    def _posted(self, write: Write, verb: str) -> None:
        self._each((f"/repos/{write.repo}/actions/runs/{ident}/{verb}", None) for ident in write.runs)

    def _files(self, write: Write) -> tuple[str, ...]:
        files = self._light.get(write.repo.lower())
        if not files:
            raise WriteRefused("no_light_workflows")
        return files

    def _approve(self, write: Write) -> None:
        self._posted(write, "approve")
        if write.unproven is not None:
            raise WriteRefused(write.unproven)

    def _dispatch(self, write: Write) -> None:
        files = self._files(write)
        self._each((f"/repos/{write.repo}/actions/workflows/{name}/dispatches", _inputs(write, name)) for name in files)


def _inputs(write: Write, name: str) -> dict[str, Any]:
    """The dispatch of the light workflow `name` for `write`: on the head branch with the inputs `head` and `pr`, and
    `base` - the base the reader's row names at the revalidation (`Write.base`) - where the workflow takes it as its
    repository's gate passes it (`light.takes_base`: DFXswiss/app's `pr.yml` otherwise runs its whole suite)."""
    inputs = {"head": write.head_sha, "pr": str(write.number)}
    if write.base and light.takes_base(write.repo, name):
        inputs["base"] = write.base
    return {"ref": write.head_ref, "inputs": inputs}


def _allowed(
    connection: Any, pull: store.Pull, kind: str, detail: Mapping[str, Any], assessor: Assessor
) -> bool | None:
    """The assessment of the head still allows a write decided on it (`RECHECK`); any other write is allowed. None
    without an assessment of exactly the head: the assessor answered none or another head, or failed."""
    check = _time_limited if restarts(kind, detail) else RECHECK.get(kind)
    if check is None:
        return True
    try:
        # a savepoint: a statement of the assessor that fails rolls back to here, so the claim goes on
        with connection.transaction():
            assessment = assessor.assess(connection, pull)
    except Exception:  # an assessor's failure is no assessment: the intent waits for the next pass
        LOG.exception("prflow.live assessor repo=%s number=%d failed", pull.repo_id, pull.view.number)
        return None
    if assessment is None or assessment.head_sha != pull.view.head_sha:
        return None
    return check(assessment)


def _light_files(connection: Any, repo: str, repo_id: UUID, number: int) -> tuple[str, ...]:
    """The light workflows the repository's trusted file names, for a repository `light.LIGHT` does not name."""
    from .dispatch import trusted_in  # noqa: PLC0415 - `dispatch` imports this module

    return () if light.workflows_of(repo) else trusted_in(connection, repo_id, number)[1]


def _picked(connection: Any, write: Write, repo_id: UUID, now: datetime, *, mirror: bool) -> Write | str:
    """The write with the runs the kept data names for it (`runs`); `DEFERRED` while the mirror does not answer or
    holds no run of a head whose runs a re-run or an approval names."""
    found = mirror_runs.pull_runs(connection, write.repo, write.number, write.head_sha, now, enabled=mirror)
    if found is None:
        return DEFERRED
    if write.kind == "ci_cancel":
        return replace(write, runs=runs.cancelled(found, write.number).ids)
    if not found.runs:
        return DEFERRED
    if write.kind == "ci_rerun":
        files = light.workflows_of(write.repo) or write.workflows
        return replace(write, runs=runs.rerun(found, write.number, files).ids)
    since, apart = connection.execute(LINEAR, (repo_id, write.base)).fetchone() or (None, False)
    target = runs.Target(write.number, write.head_sha, write.head_ref, write.base)
    chosen = runs.approved(found, target, None if apart else since)
    # the mirror and the reader disagree about the head or the base: one of them is behind, so neither proves anything
    if chosen.refused in runs.BEHIND or (apart and chosen.refused == runs.BASE_HISTORY):
        return DEFERRED
    return replace(write, runs=chosen.ids, unproven=chosen.refused)


def _filled(connection: Any, write: Write, repo_id: UUID, now: datetime, *, mirror: bool) -> Write | str:
    """The write with everything its request names, from kept data only (module docstring, step 1); `DEFERRED` while
    something is missing or not current. A marked start is `prflow.dispatch`'s, which names its workflows itself."""
    if write.kind == "draft_hold":
        row = connection.execute(NODE, (repo_id, write.number)).fetchone()
        if row is None or not isinstance(row[0], str):
            return DEFERRED
        return replace(write, detail={**write.detail, "node_id": row[0]})
    if write.kind in START_KINDS and write.detail.get(RECORDS) != "true":
        write = replace(write, workflows=_light_files(connection, write.repo, repo_id, write.number))
    return _picked(connection, write, repo_id, now, mirror=mirror) if write.kind in RUN_KINDS else write


def _gated(row: Sequence[Any], now: datetime) -> bool:
    """An unmarked first start whose head the CI gate may still start itself (`GATE_SECONDS`)."""
    marked = dict(row[6]).get(RECORDS) == "true"
    return row[4] == "ci_dispatch" and not marked and now - row[7] < timedelta(seconds=GATE_SECONDS)


def _left(row: Sequence[Any], view: Any, now: datetime) -> str | None:
    """Why the pull request's state alone ends or holds back a pending row: `stale`, `DEFERRED`, or None."""
    head_sha, kind = row[3], row[4]
    at_head = view.state == "open" and view.head_sha == head_sha
    # a cancellation is for a head the pull request left or a closed one: stale once it is open at that head again
    if at_head == (kind == "ci_cancel") or (kind == "draft_hold" and view.draft):
        return "stale"
    return DEFERRED if _gated(row, now) else None


def _revalidated(
    connection: Any, row: Sequence[Any], assessor: Assessor, now: datetime, *, mirror: bool = False
) -> Write | str:
    """The write of a pending row against the reader's newest row (module docstring, step 1); `stale` when it is
    stale, `DEFERRED` when the head has no assessment now or the write needs data that is missing, `FOREIGN` when the
    repository belongs to another organization than the intent. `mirror`: the mirror's switches are on."""
    org, repo_id, number, head_sha, kind, _, detail = row[:7]
    pull = store.read_pull(connection, cast(UUID, repo_id), int(number))
    if pull is None:
        return "stale"
    if pull.org_id != org:
        return FOREIGN
    view = pull.view
    left = _left(row, view, now)
    if left is not None:
        return left
    allowed = _allowed(connection, pull, str(kind), dict(detail), assessor)
    if allowed is None:
        return DEFERRED
    if not allowed:
        return "stale"
    write = Write(
        pull.full_name,
        int(number),
        view.head_ref,
        str(head_sha),
        str(kind),
        dict(detail),
        org=pull.org_id,
        base=view.base,
    )
    return _filled(connection, write, cast(UUID, repo_id), now, mirror=mirror)


def _claim(
    connection: Any, row: Sequence[Any], now: datetime, assessor: Assessor, *, mirror: bool = False
) -> tuple[str | None, Write | None]:
    """Step 1 of the module docstring: (`stale`, None) for an intent recorded stale, (`FOREIGN`, None) for one recorded
    refused because its repository belongs to another organization, (`DEFERRED`, None) for one left
    for the next pass without a record, (`claimed`, its write) for one claimed, (None, None) when another process
    holds its lock or claimed it first."""
    org, key = cast(UUID, row[0]), str(row[5])
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (LOCK, key)).fetchone()
    if not locked or not locked[0]:
        return None, None
    # another process may have claimed it and committed between the pending read and this lock
    if connection.execute(_RAN, (org, key)).fetchone() is not None:
        return None, None
    found = _revalidated(connection, row, assessor, now, mirror=mirror)
    if found == DEFERRED:
        return DEFERRED, None
    write = found if isinstance(found, Write) else None
    outcome = found if isinstance(found, str) else CLAIMED
    connection.execute(_RUN, (uuid7(), org, key, outcome, now))
    return outcome, write


def _carried_out(row: Sequence[Any], write: Write, writer: Writer) -> str:
    """Step 2 of the module docstring, outside every transaction: the outcome of the write."""
    try:
        writer.write(write)
    except WriteRefused as refused:
        return f"refused:{refused.code}"
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("prflow.live key=%s org=%s failed", row[5], row[0])
        return "failed"
    return "done"


def _one(
    pool: Any, row: Sequence[Any], now: datetime, writer: Writer, assessor: Assessor, *, mirror: bool = False
) -> str:
    """Steps 1 to 3 of the module docstring for one pending intent; the name it is counted by."""
    if isinstance(writer, OrgWriters) and writer.waits(cast(UUID, row[0])):
        return DEFERRED  # registered but not ready: the write waits without a record
    try:
        with transaction(pool) as connection:
            outcome, write = _claim(connection, row, now, assessor, mirror=mirror)
        if write is not None:
            outcome = _carried_out(row, write, writer)
            with transaction(pool) as connection:
                connection.execute(_RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, now))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.live key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(
    pool: Any, now: datetime, writer: OrgWriters, assessor: Assessor | None = None, *, mirror: bool = False
) -> dict[str, int]:
    """One pass of the live job (module docstring); the count of each outcome (`locked` for an intent another process
    holds, `deferred` for one left for the next pass, `error` for one whose transaction failed). Only an `OrgWriters`
    carries writes out, so every write goes through its own organization's writer; any other writer passes nothing.
    `mirror`: the mirror's switches are on (`ghmirror.ci.enabled_in`); off, a write that names runs is deferred."""
    if not isinstance(writer, OrgWriters) or not writer.available():
        return {}
    deciding = FactsAssessor() if assessor is None else assessor
    counted: dict[str, int] = {}
    start = now - LIVE_WINDOW
    after: tuple[Any, Any] = (start, UUID(int=0))
    handled = 0
    for _ in range(PAGES):
        with transaction(pool) as connection:
            params = (start, after[0], after[1], sorted(KINDS), LIVE_LIMIT)
            rows = connection.execute(_PENDING, params).fetchall()
        for row in rows:
            name = _one(pool, row, now, writer, deciding, mirror=mirror)
            counted[name] = counted.get(name, 0) + 1
            handled += name not in (DEFERRED, "locked")
        if len(rows) < LIVE_LIMIT or handled >= LIVE_LIMIT:
            break
        after = (rows[-1][7], rows[-1][8])
    if counted:
        LOG.info("prflow.live %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while both switches are on (module docstring), with the shadow job's assessor; the writer of
    each organization decides where it writes (`OrgWriters`)."""
    from .jobs import ASSESSOR  # noqa: PLC0415 - `jobs` imports this module for its job list

    switches = context.config.features
    if not (switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(HUB_PR_LIVE)):
        return {}
    mirror = mirror_ci.enabled_in(switches)
    return run_pass(context.pool, context.clock(), WRITER[0], ASSESSOR[0], mirror=mirror)


JOBS = (Job("prflow.live", LIVE_INTERVAL_SECONDS, sweep),)
