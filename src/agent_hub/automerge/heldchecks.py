"""The checks of a draft's head from the hub's own database, in place of GitHub's lists (ADR-2032; hub.md H-20 to H-24,
H-26, H-29, H-30).

A build of the facts (`agent_hub.automerge.hubfacts`) reads the check runs, commit statuses and workflow runs of the
head in up to six REST lists. While the checks of a head run, each of these answers differs from the one before, so
every rebuild pays for them. The webhook mirror holds the same rows (`agent_hub.ghmirror.ci.head_checks`), so the build
of a pull request that cannot be merged as it is takes them from there.

**Only for a draft** (`head_of`, `Head.answer`, `hubfacts.AppRead`): the stored row and GitHub's own answer of the pull
request, read by the same build, both say draft and name the same head. A merge never follows from such facts: the fact
`draft` refuses it, and the end of the draft changes the row, so the facts are built again from GitHub's lists. A draft
whose Review 1 is clean, also by the visual carry of `review_columns`, which the hub may take out of draft next, and
one a live merge request names are read from GitHub as before.

**Only while current** (`head_of`): all of these hold, else every list is read from GitHub as before:

- the mirror's own rules (`ci.head_checks`: both switches on, projected without a gap, no waiting delivery, no open
  reason, every run's workflow known);
- the pull reader reads the repository without an error, and its last completed reconciliation began at most
  `RECONCILED_S` ago: there GitHub's own rolled-up state of the head was compared with the stored one;
- the state and the counts per result of the mirror are those the reader stored for the same head (`hub.core_pull.ci`,
  `ci_counts`), so a delivery one of the two missed shows as a difference;
- no workflow run of the head is under way whose check runs the mirror may not hold yet (`ci.rerunning`), and GitHub
  lists no delivery of checks since the head's first one that the hub never stored (`agent_hub.ghmirror.losses`): an old
  green result never stands for a check that runs again.

**Only what the rows answer exactly** (`Head.answer`): GitHub's list of the latest runs is not answered while two runs
of one App share a name (`filter=latest` drops some of them), a combined status not beyond its first page, a status
list not while a creator is unknown, and the workflow runs not while the mirror lacks a time or file of one. The counts
the reader stored leave the workflow runs out, so for the drafts of `head_of`, where no delivery ledger proves that none
was lost, GitHub is asked for them (`Head.flows`). The checks of GitHub's merge commit are never taken from here:
nothing in the hub confirms that they are whole. Both limits - only a draft, never the merge commit - fall where the
mirror proves the whole pull request (`agent_hub.automerge.mirrored`), which answers first; this module then answers the
drafts it cannot prove.

The answers have GitHub's form with the fields the rules read, and nothing of them is kept: each is made for its caller
(`hubfacts.AppRead` asks here before its memo, so no answer of the mirror reaches another pull request of the same
head). The statements run in the reader's job, in the transaction that takes the build, never in a request of the Agent
API (ADR-1191).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge.review_columns import CARRIED
from agent_hub.ghmirror import ci, losses

RECONCILED_S = 120
"""The most seconds since the start of the reader's last completed reconciliation of the repository."""
STATUS_PAGE = 100
"""The statuses of the one page the builds read of a combined status."""
Query = tuple[tuple[str, str], ...]
ROW = (
    "SELECT r.github_id, r.full_name, p.head_sha, p.ci, p.ci_counts FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
    " AND p.state = 'open' AND p.draft AND r.github_id IS NOT NULL AND r.full_name IS NOT NULL"
    " AND r.reader = 'ok' AND r.read_error IS NULL AND r.reconciled_at >= %(since)s"
    " AND NOT coalesce(p.review1_on_head AND p.review1_result = 'no_defect' OR " + CARRIED + ", false)"
    " AND NOT EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = r.org_id AND m.repo = r.full_name"
    " AND m.number = p.number AND m.state IN ('queued', 'running'))"
)
"""The draft with what the reader stored of its head's checks, by primary keys (module docstring); no row for every
other pull request."""
_COMMIT_RE = re.compile(r"/commits/([0-9a-f]{40})/(check-runs|status|statuses)")


