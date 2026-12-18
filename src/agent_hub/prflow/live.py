"""Step 5 of ADR-1661: the hub carries out the GitHub writes its orchestration recorded (`prflow.live`).

Every `LIVE_INTERVAL_SECONDS` while the switches `hub_pr_orchestration` and `hub_pr_live` are on and the hub's writer
is available (`WRITER`), one pass takes at most `LIVE_LIMIT` recorded intents that are a GitHub write of the hub
(`plan.WRITES`: `status`, `ready`, `draft_hold`, `ci_dispatch`, `ci_recover`, `ci_rerun`, `ci_cancel`), recorded in
the mode `live` within `LIVE_WINDOW` and not yet run (`hub.core_pull_intent_run`), oldest first. An intent recorded in
the mode `shadow` is never carried out: the shadow job records `live` only while `hub_pr_live` is on and the writer is
available (`jobs.sweep`), so a head planned before keeps its shadow record and is written from its next change. Each
one, in a transaction of its own:

1. takes the hub's advisory lock of its key without waiting (another hub process that holds it carries it out) and,
   holding it, skips the intent when another process recorded its run since the pending read;
2. revalidates it against the reader's newest row of the pull request, in a repository still listed and coordinated:
   an intent of another head than the current one, or of a pull request that is no longer open, is `stale`; a
   `ci_cancel`, made for exactly a head the pull request left or a closed pull request, is `stale` the other way round,
   once the pull request is open at that head again;
3. hands it to the writer and records the outcome once: `done`, `refused:<code>` (`WriteRefused`) or `failed` (any
   other error, logged with the key). A recorded outcome is never run again; the next head is planned and recorded
   anew.

The writer is the hub's own GitHub write installation (ADR-1316 decision D-1, the owner's decision; ADR-1660 section 7
for the merge). Until the hub holds it the writer is `Unconfigured`: the job reads nothing and writes nothing, and
every recorded intent stays as it is. `GitHubWriter` is the writer over one authenticated call of that installation
(`Call`), which the hub's configuration hands it; it never holds a token itself, and no token reaches a device, a
session or a work VM. A merge is never written here: a `merge_request` goes to the single merge executor (`handoff`,
ADR-1660).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.features import HUB_PR_LIVE, HUB_PR_ORCHESTRATION
from agent_hub.jobs import Job

from . import store
from .plan import CONTEXT, WRITES

LOG = logging.getLogger("agent_hub.prflow")
LIVE_INTERVAL_SECONDS = 30.0
LIVE_LIMIT = 100
LIVE_WINDOW = store.LIVE_WINDOW
DESCRIPTION_MAX = 140
"""GitHub's limit of a commit status description, in characters."""
LOCK = 1661_0005
"""The advisory lock class of a key being carried out (`pg_try_advisory_xact_lock(LOCK, hashtext(key))`)."""
SUCCESS = frozenset({"merge_allowed", "ready_allowed", "release_needs_person"})
"""The explanations the status `CONTEXT` shows as `success`; a hold, a defect, a failure or an off-route pull request
shows `failure` (`FAILURE_MARKS`), everything else `pending`."""
FAILURE_MARKS = ("held:", "defects", "failed", "refused", "not_a_route", "back_merge", "conflict")

_PENDING = (
    "SELECT i.org_id, i.repo_id, i.number, i.head_sha, i.kind, i.key, i.detail FROM hub.core_pull_intent i"
    " WHERE i.recorded_at > %s AND i.kind = ANY(%s) AND i.mode = 'live'"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)"
    " ORDER BY i.recorded_at, i.id LIMIT %s"
)
_PULL = (
    "SELECT r.full_name, p.state, p.head_sha, p.head FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.repo_id = %s AND p.number = %s AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
)
_RAN = "SELECT 1 FROM hub.core_pull_intent_run WHERE org_id = %s AND key = %s"
_RUN = (
    "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (org_id, key) DO NOTHING"
)


