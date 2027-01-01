"""The one re-run before a cause `infrastructure` gets a repair (ADR-4983, point 7; ADR-1467, section 2).

`begin` stores the hub's requests for the failed light runs of the head that named the cause
(`agent_hub.workflowruns.store.request_red`); the job `workflowruns.send` sends them. `going` says whether one of them
still goes on. The check of a run is found by its check suite in the mirror of GitHub's deliveries.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import LiteralString
from uuid import UUID

from agent_hub.redrepair.case import Case, Connection
from agent_hub.workflowruns import store as runs

HELD = frozenset({"run_active", "runs_unknown"})
"""The refusals that may pass by themselves: the run has not ended, or the mirror of the runs is behind."""
HELD_FOR = timedelta(minutes=10)
"""How long such a refusal holds the order of a repair back."""
SETTLE = timedelta(minutes=2)
"""How long after the end of a re-run the judge may take to close the cause."""
LOST = timedelta(hours=2)
"""How long after it was sent a re-run without an end counts as lost, as a run without a result does by default
(`hub.core_branch_rule.stuck_minutes`)."""
_FAILED: LiteralString = (
    "SELECT DISTINCT w.id FROM hub.core_repo r JOIN hub.core_check c ON c.repo_id = r.id"
    " JOIN hub.gh_check_run g ON g.repository_id = r.github_id AND g.head_sha = c.head_sha AND g.id = c.github_id"
    " AND g.owner = lower(split_part(r.full_name, '/', 1))"
    " JOIN hub.gh_workflow_run w ON w.repository_id = g.repository_id AND w.check_suite_id = g.suite_id"
    " AND w.owner = g.owner AND w.head_sha = g.head_sha"
    " WHERE r.id = %s AND c.head_sha = %s AND c.kind = 'check_run' AND c.name = ANY(%s) ORDER BY w.id LIMIT 10"
)
"""The workflow runs of the head whose checks named the cause."""
_ASKED: LiteralString = (
    "SELECT q.head_sha, q.state, q.claimed_at, n.status, n.as_of FROM hub.workflow_run_request q"
    " LEFT JOIN LATERAL (SELECT w.status, w.as_of FROM hub.gh_workflow_run w WHERE w.id = q.run_id"
    " AND w.owner = split_part(q.repo, '/', 1) AND w.attempt > q.run_attempt ORDER BY w.attempt LIMIT 1) n ON true"
    " WHERE q.red_cause_id = %s"
)
"""The requests for the cause, each with the attempt it made."""


def begin(connection: Connection, case: Case, *, switches: runs.Switches, now: datetime) -> bool | None:
    """Ask once for the failed light runs of the head; whether one was asked for, None while it may still be."""
    found = connection.execute(_FAILED, (case.repo_id, case.head_sha, list(case.checks))).fetchall()
    answers = [
        runs.request_red(connection, case.org_id, case.repo.lower(), int(row[0]), case.id, switches=switches, now=now)
        for row in found
    ]
    if any(isinstance(answer, UUID) for answer in answers):
        return True
    return None if HELD.intersection(str(answer) for answer in answers) else False


def asked(connection: Connection, case: Case) -> bool:
    """Whether the hub asked for a re-run for this cause already."""
    return connection.execute(_ASKED, (case.id,)).fetchone() is not None


def going(connection: Connection, case: Case, now: datetime) -> bool:
    """Whether a re-run of the cause still goes on, so that no repair is due. A newer head that is red by the same
    cause has its own answer, so the re-run of the old one is not waited for."""
    for head, state, claimed, status, at in connection.execute(_ASKED, (case.id,)).fetchall():
        if head != case.head_sha or state in ("refused", "unsettled"):
            continue
        if state in ("queued", "claimed"):
            return True
        if status == "completed":
            if at > now - SETTLE:
                return True
        elif claimed > now - LOST:
            return True
    return False
