"""Step 5 of ADR-1661: the hub carries out the GitHub writes its orchestration recorded (`prflow.live`).

Every `LIVE_INTERVAL_SECONDS` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the hub's writer
is available (`WRITER`), one pass takes the recorded intents that are a GitHub write of the hub (`plan.WRITES`:
`status`, `ready`, `draft_hold`, `ci_dispatch`, `ci_recover`, `ci_rerun`, `ci_cancel`, `ci_approve`), recorded in the
mode `live` within `LIVE_WINDOW` and without any row in `hub.core_pull_intent_run`, oldest first, in pages of
`LIVE_LIMIT` after the last one it read: it reads the next page while the page was full and fewer than `LIVE_LIMIT`
intents got an outcome, at most `PAGES` pages, so intents deferred for want of an assessment (step 1) never starve
newer ones. An intent recorded in the mode `shadow` is never carried out: the shadow job records `live` only while
`hub_pr_live` is on and the pull request's own organization has a writer (`jobs.sweep`, `OrgWriters.writer_of`), so a
head planned before keeps its shadow record and is written from its next change. The one exception is the start of the
light checks while the review records decide (`plan.hub_starts`): it is always recorded `live`, and the job
`prflow.dispatch` alone carries it out, through this module's claim (`_one`) and without `hub_pr_live`; this job's
pending read leaves it out (`_PENDING`), so it runs at most once and only through the role `coordinator`.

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
   pending read. It revalidates the intent against the reader's newest row of the pull request (`store.read_pull`), in
   a repository still listed and coordinated: an intent whose repository belongs to another organization than the
   intent is recorded `refused:foreign_org` (`FOREIGN`) and never written; an intent of another head than the
   current one, or of a pull request that is no longer open, is `stale`; a `ci_cancel`, made for exactly a head the
   pull request left or a closed pull request, is `stale` the other way round, once the pull request is open at that
   head again. A `ready`, `draft_hold`, `ci_dispatch`, `ci_recover`, `ci_rerun` or `ci_approve` is decided on the
   assessment of the head, so the job asks the assessor (`jobs.ASSESSOR`, the hub's own facts) again (`RECHECK`):
   Ready needs `ready_allowed`, a draft hold a hold, a dispatch or recovery a clean Review 1 and missing light checks
   (the second start after a time limit, a recovery with the detail `reason` = `plan.TIME_LIMIT`, needs light checks
   that only their time limit ended instead, `_time_limited`), a re-run failed light checks, the
   approval of a fork's held runs `fork_approval_allowed`. An
   assessment of exactly the head that refuses makes the intent `stale`; without one (the facts are not fresh, the
   assessor failed or answered another head) nothing is recorded and the intent is tried again by the next pass,
   until `LIVE_WINDOW` ends (`deferred`). A stale intent is recorded at once; any other is claimed (`claimed`), and
   the transaction commits.
2. The job hands the claimed write to the writer outside every database transaction, so a call to GitHub holds no row
   and no lock a request waits for (ADR-1191 section 3).
3. In a second transaction it records the outcome: `done`, `refused:<code>` (`WriteRefused`) or `failed` (any other
   error, logged with the key).

An intent with a claim is never run again, whether or not its outcome was recorded: a hub that stopped after the call,
or a second transaction that failed, leaves the claim, which counts as carried out at its time (`store.read_done`).
So a write happens at most once, never twice; the next head is planned and recorded anew.

The status `CONTEXT` (`agent/hub`) is always posted with the state `success` (`STATUS_STATE`), the explanation in its
description: until part 6 of ADR-1661 retires the A38 guard, readers still count every commit status as a check - the
guard's lifecycle (`agent_cli.pr_lifecycle`), the hub's derived class of a pull request (`agent_hub.pulls.derive`) and
the merge and approval gates of older runners - so a pending or failed explanation would hold a pull request or send it
back to draft. `state_of` is the state each explanation is to carry once that holds no more; it is not posted yet.

All GitHub functions of the agent run under one existing GitHub App, the DFX Agent App `dfx-agent` (the owner's
decision of 2026-12-19, which supersedes a separate merge App), each with its own least-privilege operation scope; no
new App or installation and no copied key. A `GitHubWriter`'s one authenticated call (`Call`) is handed to it by the
hub's start from the existing installation of the organization it is registered for, scoped to the writes of this
module (commit statuses, Ready and draft, the dispatch, re-run and cancel of the light workflows, the approval of a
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
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast
from urllib.parse import quote
from uuid import UUID

from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import HUB_PR_LIVE, HUB_PR_ORCHESTRATION
from agent_hub.jobs import Job

from . import store
from .assessors import Assessor
from .facts import FactsAssessor
from .plan import CONTEXT, TIME_LIMIT, WRITES, Assessment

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
RUN_PAGES = 5
"""The most pages of a head's workflow runs (`per_page` 100) a cancellation or re-run reads."""
STATUS_STATE = "success"
"""The only state the hub posts its status `CONTEXT` with until part 6 of ADR-1661 (module docstring)."""
SUCCESS = frozenset({"merge_allowed", "ready_allowed", "release_needs_person"})
"""The explanations `state_of` maps to `success`; a hold, a defect, a failure or an off-route pull request maps to
`failure` (`FAILURE_MARKS`), everything else to `pending`."""
FAILURE_MARKS = ("held:", "defects", "failed", "refused", "not_a_route", "back_merge", "conflict")
FOREIGN = "refused:foreign_org"
"""The outcome of an intent whose repository belongs to another organization than the intent: never written."""
DEFERRED = "deferred"
"""The count of an intent the pass left for the next one: no assessment of exactly its head (module docstring)."""


