"""The results of the reviews of a release on GitHub (docs/platform/pull-request-records.md, "How a release gate learns
the result"): the hub's job `release.records`.

A release gate on GitHub cannot read the hub. The job writes the result of each finished review a person started
(`agent_hub.release.review_runs`) as one commit status on exactly the head it is of, where the gate of the repository
reads it:

- **What** (`CONTEXTS`): `release record / release review` or `release record / Cloudflare security review`, `success`
  for a passed review and `failure` for a failed one, with the address of the page of the pull request it was started
  from. The status says only passed or failed: neither the count of the findings nor a word of the review reaches
  GitHub.
- **Which** (`_DUE`): of every open release pull request `staging` -> `main` of a listed, coordinated repository the
  newest finished review of each type at exactly its present head, unless its status is written already
  (`posted_at`). A review of an older head is written when the pull request returns to that head. A failed review
  followed by a passed one at the same head is two statuses of one name, and the newest counts. GitHub keeps a status
  per commit, not per pull request, so the reviews of every release pull request with the same head count together.
  They can overlap, so a pass counts only when no review of the commit failed after the pass was started: only a
  review a person started after the failure takes it away.
- **Who writes**: the coordination executor's writer (`agent_hub.coordinator.writes.Coordination`), DFX Agent's App
  with the operation `status.release`, which writes these two statuses and nothing else (`dfx_app.provider`). While it
  is not ready, or outside production, where no provider exists, nothing is written and every result stays due.
- **Until it is written**: GitHub takes a status any number of times and the newest decides, so a write that was
  refused, held or got no answer is sent again, after `RETRY_SECONDS`, then after twice as long each time up to
  `RETRY_MAX_SECONDS`, while it is still due. The waits live in memory (`_WAITING`): a restart of the hub sends at once.

GitHub is asked outside every transaction (ADR-1191 section 3), and no request of the Agent API waits for it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.coordinator import machine, writes
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.operations.pullpage import prefix
from agent_hub.release.review_runs import PASSED

LOG = logging.getLogger("agent_hub.release")
OPERATION = "status.release"
INTERVAL_SECONDS = 10.0
RETRY_SECONDS = 30.0
RETRY_MAX_SECONDS = 900.0
LIMIT = 100
"""The most results one pass reads: two per open release pull request."""
CONTEXTS = {
    "release_review": "release record / release review",
    "security_review": "release record / Cloudflare security review",
}
"""The name of the status of each type of review (`dfx_app.provider.RELEASE_CONTEXTS`); the release gates read these."""
TEXTS = {True: ("success", "Passed, recorded by DFX Agent."), False: ("failure", "Failed, recorded by DFX Agent.")}

_DUE = (
    "SELECT v.task_id, r.org_id::text, r.full_name, v.number, k.type, p.head_sha, v.state"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.release AND p.state = 'open'"
    " AND p.head = 'staging' AND p.base = 'main' CROSS JOIN unnest(%(types)s::text[]) AS k(type)"
    " CROSS JOIN LATERAL (SELECT f.task_id, f.number, f.state, f.posted_at FROM hub.release_review_run f"
    " WHERE f.repo_id = p.repo_id AND f.head_sha = p.head_sha AND f.type = k.type"
    " AND f.state IN ('passed', 'failed')"
    " ORDER BY (CASE WHEN f.state = 'failed' THEN f.updated_at ELSE f.created_at END) DESC, f.state, f.task_id DESC"
    " LIMIT 1) v"
    " WHERE r.org_id = ANY(%(orgs)s::uuid[]) AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND v.posted_at IS NULL AND (%(task)s::uuid IS NULL OR v.task_id = %(task)s)"
    " ORDER BY r.full_name, p.number, k.type LIMIT %(limit)s"
)
"""The results to write (module docstring), all or the one of `task`: the few open release pull requests
(`core_pull_open_release`), and of the head of each the finished review of a type that decides
(`release_review_run_head`), whichever pull request it was started from: a status belongs to the commit. A failed review
counts from its result (`updated_at`, which nothing changes after `review_runs.finish`), a passed one from its start, and
of two at one time the failed one. So a pass decides only when no review of the commit failed after it was started. The
number is that of the review's own pull request."""
SUPERSEDED = "superseded"
"""The outcome of a result that was due when the pass began and is not when its turn comes: nothing is sent."""
_POSTED = "UPDATE hub.release_review_run SET posted_at = %s WHERE task_id = %s AND posted_at IS NULL"

