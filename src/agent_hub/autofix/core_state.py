"""The adapter of auto-fix's port (`pulls.PullState`) to the hub's central pull request state of ADR-1137 (task
`01a273cf`, migration `20261214110324_core_pulls`): it reads `hub.core_repo`, `hub.core_branch`, `hub.core_pull`,
`hub.core_pull_change` and `hub.core_pull_task` and writes nothing. ADR-1137's read functions, `agent_hub.pulls.read`
(`summary`, `pulls`, `pull`, `changes`), answer its section-7 routes per organization and filter, formatted for
clients; this adapter has a different job: it maps rows by pull request ID to the port's `Pull` with consistency and
liveness, reads the change feed after auto-fix's last decision (`decided_at`), the conflicts in that order, the task
links with their roles, and `elsewhere` by operation. It reads the tables section 4 of ADR-1137 fixes; nothing is
added to that module.

The mapping of ADR-1088's interface (its section "Interface with the hub's central pull request state" records it):

- I-1 `Pull`: `core_pull` with its repository (`full_name`, GitHub's ID) and the listed branch of its base.
  `base_sha` is the base the merge state holds for: the listed base branch's head while the state is current, since
  every move of the base, delivered or found by the reader, ends that (`mergeable_current`, #4601); else the base
  GitHub recorded with its answer (`mergeable_base_sha`), which does not follow the branch and is no proof of its tip.
  `base_tip` is the listed branch's head, else - for a base the hub lists no branch of - that recorded base while the
  state is current: it names the order there, and only the currency of the state speaks for the tip.
  `live`: the repository is listed, coordinated (not one the hub reads only for the overview of ADR-1516), readable
  (`read_error` null) and its reader `ok`.
  `version`: the time the row was written (`read_at`, microseconds). `wg_id`: the workgroup of the task of the pull
  request's newest task link (ADR-1137 keeps no workgroup). Fork, head owner and maintainer edits are not kept: a head
  is no fork.
- I-2 `mergeable`: `clean` or `conflict` only while `mergeable_current` and for the current head; else `unknown`
  (ADR-1137 never stores GitHub's UNKNOWN, it keeps the last answer with `mergeable_current` false). Commits of 64
  characters (SHA-256 repositories) are `unknown` too: an order names commits of 40.
- I-3 `tasks_of`: the rows of `core_pull_task`. No link of a task (`hub.pr_link`, a sealed tag) is mapped to a pull
  request; clients name a pull request by repository and number (`find`), which they hold in the clear.
- I-4 `changed`: the change feed `core_pull_change` (kinds that can change the decision) after auto-fix's last
  decision, read by the sweep; `conflicting` and `changed` take the rows decided longest ago first (no starvation).
- I-6 `installed`: ADR-1137 keeps no App installations: not known for every owner (inert).
- I-8 `elsewhere`: the operations a `core_pull_task` row (`operation_id`) names for another pull request than the
  order's (another repository or number). Only an involvement the device registered carries its pull request, so a
  refused operation, whose parameters are sealed, is mostly named by none and counts for the order (section 8).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from . import pulls as port

SHA = 40
CHANGE_KINDS = ("opened", "merged", "closed", "reopened", "head", "mergeable", "task")
"""The kinds of `core_pull_change` after which auto-fix decides a pull request again."""
_PULL = (
    "SELECT p.id, p.org_id, (SELECT tk.wg_id FROM hub.core_pull_task ct JOIN hub.task tk ON tk.id = ct.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number ORDER BY ct.at DESC, ct.id DESC LIMIT 1),"
    " r.full_name, r.github_id, p.number, p.state, p.draft, p.head, p.head_sha, p.base, p.mergeable,"
    " p.mergeable_head_sha, p.mergeable_base_sha, p.mergeable_current, b.head_sha,"
    " r.reader = 'ok' AND r.read_error IS NULL AND r.unlisted_at IS NULL AND r.full_name IS NOT NULL"
    " AND r.coordinated,"
    " p.updated_at, p.read_at"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_branch b ON b.repo_id = p.repo_id AND b.name = p.base AND b.unlisted_at IS NULL"
)


def _mergeable(row: tuple[Any, ...]) -> str:
    answer, head, merge_head, merge_base, current = row[11], row[9], row[12], row[13], row[14]
    if answer is None or not current or merge_head != head or len(head) != SHA or len(merge_base or "") != SHA:
        return "unknown"
    if row[15] is not None and len(row[15]) != SHA:  # the listed tip an order would name
        return "unknown"
    return cast(str, answer)


def _pull(row: tuple[Any, ...]) -> port.Pull:
    recorded = cast(str | None, row[13]) or ""
    listed_tip = cast(str | None, row[15])
    current = bool(row[14])
    base_sha = listed_tip if current and listed_tip is not None else recorded
    tip = listed_tip if listed_tip is not None else (recorded if current else None)
    read_at = cast(datetime, row[18])
    return port.Pull(
        id=cast(UUID, row[0]),
        org_id=cast(UUID, row[1]),
        wg_id=cast(UUID | None, row[2]),
        repo=cast(str | None, row[3]) or "",
        repo_id=cast(int | None, row[4]) or 0,
        number=cast(int, row[5]),
        state=cast(str, row[6]),
        draft=cast(bool, row[7]),
        head_repo=None,
        head_owner_id=None,
        head_is_fork=False,
        maintainer_can_modify=True,
        head_ref=cast(str, row[8]),
        head_sha=cast(str, row[9]),
        base_ref=cast(str, row[10]),
        base_sha=base_sha,
        mergeable=_mergeable(row),
        mergeable_at=read_at,
        base_tip=tip,
        live=bool(row[16]),
        updated_at=cast(datetime, row[17]),
        synced_at=read_at,
        version=int(read_at.timestamp() * 1_000_000),
    )


class CoreState:
    """`pulls.PullState` over ADR-1137's tables (module docstring)."""

    def pulls(self, connection: port.Connection, ids: Iterable[UUID]) -> dict[UUID, port.Pull]:
        wanted = list(ids)
        if not wanted:
            return {}
        rows = connection.execute(f"{_PULL} WHERE p.id = ANY(%s)", (wanted,)).fetchall()
        return {cast(UUID, row[0]): _pull(row) for row in rows}

    def conflicting(self, connection: port.Connection, *, limit: int) -> list[port.Pull]:
        """The open, current conflicts, the one auto-fix decided longest ago (or never) first, so no row starves."""
        rows = connection.execute(
            f"{_PULL} LEFT JOIN hub.pr_fix_state s ON s.pull_id = p.id"
            " WHERE p.state = 'open' AND p.mergeable = 'conflict' AND p.mergeable_current"
            " ORDER BY s.decided_at NULLS FIRST, p.id LIMIT %s",
            (limit,),
        ).fetchall()
        return [_pull(row) for row in rows]

    def changed(self, connection: port.Connection, *, since: datetime, limit: int) -> dict[UUID, datetime]:
        """The pull requests with a change of `CHANGE_KINDS` since `since` after auto-fix's last decision of them (or
        never decided), the oldest change first; a decided one leaves the answer, so no row starves."""
        rows = connection.execute(
            "SELECT p.id, max(c.at) FROM hub.core_pull_change c"
            " JOIN hub.core_pull p ON p.repo_id = c.repo_id AND p.number = c.number"
            " LEFT JOIN hub.pr_fix_state s ON s.pull_id = p.id"
            " WHERE c.at >= %s AND c.kind = ANY(%s) GROUP BY p.id, s.decided_at"
            " HAVING s.decided_at IS NULL OR s.decided_at < max(c.at) ORDER BY max(c.at), p.id LIMIT %s",
            (since, list(CHANGE_KINDS), limit),
        ).fetchall()
        return {cast(UUID, row[0]): cast(datetime, row[1]) for row in rows}

    def find(
        self, connection: port.Connection, org_id: UUID, refs: Iterable[tuple[str, int]]
    ) -> dict[tuple[str, int], port.Pull]:
        """The pull requests of the organization by repository (`owner/name`, lower case) and number; of a repository
        listed twice (an unlisted row beside a new one) the listed one."""
        wanted = list(refs)
        if not wanted:
            return {}
        rows = connection.execute(
            f"{_PULL} WHERE p.org_id = %s AND (r.full_name, p.number) IN"
            " (SELECT * FROM unnest(%s::text[], %s::int[])) ORDER BY r.unlisted_at DESC NULLS LAST",
            (org_id, [repo for repo, _number in wanted], [number for _repo, number in wanted]),
        ).fetchall()
        return {(cast(str, row[3]), cast(int, row[5])): _pull(row) for row in rows}

    def tasks_of(self, connection: port.Connection, ids: Iterable[UUID]) -> dict[UUID, list[port.PullTask]]:
        found: dict[UUID, list[port.PullTask]] = {}
        rows = connection.execute(
            "SELECT p.id, ct.task_id, ct.role, ct.source, ct.at FROM hub.core_pull p"
            " JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id AND ct.number = p.number"
            " WHERE p.id = ANY(%s) ORDER BY ct.at DESC, ct.id DESC",
            (list(ids),),
        ).fetchall()
        for row in rows:
            found.setdefault(cast(UUID, row[0]), []).append(port.PullTask(row[1], row[2], row[3], row[4]))
        return found

    def elsewhere(self, connection: port.Connection, pull_id: UUID, operation_ids: Iterable[UUID]) -> set[UUID]:
        """The operations of `operation_ids` a row of `core_pull_task` names for another pull request than `pull_id`
        (module docstring, I-8)."""
        rows = connection.execute(
            "SELECT DISTINCT ct.operation_id FROM hub.core_pull_task ct JOIN hub.core_pull p ON p.id = %s"
            " WHERE ct.operation_id = ANY(%s) AND (ct.repo_id <> p.repo_id OR ct.number <> p.number)",
            (pull_id, list(operation_ids)),
        ).fetchall()
        return {cast(UUID, row[0]) for row in rows}

    def installed(self, connection: port.Connection, app_slug: str, owner_ids: Iterable[int]) -> dict[int, bool | None]:
        """Not known for any owner: ADR-1137 keeps no App installations (module docstring, I-6)."""
        del connection, app_slug
        return dict.fromkeys(owner_ids)
