"""The read the rule modules of auto-merge get from the hub's backbone (ADR-1316 P5; `agent_hub.automerge.rules`).

The backbone (`agent_hub.automerge.hubfacts`) reads GitHub with the hub's own read-only App (`agent_hub.pulls.
github_app.GitHubApp`, its rate guard and an ETag cache per address) and hands each rule module a `GitHubRead`. A rule
module never opens a client of its own and never reads anything but through it.

Failures: every call raises `agent_hub.pulls.github_app.GitHubAppError` with the App client's `code` (`not_found`,
`forbidden`, `rate_limited`, `throttled`, `unavailable`, `timeout`, `unreachable`, `invalid_answer`, `refused`, ...).
A rule module turns a failure into the failing value of its fact exactly where the device's original does, EXCEPT the
codes of `HOLDING`: those it never swallows - it re-raises them, so the backbone names the reason `read_throttled`
instead of deciding on a failing value the budget caused (`is_holding`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

HOLDING = frozenset({"rate_limited", "throttled"})
"""The codes a rule module re-raises instead of reading them as a failing value (module docstring)."""
Params = Mapping[str, str | int]


class GitHubRead(Protocol):
    """GitHub's REST answers as the rule modules read them (module docstring)."""

    async def get(self, path: str, params: Params | None = None) -> Any:
        """The JSON of `GET {path}` (`/repos/{owner}/{name}/...`), answered from the ETag cache on a `304`."""
        ...

    async def items(
        self, path: str, *, key: str | None = None, params: Params | None = None, max_pages: int = 10
    ) -> list[Any]:
        """Every item of a paged list (`per_page` 100; `key` names the list inside an object answer, such as
        `check_runs`); `GitHubAppError` `invalid_answer` when GitHub has more than `max_pages` pages."""
        ...

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        """The text of a file at `ref` (`GET /repos/{repo}/contents/{path}?ref=`, base64 decoded as UTF-8); None when
        GitHub answers `404`; `GitHubAppError` `invalid_answer` for an answer that is no file of UTF-8 text."""
        ...


class FreshRead(GitHubRead, Protocol):
    """A `GitHubRead` that can also ask GitHub whatever was read before."""

    async def fresh(self, path: str, params: Params | None = None) -> Any:
        """As `get`, but never an answer an earlier build of the same pass read."""
        ...


def is_holding(error: BaseException) -> bool:
    """Whether a failure is one a rule module re-raises (`HOLDING`)."""
    code = getattr(error, "code", None)
    return code in HOLDING