_WAITING: dict[UUID, tuple[int, datetime]] = {}
"""Per review whose status GitHub did not take: how often it was sent, and when it is sent again (module docstring)."""


@dataclass(frozen=True)
class Result:
    """A finished review whose status is due (`_DUE`)."""

    task: UUID
    org: str
    repo: str
    number: int
    type: str
    head: str
    state: str

    def body(self, origin: str) -> dict[str, str]:
        state, text = TEXTS[self.state == PASSED]
        address = prefix(origin, self.repo) + str(self.number)
        return {"context": CONTEXTS[self.type], "state": state, "description": text, "target_url": address}


class StatusWriter(writes.Coordination):
    """The coordination executor's writer with the one write of this job (module docstring)."""

    def status(self, result: Result, body: dict[str, str]) -> str:
        """`POST /repos/{repo}/statuses/{head}`: `machine.DONE_WRITE` for GitHub's `201`; else why there is none
        (`refused:<code>`, `unclear:<code>`)."""
        provider = self._source()
        if provider is None:
            return writes._code("refused", "no_provider")
        try:
            client = provider.role(writes.ROLE).client(OPERATION, result.repo, tenant=result.org)
            answer = client.request("POST", f"/repos/{result.repo}/statuses/{result.head}", json=body)
        except DfxAppError as error:
            return writes._code("unclear" if error.code in writes.SENT else "refused", error.code)
        if answer.status == 201:
            return machine.DONE_WRITE
        return writes._code("unclear" if answer.status >= 500 else "refused", f"http_{answer.status}")


WRITER: list[Any] = [StatusWriter()]
"""The job's writer (tests set a double)."""


def _due(pool: Any, writer: Any, task: UUID | None = None) -> list[Result]:
    """The results to write now (`_DUE`), or the one of `task` while it still is one."""
    params = {"types": list(CONTEXTS), "orgs": sorted(writer.organizations()), "limit": LIMIT, "task": task}
    with transaction(pool) as connection:
        return [Result(*row) for row in connection.execute(_DUE, params).fetchall()]


def _sent(pool: Any, result: Result, writer: Any, origin: str, now: datetime) -> str:
    """Write one status and keep that it is written; the outcome. The calls before it in the pass took their time, so
    it is read again whether the result is still the newest of the present head."""
    if not writer.permits(result.org, result.repo):
        return writes.OUT_OF_SCOPE
    if result not in _due(pool, writer, result.task):
        return SUPERSEDED
    outcome = str(writer.status(result, result.body(origin)))
    if outcome == machine.DONE_WRITE:
        with transaction(pool) as connection:
            connection.execute(_POSTED, (now, result.task))
    return outcome


def run_pass(pool: Any, now: datetime, writer: Any, origin: str) -> dict[str, int]:
    """One pass (module docstring); the count of each outcome."""
    if not (writer.available() and writer.known()):
        return {}
    due = _due(pool, writer)
    for gone in _WAITING.keys() - {result.task for result in due}:
        del _WAITING[gone]
    counted: dict[str, int] = {}
    for result in due:
        tries, after = _WAITING.get(result.task, (0, now))
        if after > now:
            continue
        try:
            outcome = _sent(pool, result, writer, origin, now)
        except Exception:  # one result's failure is logged and never stops the others
            LOG.exception("release.records task=%s failed", result.task)
            outcome = "failed"
        if outcome in (machine.DONE_WRITE, SUPERSEDED):
            _WAITING.pop(result.task, None)
        else:
            wait = min(RETRY_SECONDS * 2 ** min(tries, 10), RETRY_MAX_SECONDS)
            _WAITING[result.task] = (tries + 1, now + timedelta(seconds=wait))
        LOG.info(
            "release.records repo=%s pr=%d type=%s head=%s outcome=%s",
            *(result.repo, result.number, result.type, result.head[:12], outcome),
        )
        counted[outcome] = counted.get(outcome, 0) + 1
    return counted


def collect(context: Any) -> dict[str, int]:
    """The job: one pass with the job's writer and the hub's public address."""
    return run_pass(context.pool, context.clock(), WRITER[0], context.config.public.origin)
