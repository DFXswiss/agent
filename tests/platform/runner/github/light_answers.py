"""GitHub's answers to the reads of the light-check rule of every merge (`agent_runner.github.checks_rule`, ADR-1153
decision 10) for the fakes of the merge tests: the trusted `.github/pr-guard.json` of the default branch naming the
light check `check` of `platform-pr-check`, and a green run of it on the head (its workflow run and its check run)."""

from __future__ import annotations

import base64
import json
from typing import Any

PR_CHECK = ".github/workflows/platform-pr-check.yml"
LIGHT = {
    "schema": "pr-guard/v1",
    "a38": {"enforce": [], "exclude": [], "default": "exclude"},
    "workflow_approval": {"enabled": True, "workflows": [PR_CHECK]},
    "lifecycle": {
        "enabled": True,
        "auto_ready": False,
        "required_workflows": [PR_CHECK],
        "ignored_workflows": [],
        "required_checks": {PR_CHECK: ["check"]},
    },
}
GUARD = {"content": base64.b64encode(json.dumps(LIGHT).encode()).decode()}
WORKFLOW_RUNS = [
    {"id": 1, "path": PR_CHECK, "status": "completed", "conclusion": "success", "created_at": "2026-12-14T10:00:00Z"}
]
CHECK_RUNS = [{"id": 2, "name": "check", "status": "completed", "conclusion": "success"}]
ANSWERS: dict[str, Any] = {
    "/contents/.github/pr-guard.json": GUARD,
    "/actions/runs": {"total_count": 1, "workflow_runs": WORKFLOW_RUNS},
    "/check-runs": {"total_count": 1, "check_runs": CHECK_RUNS},
}
"""The answer by the end of the request's path."""


def answer(path: str) -> Any | None:
    """GitHub's answer to a read of the light-check rule at `path`, None for another path."""
    return next((body for suffix, body in ANSWERS.items() if path.endswith(suffix)), None)


def base(ref: str, default: str, repo: str) -> dict[str, Any]:
    """The `base` of a pull request as GitHub answers it: its branch and its repository with the default branch."""
    return {"ref": ref, "repo": {"full_name": repo, "default_branch": default}}