def _light_missing(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "missing"


def _time_limited(assessment: Assessment) -> bool:
    return assessment.review1 == "clean" and assessment.light == "failed" and assessment.light_timed_out


def restarts(kind: str, detail: Mapping[str, Any]) -> bool:
    """The intent is the second start of a light run that only its time limit ended (`plan.TIME_LIMIT`). It and the
    recovery of a lost start never stand for each other, so a head gets one start for one reason (`_time_limited`)."""
    return kind == "ci_recover" and detail.get("reason") == TIME_LIMIT


RECHECK: Mapping[str, Callable[[Assessment], bool]] = {
    "ready": lambda assessment: assessment.ready_allowed,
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
    takes it, `_inputs`)."""

    repo: str
    number: int
    head_ref: str
    head_sha: str
    kind: str
    detail: Mapping[str, Any]
    org: UUID | None = None
    base: str = ""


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

    def available(self) -> bool:
        return any(writer.available() for writer in self._writers.values())

    def write(self, write: Write) -> str | None:
        writer = self.writer_of(write.org)
        if writer is None:
            raise WriteRefused(ORG_REFUSED)
        return writer.write(write)


WRITER: list[OrgWriters] = [OrgWriters()]
"""The writer of the passes: an `OrgWriters` without any organization until the hub's start registers an
organization's writer, a `GitHubWriter` over the call of that organization's existing installation (module docstring);
no other credential is ever set here."""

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


_ACTIVE = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
_RERUN = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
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
_NOT_WAITING = 403
"""GitHub's answer to the approval of a run that no longer waits (also of one that may not be approved): the run is
read again to tell them apart (`GitHubWriter._released`)."""
_PER_PAGE = 100
PLATFORM_CI = "platform_ci"
"""The refusal of a start or re-run of GitHub workflows of a repository whose light checks the platform runs itself
(`light.PLATFORM`): the CI controller starts them on the Review 1 record, and no runner takes its GitHub jobs."""
PLATFORM_KINDS = frozenset({"ci_dispatch", "ci_recover", "ci_rerun"})
"""The writes that start a workflow again (`GitHubWriter.write`); a cancellation or approval starts none."""


_LIFECYCLE = frozenset({"reopened", "base_ref_changed", "base_ref_force_pushed"})
"""The issue events after which a run without a pull request link may belong to an earlier cycle or base (the guard's
`_belongs_to_pull`)."""


def _time(value: object) -> datetime | None:
    """GitHub's ISO time with its zone; None out of form."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _answered_head(answer: object) -> str | None:
    """The head of `markPullRequestReadyForReview`'s answer (`pullRequest.headRefOid`); None when the answer names none
    in form (the hub then falls back to the reader, `readying.revert`)."""
    data = answer.get("data") if isinstance(answer, Mapping) else None
    marked = data.get("markPullRequestReadyForReview") if isinstance(data, Mapping) else None
    pull = marked.get("pullRequest") if isinstance(marked, Mapping) else None
    head = pull.get("headRefOid") if isinstance(pull, Mapping) else None
    return head if isinstance(head, str) and _HEAD.fullmatch(head) else None


def _held(run: Mapping[str, Any]) -> bool:
    """GitHub holds the run for an approval: listed with the status `action_required`, or completed with that
    conclusion, as the run itself reads."""
    status = run.get("status")
    return status == "action_required" or (status == "completed" and run.get("conclusion") == "action_required")


class GitHubWriter:
    """The writer over the agent's App installation (module docstring). `light` names the light workflow files of
    each repository (`owner/name` in lower case) that a dispatch starts with the inputs `head` and `pr` (and `base`
    where the workflow takes it, `_inputs`), as the CI gate of ADR-902 dispatches them, and the only runs a re-run
    starts again; a repository it does not name refuses both
    (`no_light_workflows`). An approval (`ci_approve`) first reads the pull request: it must be open at exactly the
    write's head and branch (`head_moved`) and base (`base_moved`), name its fork (`no_head_repo`), and be the only
    open pull request of that fork's branch (`head_shared`); then it approves every initial `pull_request` run GitHub
    holds for exactly that fork, head and branch (`action_required`, attempt the integer 1) that belongs to this pull
    request, its base and its open cycle (`_of_this_pull`: created no earlier than the pull request, linked to exactly
    its number, head and base, or without links only while no reopen or base change followed the run), whatever its
    workflow, as the A38 guard's `workflow_approval` does; it needs no light workflows. It is a write of production
    only (the owner's rule of 2026-12-19: DEV and STG have no real access to the repositories). A `403` to an approval
    is done when the run, read again, no longer waits (another approver released it), and a refusal otherwise. A
    cancellation, re-run, approval or dispatch of several runs or workflows goes on over all of them after a refusal,
    takes GitHub's `409` (the run already ended) as done, and raises the first other refusal after the last one; the
    runs of a head are read in pages of 100, at most `RUN_PAGES`."""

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

    def _runs(self, write: Write) -> list[Mapping[str, Any]]:
        found: list[Mapping[str, Any]] = []
        for page in range(1, RUN_PAGES + 1):
            path = f"/repos/{write.repo}/actions/runs?head_sha={write.head_sha}&per_page={_PER_PAGE}&page={page}"
            answer = self._ok("GET", path)
            runs = answer.get("workflow_runs") if isinstance(answer, Mapping) else None
            listed = runs if isinstance(runs, list) else []
            found += [run for run in listed if isinstance(run, Mapping)]
            if len(listed) < _PER_PAGE:
                break
        return found

    def _node(self, write: Write) -> str:
        answer = self._ok("GET", f"/repos/{write.repo}/pulls/{write.number}")
        node = answer.get("node_id") if isinstance(answer, Mapping) else None
        if not isinstance(node, str) or not node:
            raise WriteRefused("no_node_id")
        return node

    def write(self, write: Write) -> str | None:
        handlers: dict[str, Callable[[Write], str | None]] = {
            "status": self._status,
            "ready": self._lifecycle,
            "draft_hold": self._lifecycle,
            "ci_cancel": self._cancel,
            "ci_rerun": self._rerun,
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
        # the node ID the central reader keeps, where the write names it (the hub's own Ready of WP-29b, E-93: no read
        # of GitHub of its own); else read from the pull request as before
        named = write.detail.get("node_id")
        node = named if isinstance(named, str) and _NODE_ID.fullmatch(named) else self._node(write)
        answer = self._ok("POST", "/graphql", {"query": query, "variables": {"id": node}})
        if isinstance(answer, Mapping) and answer.get("errors"):
            raise WriteRefused("graphql_error")
        return _answered_head(answer) if write.kind == "ready" else None

    def _cancel(self, write: Write) -> None:
        active = [run for run in self._runs(write) if run.get("status") in _ACTIVE]
        self._each((f"/repos/{write.repo}/actions/runs/{run.get('id')}/cancel", None) for run in active)

    def _files(self, write: Write) -> tuple[str, ...]:
        files = self._light.get(write.repo.lower())
        if not files:
            raise WriteRefused("no_light_workflows")
        return files

    def _rerun(self, write: Write) -> None:
        # only the light checks: a heavy suite, the guard or a release workflow starts only by hand (ADR-902)
        paths = {f".github/workflows/{name}" for name in self._files(write)}
        red = [
            run
            for run in self._runs(write)
            if run.get("path") in paths and run.get("status") == "completed" and run.get("conclusion") in _RERUN
        ]
        self._each((f"/repos/{write.repo}/actions/runs/{run.get('id')}/rerun-failed-jobs", None) for run in red)

    def _fork(self, write: Write) -> tuple[str, Mapping[str, Any]]:
        """The fork (in lower case) and the pull request as just read: exactly this open pull request at the write's
        head, branch and base (the base its facts were assessed for), whose fork branch no other open pull request
        shares (`head_moved`, `base_moved`, `no_head_repo`, `head_shared` otherwise); a run is approved only for it."""
        pull = self._ok("GET", f"/repos/{write.repo}/pulls/{write.number}")
        head = pull.get("head") if isinstance(pull, Mapping) else None
        if (
            not isinstance(pull, Mapping)
            or not isinstance(head, Mapping)
            or pull.get("state") != "open"
            or head.get("sha") != write.head_sha
            or head.get("ref") != write.head_ref
        ):
            raise WriteRefused("head_moved")
        base = pull.get("base")
        if not isinstance(base, Mapping) or base.get("ref") != write.base:
            raise WriteRefused("base_moved")  # retargeted since its facts were assessed: they name another base
        source = head.get("repo")
        fork = source.get("full_name") if isinstance(source, Mapping) else None
        if not isinstance(fork, str) or "/" not in fork:
            raise WriteRefused("no_head_repo")
        selector = quote(f"{fork.split('/', 1)[0]}:{write.head_ref}", safe="/:")
        listed = self._ok("GET", f"/repos/{write.repo}/pulls?state=open&head={selector}&per_page={_PER_PAGE}")
        numbers = (
            [item.get("number") for item in listed if isinstance(item, Mapping)] if isinstance(listed, list) else []
        )
        if numbers != [write.number]:
            raise WriteRefused("head_shared")
        return fork.lower(), pull

    def _changed_at(self, write: Write) -> list[datetime] | None:
        """When this pull request was reopened or its base changed (`_LIFECYCLE` events of its issue, pages of 100, at
        most `RUN_PAGES`); None when a page is no list, an event is out of form or the last page read is still full
        (the list may go on beyond the bound), so no run without a link is approved, as the guard's paginated read
        refuses."""
        found: list[datetime] = []
        for page in range(1, RUN_PAGES + 1):
            path = f"/repos/{write.repo}/issues/{write.number}/events?per_page={_PER_PAGE}&page={page}"
            listed = self._ok("GET", path)
            if not isinstance(listed, list):
                return None
            for event in listed:
                if not isinstance(event, Mapping):
                    return None
                if event.get("event") in _LIFECYCLE:
                    at = _time(event.get("created_at"))
                    if at is None:
                        return None
                    found.append(at)
            if len(listed) < _PER_PAGE:
                return found
        return None  # every page full: a reopen or base change may lie beyond the bound, so nothing counts

    def _of_this_pull(self, write: Write, pull: Mapping[str, Any], runs: list[Mapping[str, Any]]) -> list[Any]:
        """The runs that belong to this pull request, its base and its open cycle (the guard's
        `_foreign_or_ambiguous_pull_link` and `_belongs_to_pull`): created no earlier than the pull request, and either
        linked to exactly this number, head and base, or - GitHub's empty list for a private fork - not followed by a
        reopen or a change of the base (`_changed_at`); the fork branch's only open pull request is this one (`_fork`).
        A run with any other link, more than one, or a time out of form is left alone."""
        opened = _time(pull.get("created_at"))
        base = pull.get("base")
        base_sha = base.get("sha") if isinstance(base, Mapping) else None
        dated = [(run, _time(run.get("created_at"))) for run in runs]
        timely = [(run, at) for run, at in dated if opened is not None and at is not None and at >= opened]
        changes: list[datetime] | None = []
        if any(run.get("pull_requests") == [] for run, _ in timely):
            changes = self._changed_at(write)
        kept: list[Any] = []
        for run, at in timely:
            links = run.get("pull_requests")
            if links == []:
                if changes is not None and all(change <= at for change in changes):
                    kept.append(run)
                continue
            if not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], Mapping):
                continue
            link = links[0]
            linked_head, linked_base = link.get("head"), link.get("base")
            if (
                link.get("number") == write.number
                and isinstance(linked_head, Mapping)
                and linked_head.get("sha") == write.head_sha
                and isinstance(linked_base, Mapping)
                and isinstance(base_sha, str)
                and linked_base.get("sha") == base_sha
            ):
                kept.append(run)
        return kept

    def _released(self, write: Write, ident: object) -> bool:
        """A run GitHub refused to approve with `403` that no longer waits: another approver released it already."""
        status, run = self._call("GET", f"/repos/{write.repo}/actions/runs/{ident}", None)
        return status < 400 and isinstance(run, Mapping) and run.get("id") == ident and not _held(run)

    def _approve(self, write: Write) -> None:
        # the initial `pull_request` runs GitHub holds for exactly this pull request's fork, head and branch, as the
        # guard approves them; no workflow filter (the guard approves every held run of the head), never a later attempt
        fork, pull = self._fork(write)
        candidates = [
            run
            for run in self._runs(write)
            if run.get("head_sha") == write.head_sha
            and run.get("head_branch") == write.head_ref
            and run.get("event") == "pull_request"
            and isinstance(run.get("head_repository"), Mapping)
            and str(run["head_repository"].get("full_name")).lower() == fork
            and type(run.get("run_attempt")) is int
            and run.get("run_attempt") == 1
            and _held(run)
        ]
        held = self._of_this_pull(write, pull, candidates)
        refused: WriteRefused | None = None
        for run in held:
            status, _ = self._call("POST", f"/repos/{write.repo}/actions/runs/{run.get('id')}/approve", None)
            # GitHub answers `403` for a run that no longer waits (the approval gate released it first): done
            if status == _NOT_WAITING and self._released(write, run.get("id")):
                continue
            if status >= 400 and status != _ENDED and refused is None:
                refused = WriteRefused(f"github_{status}")
        if refused is not None:
            raise refused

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


