"""E-93 CLI Agent API client: reads GitHub facts through the Agent API, never GitHub directly.

Replaces `a38_guard.default_request()` and other direct GitHub HTTP calls in the CLI.
Under E-93 (KONZEPT E-93 point 2), the CLI reads GitHub facts exclusively through
the Agent API, which serves data from the Agent DB — populated by the central synchronizer.

No GitHub requests regardless of flags. No local cache or proxy.
One HTTP client, one Agent API endpoint per resource.
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

# Agent API base URL (from environment or default)
AGENT_API_URL = os.environ.get("AGENT_API_URL", "http://localhost:8000")
AGENT_API_TOKEN = os.environ.get("AGENT_API_TOKEN", "")

MAX_BYTES = 256 * 1024
TIMEOUT = 30


def _api_request(method: str, path: str, body: bytes | None = None) -> tuple[int, Any, dict[str, str]]:
    """Make an HTTP request to the Agent API. Returns (status, json_body, headers).

    This is the E-93 replacement for a38_guard.default_request().
    All GitHub facts come from the Agent DB through this API.
    """
    url = f"{AGENT_API_URL}{path}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "agent-cli-e93",
    }
    if AGENT_API_TOKEN:
        headers["Authorization"] = f"Bearer {AGENT_API_TOKEN}"
    if body is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                return 413, {"error": "response too large"}, dict(resp.headers)
            header_map = {k.lower(): v for k, v in resp.headers.items()}
            status = resp.getcode()
            if not raw:
                return status, None, header_map
            try:
                return status, json.loads(raw.decode("utf-8")), header_map
            except (UnicodeDecodeError, json.JSONDecodeError):
                return status, {"raw": raw.decode("utf-8", errors="replace")}, header_map
    except urllib.error.HTTPError as e:
        return e.code, {"error": str(e)}, {}
    except OSError as e:
        return 502, {"error": f"Agent API unreachable: {e}"}, {}


def get_pull_state(owner: str, repo: str, number: int) -> dict[str, Any] | None:
    """Read full PR state from the Agent DB via Agent API.

    Replaces GitHub GET /repos/{owner}/{repo}/pulls/{number}.
    """
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/{number}")
    if status == 200 and isinstance(body, dict):
        return body
    return None


def get_pull_reviews(owner: str, repo: str, number: int) -> list[dict[str, Any]]:
    """Read PR reviews from the Agent DB via Agent API.

    Replaces GitHub GET /repos/{owner}/{repo}/pulls/{number}/reviews.
    """
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/{number}/reviews")
    if status == 200 and isinstance(body, list):
        return body
    return []


def get_pull_checks(owner: str, repo: str, head_sha: str) -> dict[str, Any]:
    """Read PR check runs from the Agent DB via Agent API.

    Replaces GitHub GET /repos/{owner}/{repo}/commits/{sha}/check-runs.
    """
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/commits/{head_sha}/checks")
    if status == 200 and isinstance(body, dict):
        return body
    return {"check_runs": [], "total_count": 0}


def get_decision(owner: str, repo: str, number: int) -> dict[str, Any] | None:
    """Read the E-93 decision for a pull request from the Agent DB."""
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/{number}/decision")
    if status == 200 and isinstance(body, dict):
        return body
    return None


def get_repo_evaluation(owner: str, repo: str) -> dict[str, Any] | None:
    """Read repository evaluation state from the Agent DB."""
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/evaluation")
    if status == 200 and isinstance(body, dict):
        return body
    return None


def list_blocked_pulls(owner: str, repo: str) -> list[dict[str, Any]]:
    """List blocked pull requests from the Agent DB."""
    status, body, _ = _api_request("GET", f"/v1/pulls/{owner}/{repo}/blocked")
    if status == 200 and isinstance(body, list):
        return body
    return []


# -- E-93 default_request replacement for a38_guard.py --
def e93_default_request(
    method: str,
    url: str,
    *,
    token: str = "",
    body: bytes | None = None,
    timeout: float = TIMEOUT,
) -> tuple[int, Any, dict[str, str]]:
    """E-93 replacement for a38_guard.default_request().

    Routes GitHub API paths to Agent API paths. No direct GitHub access.
    Maps:
      GET /repos/{owner}/{repo}/pulls/{n}           → GET /v1/pulls/{owner}/{repo}/{n}
      GET /repos/{owner}/{repo}/pulls/{n}/reviews   → GET /v1/pulls/{owner}/{repo}/{n}/reviews
      GET /repos/{owner}/{repo}/commits/{sha}/check-runs → GET /v1/pulls/{owner}/{repo}/commits/{sha}/checks
      GET /repos/{owner}/{repo}/contents/...        → (returns 404; files not synced)
      POST/PATCH /repos/...                         → (returns 403; writes go through central executors)
    """
    import re
    # Parse GitHub REST path → Agent API path
    m = re.match(r'^https?://api\.github\.com/repos/([^/]+)/([^/]+)(/.*)?$', url)
    if m:
        owner, repo_name = m.group(1), m.group(2)
        rest = m.group(3) or ""
    else:
        # Not a recognized GitHub URL — return error
        return 404, {"error": "not a recognized GitHub API path; use Agent API"}, {}

    # Map known paths
    pulls_match = re.match(r'^/pulls/(\d+)$', rest)
    reviews_match = re.match(r'^/pulls/(\d+)/reviews$', rest)
    checks_match = re.match(r'^/commits/([0-9a-f]{40,64})/check-runs$', rest)
    statuses_match = re.match(r'^/commits/([0-9a-f]{40,64})/status(es)?$', rest)

    if pulls_match and method.upper() == "GET":
        number = int(pulls_match.group(1))
        return _api_request("GET", f"/v1/pulls/{owner}/{repo_name}/{number}")
    if reviews_match and method.upper() == "GET":
        number = int(reviews_match.group(1))
        return _api_request("GET", f"/v1/pulls/{owner}/{repo_name}/{number}/reviews")
    if (checks_match or statuses_match) and method.upper() == "GET":
        sha = (checks_match or statuses_match).group(1)
        return _api_request("GET", f"/v1/pulls/{owner}/{repo_name}/commits/{sha}/checks")

    # All other paths (contents, writes, etc.): return 404 or 403
    if method.upper() in ("POST", "PATCH", "PUT", "DELETE"):
        return 403, {"error": "E-93: writes go through central executors, not CLI"}, {}
    return 404, {"error": f"E-93: path not synced to Agent DB: {rest}"}, {}