@dataclass(frozen=True)
class Head:
    """The checks of the head of one draft, as current rows of the mirror hold them."""

    repo: str
    number: int
    sha: str
    checks: ci.HeadChecks
    whole: bool = False
    """The rows are proven to be all of the commit's (`agent_hub.automerge.mirrored`): then no row is an answer too, and
    two runs of one name are both listed where their check suites differ, since GitHub's latest runs are the latest of
    each suite; two of one suite stay GitHub's to tell apart."""
    flows: bool = False
    """The delivery ledger proves what the reader's counts do not show (`agent_hub.automerge.mirrored`), so the workflow
    runs are answered too. Nothing proves them for the drafts of `head_of`: GitHub is asked for their workflow runs.
    True does not say that these rows answered: GitHub is asked as well where they lack the time or the file of a run
    (`_workflow_runs`), so a build notes itself who did (`hubfacts.Used.runs_mirrored`)."""

    def answer(self, path: str, query: Query) -> Any:
        """GitHub's answer of `path` and `query` (an item list for a paged one), None for one the rows do not answer
        (module docstring)."""
        base = f"/repos/{self.repo}"
        if not path.startswith(base):
            return None
        rest = path[len(base) :]
        if rest == "/actions/runs":
            return self._workflow_runs() if query == (("head_sha", self.sha),) else None
        match = _COMMIT_RE.fullmatch(rest)
        if match is None or match.group(1) != self.sha:
            return None
        if match.group(2) == "check-runs":
            return self._runs(dict(query))
        if match.group(2) == "status":
            return self._status() if query == (("per_page", str(STATUS_PAGE)),) else None
        return None if query else self._statuses()

    def _runs(self, query: Mapping[str, str]) -> list[dict[str, Any]] | None:
        found = self.checks.runs
        if query.get("filter") != "all":
            if query or not self._apart():
                return None
        elif query.keys() - {"filter", "check_name"}:
            return None
        name = query.get("check_name")
        return [
            {
                "id": run.id,
                "name": run.name,
                "head_sha": self.sha,
                "status": run.status,
                "conclusion": run.conclusion,
                "app": {"id": run.app_id, "slug": run.app_slug},
                "check_suite": {"id": run.suite_id},
            }
            for run in found
            if name is None or run.name == name
        ]

    def _apart(self) -> bool:
        """Whether every run is a latest one, so GitHub's list of the latest runs is the list of all."""
        found = self.checks.runs
        if len({(run.app_id, run.name) for run in found}) == len(found):
            return True
        suites = {(run.suite_id, run.name) for run in found if run.suite_id is not None}
        return self.whole and len(suites) == len(found)

    def _status(self) -> dict[str, Any] | None:
        newest: dict[str, ci.Status] = {}
        for status in self.checks.statuses:  # newest first
            newest.setdefault(status.context, status)
        if len(newest) > STATUS_PAGE:
            return None
        statuses = [{"id": item.id, "context": item.context, "state": item.state} for item in newest.values()]
        return {"sha": self.sha, "statuses": statuses, "total_count": len(statuses)}

    def _statuses(self) -> list[dict[str, Any]] | None:
        if any(item.creator_login is None for item in self.checks.statuses):
            return None
        return [
            {"id": item.id, "context": item.context, "state": item.state, "creator": {"login": item.creator_login}}
            for item in self.checks.statuses
        ]

    def _workflow_runs(self) -> list[dict[str, Any]] | None:
        """The workflow runs of the head; None without a proof of them (`flows`) and while one lacks its time or file,
        and then GitHub is asked."""
        if not self.flows:
            return None
        found: list[dict[str, Any]] = []
        for run in self.checks.workflow_runs:
            if run.created_at is None or not run.workflow_file:
                return None
            found.append(
                {
                    "id": run.id,
                    "run_attempt": run.attempt,
                    "path": run.workflow_file,
                    "head_sha": self.sha,
                    "check_suite_id": run.check_suite_id,
                    "status": run.status,
                    "conclusion": run.conclusion,
                    "created_at": run.created_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "pull_requests": [{"number": number} for number in run.linked_numbers],
                }
            )
        return found


def head_of(connection: Any, repo_id: UUID, number: int, now: datetime, *, enabled: bool) -> Head | None:
    """The checks of the pull request's head where the module docstring's rules let a build take them from the mirror,
    else None; without the mirror's switches (`enabled`, `ci.enabled_in`) no statement runs."""
    if not enabled:
        return None
    since = now - timedelta(seconds=RECONCILED_S)
    row = connection.execute(ROW, {"repo": repo_id, "number": number, "since": since}).fetchone()
    if row is None:
        return None
    github_id, repo, sha, state, counts = row
    found = ci.head_checks(connection, github_id, repo.partition("/")[0], sha, now, enabled=True)
    if found.state == ci.UNKNOWN or (found.state, found.counts) != (state, counts):
        return None
    assert found.since is not None  # a state other than `unknown` has a run or a status
    if ci.rerunning(found) or losses.lost(connection, github_id, losses.CHECK_EVENTS, found.since):
        return None
    return Head(repo, number, sha, found)