def _revalidated(connection: Any, row: Sequence[Any], assessor: Assessor) -> Write | str:
    """The write of a pending row against the reader's newest row (module docstring, step 1); `stale` when it is
    stale, `DEFERRED` when the head has no assessment now, `FOREIGN` when the repository belongs to another
    organization than the intent."""
    org, repo_id, number, head_sha, kind, _, detail = row[:7]
    pull = store.read_pull(connection, cast(UUID, repo_id), int(number))
    if pull is None:
        return "stale"
    if pull.org_id != org:
        return FOREIGN
    view = pull.view
    at_head = view.state == "open" and view.head_sha == head_sha
    # a cancellation is for a head the pull request left or a closed one: stale once it is open at that head again
    if at_head == (kind == "ci_cancel"):
        return "stale"
    allowed = _allowed(connection, pull, str(kind), dict(detail), assessor)
    if allowed is None:
        return DEFERRED
    if not allowed:
        return "stale"
    return Write(
        pull.full_name,
        int(number),
        view.head_ref,
        str(head_sha),
        str(kind),
        dict(detail),
        org=pull.org_id,
        base=view.base,
    )


def _claim(connection: Any, row: Sequence[Any], now: datetime, assessor: Assessor) -> tuple[str | None, Write | None]:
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
    found = _revalidated(connection, row, assessor)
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


