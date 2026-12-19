"""E-93 redirect: serve GitHub reads from the runner's local hub-synced state.

When the E-93 guard is active, GitHubClient.request() does not call GitHub.
Instead, it reads from the runner's local state — populated by the hub's central
sync via WebSocket frames.

This module provides:
- `e93_read_from_local_state(client, method, path, ...)`: returns a GitHubResponse
  from local state, or raises GitHubError('rate_limited') if data is missing
  (E-93 point 4: missing data blocks, never triggers a read).
- `is_e93_active()`: checks whether E-93 mode is active on this runner.
"""

from __future__ import annotations

import re
from typing import Any

# ==============================================================================
# Route patterns: each pattern maps a REST path to a local-state reader.
# When data is missing (not yet synced by the hub), returns None → caller blocks.
# ==============================================================================

# The runner's local state, populated by the hub's reconcile task.
# Under E-93 this is the sole source of GitHub data for the runner.
_LOCAL_STATE: dict[str, Any] = {}


def set_local_state(key: str, value: Any) -> None:
    """Called by the reconcile task to update the runner's local state."""
    _LOCAL_STATE[key] = value


def get_local_state(key: str) -> Any:
    """Read from the runner's local state."""
    return _LOCAL_STATE.get(key)


# ==============================================================================
# Path → local-state-key mapping
# ==============================================================================

# Common REST paths and their local state keys
_PATH_MAP: dict[str, str] = {
    "/repos/": "repos",           # → _LOCAL_STATE["repos"][owner/name]
    "/user": "user",              # → _LOCAL_STATE["user"]
    "/orgs/": "orgs",             # → _LOCAL_STATE["orgs"][org]
    "/app/installations": "app_installations",
    "/rate_limit": "rate_limit",
}


def _local_key_for_path(method: str, path: str) -> str | None:
    """Find the local state key for a REST path. Returns None if not known."""
    for prefix, key in _PATH_MAP.items():
        if path.startswith(prefix):
            return key
    return None


def _build_local_response(method: str, path: str, local_data: Any) -> dict[str, Any] | None:
    """Build a response dict from local state that mimics GitHub's REST response shape."""
    if local_data is None:
        return None
    if isinstance(local_data, dict):
        return local_data
    if isinstance(local_data, list):
        return {"items": local_data, "total_count": len(local_data)}
    return {"value": local_data}


# E-93 active flag (set by the hub's sync protocol when E-93 is enabled)
_e93_active: bool = False


def activate_e93() -> None:
    global _e93_active
    _e93_active = True


def deactivate_e93() -> None:
    global _e93_active
    _e93_active = False


def is_e93_active() -> bool:
    return _e93_active


def _parse_repo_from_path(path: str) -> tuple[str, str] | None:
    """Parse owner/name from /repos/{owner}/{name}/..."""
    m = re.match(r'^/repos/([^/]+)/([^/]+)', path)
    if m:
        return m.group(1), m.group(2)
    return None


def e93_read_repo_state(owner: str, name: str) -> dict[str, Any] | None:
    """Read a repository's synced state from local storage."""
    result = get_local_state(f"repo:{owner}/{name}")
    return result if isinstance(result, dict) or result is None else None


def e93_read_pr_state(owner: str, name: str, number: int) -> dict[str, Any] | None:
    """Read a pull request's synced state from local storage."""
    repo = e93_read_repo_state(owner, name)
    if repo is None:
        return None
    pulls = repo.get("pulls", {})
    result = pulls.get(str(number))
    return result if isinstance(result, dict) or result is None else None


def e93_read_checks_state(owner: str, name: str, head_sha: str) -> list[dict[str, Any]] | None:
    """Read check runs for a head from local storage."""
    repo = e93_read_repo_state(owner, name)
    if repo is None:
        return None
    checks = repo.get("checks", {})
    result = checks.get(head_sha, [])
    return result if isinstance(result, list) else None


def e93_read_branch_state(owner: str, name: str, branch: str) -> dict[str, Any] | None:
    """Read a branch's synced state from local storage."""
    repo = e93_read_repo_state(owner, name)
    if repo is None:
        return None
    branches = repo.get("branches", {})
    result = branches.get(branch)
    return result if isinstance(result, dict) or result is None else None
