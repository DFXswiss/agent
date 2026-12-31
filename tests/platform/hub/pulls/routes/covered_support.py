"""Rows of the repositories of a GitHub owner with an active webhook that are no core repositories
(`agent_hub.pulls.covered`), as its reader writes them, for the tests of the page "Pull Requests"."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from tests.platform.hub.pulls.routes.support import SHA_A, Seed

INTERVAL_SECONDS = 300


class CoveredSeed(Seed):
    """`Seed` with the rows of the covered repositories beside those of the core ones."""

    def covered(self, full_name: str, **values: Any) -> str:
        """A covered repository, read and reconciled now."""
        row = {
            "id": self.id(),
            "org_id": self.org,
            "full_name": full_name,
            "github_id": 1000 + self._made,
            "private": False,
            "archived": values.get("state") == "archived",
            "default_branch": "develop",
            "state": "covered",
            "read_at": self.now,
            "reconciled_at": self.now,
            "interval_seconds": INTERVAL_SECONDS,
            "due_at": self.now + timedelta(seconds=INTERVAL_SECONDS),
            "first_seen_at": self.now,
            **values,
        }
        self.insert("covered_repo", row)
        return str(row["id"])

    def covered_pull(self, repo: str, number: int, **values: Any) -> str:
        """An open pull request of a covered repository."""
        row: dict[str, Any] = {
            "id": self.id(),
            "org_id": self.org,
            "repo_id": repo,
            "number": number,
            "title": f"Pull {number}",
            "author": "someone",
            "draft": False,
            "state": "open",
            "base": "develop",
            "head": f"feature-{number}",
            "head_sha": SHA_A,
            "created_at": self.now - timedelta(days=1),
            "updated_at": self.now,
            "merge_ready": False,
            "release": False,
            "read_at": self.now,
            "changed_at": self.now,
            **values,
        }
        self.insert("covered_pull", row)
        return str(row["id"])
