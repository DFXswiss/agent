"""E-93: Agent-DB read for auto-merge rule modules (KONZEPT E-93 point 2).

Under E-93, rule modules read from the Agent DB instead of GitHub REST.
This module provides `DBRead`, the replacement for `GitHubRead` in `agent_hub.automerge.rules.read`.

`DBRead` queries `hub.core_check`, `hub.core_review`, `hub.core_repo`, `hub.core_pull`
and related tables — all populated by the central synchronizer. No GitHub access.
Every query is a point read or small indexed scan fitting within the 100 ms bound (ADR-1191).

Usage in hubfacts.py:
    from agent_hub.e93_db_read import DBRead
    read = DBRead(connection, repo_id, head_sha)
    # then pass `read` to rule modules instead of a GitHubRead
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from psycopg import AsyncCursor

Params = Mapping[str, str | int]


class DBRead:
    """Agent-DB read for auto-merge rule modules.

    Replaces `agent_hub.automerge.rules.read.GitHubRead`.
    Every method reads only the Agent DB; no GitHub access.
    """

    def __init__(self, cur: AsyncCursor[Any], repo_id: UUID, head_sha: str) -> None:
        self._cur = cur
        self._repo_id = repo_id
        self._head_sha = head_sha

    # -- replacements for GitHubRead.get ----------------------------------

    async def get(self, path: str, params: Params | None = None) -> Any:
        """Read a single object from the Agent DB equivalent of GET {path}.

        Supported paths:
        - /repos/{owner}/{name}/contents/.github/pr-guard.json  →  cached in hub.core_repo
        - /repos/{owner}/{name}/branches/{branch}/protection   →  from hub.merge_constraints
        - /repos/{owner}/{name}                                 →  hub.core_repo row
        """
        if "/contents/" in path and "pr-guard.json" in path:
            return await self._read_guard_file()
        if "/branches/" in path and "/protection" in path:
            return await self._read_branch_protection(path, params)
        # Generic fallback: return None for paths not yet migrated to DB.
        # E-93 point 4: missing data blocks, does not trigger a read.
        return None

    async def _read_guard_file(self) -> dict[str, Any] | None:
        """Read .github/pr-guard.json from the cached data in hub.core_repo."""
        await self._cur.execute(
            "SELECT one_review_authors FROM hub.core_repo WHERE id = %s",
            (self._repo_id,),
        )
        row = await self._cur.fetchone()
        if row is None:
            return None
        one_review = row["one_review_authors"] or []
        return {"one_review_authors": one_review}

    async def _read_branch_protection(self, path: str, params: Params | None) -> dict[str, Any] | None:
        """Read branch protection from hub.merge_constraints."""
        # Extract branch name from path
        parts = path.rstrip("/").split("/")
        branch = parts[-2] if len(parts) >= 2 and parts[-1] == "protection" else None
        if branch is None:
            return None
        await self._cur.execute(
            """SELECT required_checks, required_approvals
               FROM hub.merge_constraints
               WHERE repo_id = %s AND branch = %s""",
            (self._repo_id, branch),
        )
        row = await self._cur.fetchone()
        if row is None:
            return None
        return {
            "required_status_checks": row.get("required_checks"),
            "required_pull_request_reviews": row.get("required_approvals"),
        }

    # -- replacements for GitHubRead.items ----------------------------------

    async def items(
        self, path: str, *, key: str | None = None, params: Params | None = None, max_pages: int = 10
    ) -> list[Any]:
        """Read a list from the Agent DB equivalent of a paged REST list.

        Supported paths:
        - /repos/{owner}/{name}/commits/{sha}/check-runs  →  hub.core_check
        - /repos/{owner}/{name}/commits/{sha}/status       →  hub.core_check (kind='status')
        - /repos/{owner}/{name}/pulls/{n}/reviews          →  hub.core_review
        - /repos/{owner}/{name}/pulls/{n}/comments         →  hub.core_review + hub.core_pull.comment_*
        """
        if "/check-runs" in path or "/check-suites" in path:
            kind = "check_suite" if "/check-suites" in path else "check_run"
            return await self._read_checks(kind)
        if "/status" in path.rstrip("/").split("/")[-1] or path.endswith("/statuses"):
            return await self._read_checks("status")
        if "/reviews" in path:
            number = self._extract_number(path)
            return await self._read_reviews(number)
        if "/comments" in path:
            number = self._extract_number(path)
            return await self._read_comments(number)
        # E-93 point 4: missing facts block, don't trigger read
        return []

    async def _read_checks(self, kind: str) -> list[dict[str, Any]]:
        """Read check runs or statuses from hub.core_check."""
        await self._cur.execute(
            """SELECT kind, workflow, name, status, conclusion, github_id,
                      started_at, completed_at, heavy
               FROM hub.core_check
               WHERE repo_id = %s AND head_sha = %s AND kind = %s
               ORDER BY name""",
            (self._repo_id, self._head_sha, kind),
        )
        rows = await self._cur.fetchall()
        return [
            {
                "name": r["name"],
                "status": r["status"],
                "conclusion": r["conclusion"],
                "id": r["github_id"],
                "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
            }
            for r in rows
        ]

    async def _read_reviews(self, number: int) -> list[dict[str, Any]]:
        """Read review records from hub.core_review."""
        await self._cur.execute(
            """SELECT run, head_sha, result, defects, author, at
               FROM hub.core_review
               WHERE repo_id = %s AND number = %s
               ORDER BY at""",
            (self._repo_id, number),
        )
        rows = await self._cur.fetchall()
        return [
            {
                "run": r["run"],
                "head_sha": r["head_sha"],
                "result": r["result"],
                "defects": r["defects"],
                "author": r["author"],
                "at": r["at"].isoformat() if r["at"] else None,
            }
            for r in rows
        ]

    async def _read_comments(self, number: int) -> list[dict[str, Any]]:
        """Read comment metadata from hub.core_pull (the reader stores the newest comment)."""
        await self._cur.execute(
            """SELECT comment_id, comment_author, comment_at, comments
               FROM hub.core_pull
               WHERE repo_id = %s AND number = %s""",
            (self._repo_id, number),
        )
        row = await self._cur.fetchone()
        if row is None or row["comment_id"] is None:
            return []
        return [
            {
                "id": row["comment_id"],
                "author": row["comment_author"],
                "at": row["comment_at"].isoformat() if row["comment_at"] else None,
                "count": row["comments"],
            }
        ]

    # -- replacements for GitHubRead.file ----------------------------------

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        """Read a file from the Agent DB.

        The central sync stores file contents in hub.core_repo_file_cache (for files
        the platform needs, like .github/pr-guard.json). Not all files are cached;
        missing files return None (E-93 point 4: blocks, does not trigger read).
        """
        await self._cur.execute(
            """SELECT content FROM hub.core_repo_file_cache
               WHERE repo_id = %s AND path = %s AND ref = %s""",
            (self._repo_id, path, ref),
        )
        row = await self._cur.fetchone()
        if row is None:
            return None
        content = row["content"]
        return str(content) if content is not None else None

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _extract_number(path: str) -> int:
        """Extract the pull request number from a path like /repos/o/n/pulls/42/..."""
        for segment in path.split("/"):
            if segment.isdigit():
                return int(segment)
        return 0