class WriteRefused(Exception):
    """The writer or GitHub refused the write; `code` names why (lower case, at most 40 characters)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Write:
    """One recorded intent to carry out: the repository, the number, the head branch and the head it is for."""

    repo: str
    number: int
    head_ref: str
    head_sha: str
    kind: str
    detail: Mapping[str, Any]


class Writer(Protocol):
    def available(self) -> bool:
        """The writer holds the hub's write installation."""

    def write(self, write: Write) -> None:
        """Carry the write out; `WriteRefused` with a code when it cannot."""


class Unconfigured:
    """The writer until the hub holds its own GitHub write installation (module docstring): never available."""

    def available(self) -> bool:
        return False

    def write(self, write: Write) -> None:
        raise WriteRefused("unconfigured")


WRITER: list[Writer] = [Unconfigured()]
"""The writer of the passes, set by the hub's configuration once the owner provided the write installation."""

Call = Callable[[str, str, Mapping[str, Any] | None], tuple[int, Any]]
"""One authenticated call of the hub's write installation: method, path below `https://api.github.com`, JSON body;
the status and the parsed answer."""


def state_of(explanation: str) -> str:
    """The commit status of the hub's explanation (`SUCCESS`, `FAILURE_MARKS`)."""
    if explanation in SUCCESS:
        return "success"
    if any(mark in explanation for mark in FAILURE_MARKS):
        return "failure"
    return "pending"


_ACTIVE = frozenset({"queued", "in_progress", "waiting", "requested", "pending"})
_RERUN = frozenset({"failure", "cancelled", "timed_out", "startup_failure"})
_READY = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { clientMutationId } }"
_DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { clientMutationId } }"


class GitHubWriter:
    """The writer over the hub's write installation (module docstring). `light` names the light workflow files of each
    repository (`owner/name` in lower case) that a dispatch starts with the inputs `head` and `pr`, as the CI gate of
    ADR-902 dispatches them, and the only runs a re-run starts again; a repository it does not name refuses both
    (`no_light_workflows`)."""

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

    def _runs(self, write: Write) -> list[Mapping[str, Any]]:
        answer = self._ok("GET", f"/repos/{write.repo}/actions/runs?head_sha={write.head_sha}&per_page=100")
        runs = answer.get("workflow_runs") if isinstance(answer, Mapping) else None
        return [run for run in runs or () if isinstance(run, Mapping)]

    def _node(self, write: Write) -> str:
        answer = self._ok("GET", f"/repos/{write.repo}/pulls/{write.number}")
        node = answer.get("node_id") if isinstance(answer, Mapping) else None
        if not isinstance(node, str) or not node:
            raise WriteRefused("no_node_id")
        return node

    def write(self, write: Write) -> None:
        handlers: dict[str, Callable[[Write], None]] = {
            "status": self._status,
            "ready": self._lifecycle,
            "draft_hold": self._lifecycle,
            "ci_cancel": self._cancel,
            "ci_rerun": self._rerun,
            "ci_dispatch": self._dispatch,
            "ci_recover": self._dispatch,
        }
        handler = handlers.get(write.kind)
        if handler is None:
            raise WriteRefused("unknown_kind")
        handler(write)

    def _status(self, write: Write) -> None:
        explanation = str(write.detail.get("description", ""))
        body = {"state": state_of(explanation), "context": CONTEXT, "description": explanation[:DESCRIPTION_MAX]}
        self._ok("POST", f"/repos/{write.repo}/statuses/{write.head_sha}", body)

    def _lifecycle(self, write: Write) -> None:
        query = _READY if write.kind == "ready" else _DRAFT
        answer = self._ok("POST", "/graphql", {"query": query, "variables": {"id": self._node(write)}})
        if isinstance(answer, Mapping) and answer.get("errors"):
            raise WriteRefused("graphql_error")

    def _cancel(self, write: Write) -> None:
        for run in self._runs(write):
            if run.get("status") in _ACTIVE:
                self._ok("POST", f"/repos/{write.repo}/actions/runs/{run.get('id')}/cancel")

    def _files(self, write: Write) -> tuple[str, ...]:
        files = self._light.get(write.repo.lower())
        if not files:
            raise WriteRefused("no_light_workflows")
        return files

    def _rerun(self, write: Write) -> None:
        # only the light checks: a heavy suite, the guard or a release workflow starts only by hand (ADR-902)
        paths = {f".github/workflows/{name}" for name in self._files(write)}
        for run in self._runs(write):
            light = run.get("path") in paths
            if light and run.get("status") == "completed" and run.get("conclusion") in _RERUN:
                self._ok("POST", f"/repos/{write.repo}/actions/runs/{run.get('id')}/rerun-failed-jobs")

    def _dispatch(self, write: Write) -> None:
        files = self._files(write)
        body: dict[str, Any] = {"ref": write.head_ref, "inputs": {"head": write.head_sha, "pr": str(write.number)}}
        for name in files:
            self._ok("POST", f"/repos/{write.repo}/actions/workflows/{name}/dispatches", body)