def _one(pool: Any, row: Sequence[Any], now: datetime, writer: Writer, assessor: Assessor) -> str:
    """Steps 1 to 3 of the module docstring for one pending intent; the name it is counted by."""
    try:
        with transaction(pool) as connection:
            outcome, write = _claim(connection, row, now, assessor)
        if write is not None:
            outcome = _carried_out(row, write, writer)
            with transaction(pool) as connection:
                connection.execute(_RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, now))
    except Exception:  # one intent's failure is logged and never stops the others; a claim is never run again
        LOG.exception("prflow.live key=%s failed", row[5])
        outcome = "error"
    return "locked" if outcome is None else outcome


def run_pass(pool: Any, now: datetime, writer: OrgWriters, assessor: Assessor | None = None) -> dict[str, int]:
    """One pass of the live job (module docstring); the count of each outcome (`locked` for an intent another process
    holds, `deferred` for one left for the next pass, `error` for one whose transaction failed). Only an `OrgWriters`
    carries writes out, so every write goes through its own organization's writer; any other writer passes nothing."""
    if not isinstance(writer, OrgWriters) or not writer.available():
        return {}
    deciding = FactsAssessor() if assessor is None else assessor
    counted: dict[str, int] = {}
    start = now - LIVE_WINDOW
    after: tuple[Any, Any] = (start, UUID(int=0))
    handled = 0
    for _ in range(PAGES):
        with transaction(pool) as connection:
            params = (start, after[0], after[1], sorted(WRITES), LIVE_LIMIT)
            rows = connection.execute(_PENDING, params).fetchall()
        for row in rows:
            name = _one(pool, row, now, writer, deciding)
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
    return run_pass(context.pool, context.clock(), WRITER[0], ASSESSOR[0])


JOBS = (Job("prflow.live", LIVE_INTERVAL_SECONDS, sweep),)
