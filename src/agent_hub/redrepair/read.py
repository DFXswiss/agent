"""What a page shows of the repairs (ADR-4983): `repair` of each open cause in `GET /v1/orgs/{org}/pulls/summary`, and
the owner an admin set for the tasks of a repository. One statement each; a request decides nothing."""

from __future__ import annotations

from typing import Any, LiteralString
from uuid import UUID

from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.crypto.encoding import format_time
from agent_hub.redrepair.case import ATTEMPTS, Connection

SHOWN: LiteralString = (
    "SELECT p.cause_id, p.state, p.reason, p.since, p.attempt, COALESCE(p.run_id, s.run_id), sb.name, o.task_id,"
    " t.number, COALESCE(m.number, (SELECT ct.number FROM hub.core_pull_task ct WHERE ct.task_id = o.task_id"
    " AND ct.repo_id = p.repo_id AND ct.role = ANY(%(roles)s) AND ct.at >= o.ordered_at"
    " ORDER BY ct.at DESC, ct.id DESC LIMIT 1)) FROM hub.core_branch_repair p"
    " LEFT JOIN hub.core_branch_repair s ON s.id = p.shares_id"
    " LEFT JOIN hub.core_branch_red_cause sc ON sc.id = s.cause_id"
    " LEFT JOIN hub.core_branch_red se ON se.id = sc.red_id"
    " LEFT JOIN hub.core_branch sb ON sb.id = se.branch_id"
    " LEFT JOIN hub.measuring_run m ON m.id = COALESCE(p.run_id, s.run_id)"
    " LEFT JOIN LATERAL (SELECT x.task_id, x.ordered_at FROM hub.core_branch_repair_order x"
    " WHERE x.repair_id = COALESCE(p.shares_id, p.id) AND x.kind = 'order' ORDER BY x.attempt DESC LIMIT 1) o ON true"
    " LEFT JOIN hub.task t ON t.id = o.task_id WHERE p.org_id = %(org)s AND p.ended_at IS NULL"
)
"""The open repairs of an organization with the task, the pull request and the measuring run of the newest attempt; one
that shares a repair shows those of the shared one."""
OWNERS: LiteralString = (
    "SELECT repo_id, owner_id, wg_id, set_at FROM hub.core_branch_repair_owner"
    " WHERE org_id = %s AND owner_id IS NOT NULL"
)


def repairs(connection: Connection, org: UUID) -> dict[UUID, dict[str, Any]]:
    """The open repairs of the organization by their cause."""
    found = {}
    for row in connection.execute(SHOWN, {"org": org, "roles": list(WORKING_ROLES)}).fetchall():
        cause, state, reason, since, attempt, run, branch, task, number, pull = row
        found[cause] = {
            "state": state,
            "reason": reason,
            "since": format_time(since),
            "attempt": attempt,
            "attempts": ATTEMPTS,
            "task": None if task is None else {"id": str(task), "number": None if number is None else int(number)},
            "run_id": None if run is None else str(run),
            "pull": None if pull is None else int(pull),
            "shares": branch,
        }
    return found


def owners(connection: Connection, org: UUID) -> dict[UUID, dict[str, Any]]:
    """Who owns the tasks the hub creates for each repository of the organization that has the setting."""
    return {
        repo: {"owner_id": str(owner), "wg_id": str(wg), "set_at": format_time(at)}
        for repo, owner, wg, at in connection.execute(OWNERS, (org,)).fetchall()
    }