def _revalidated(connection: Any, row: Sequence[Any]) -> Write | None:
    """The write of a pending row against the reader's newest row (module docstring, step 2); None when it is stale."""
    _, repo_id, number, head_sha, kind, _, detail = row
    pull = connection.execute(_PULL, (repo_id, number)).fetchone()
    if pull is None:
        return None
    full_name, state, current, head_ref = pull
    at_head = state == "open" and current == head_sha
    # a cancellation is for a head the pull request left or a closed one: stale once it is open at that head again
    if at_head == (kind == "ci_cancel"):
        return None
    return Write(str(full_name), int(number), str(head_ref), str(head_sha), str(kind), dict(detail))


def _outcome(connection: Any, row: Sequence[Any], writer: Writer) -> str | None:
    """Revalidate and carry out one recorded intent (module docstring, steps 1 to 3); None when another process holds
    its lock."""
    org, key = row[0], row[5]
    locked = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (LOCK, key)).fetchone()
    if not locked or not locked[0]:
        return None
    # another process may have carried it out and committed between the pending read and this lock
    if connection.execute(_RAN, (org, key)).fetchone() is not None:
        return None
    write = _revalidated(connection, row)
    if write is None:
        return "stale"
    try:
        writer.write(write)
    except WriteRefused as refused:
        return f"refused:{refused.code}"
    except Exception:  # an error the writer did not name is recorded as `failed` and never stops the pass
        LOG.exception("prflow.live key=%s org=%s failed", key, org)
        return "failed"
    return "done"


def run_pass(pool: Any, now: datetime, writer: Writer) -> dict[str, int]:
    """One pass of the live job (module docstring); the count of each outcome."""
    if not writer.available():
        return {}
    with transaction(pool) as connection:
        rows = connection.execute(_PENDING, (now - LIVE_WINDOW, sorted(WRITES), LIVE_LIMIT)).fetchall()
    counted: dict[str, int] = {}
    for row in rows:
        try:
            with transaction(pool) as connection:
                outcome = _outcome(connection, row, writer)
                if outcome is not None:
                    connection.execute(_RUN, (uuid7(), cast(UUID, row[0]), row[5], outcome, now))
        except Exception:  # one intent's failure is logged and never stops the others
            LOG.exception("prflow.live key=%s failed", row[5])
            outcome = "error"
        name = "locked" if outcome is None else outcome
        counted[name] = counted.get(name, 0) + 1
    if counted:
        LOG.info("prflow.live %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while both switches are on (module docstring)."""
    switches = context.config.features
    if not (switches.enabled(HUB_PR_ORCHESTRATION) and switches.enabled(HUB_PR_LIVE)):
        return {}
    return run_pass(context.pool, context.clock(), WRITER[0])


JOBS = (Job("prflow.live", LIVE_INTERVAL_SECONDS, sweep),)
