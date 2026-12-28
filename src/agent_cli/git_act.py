"""Git push and GitHub mergeability checks for `agent run`."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from .runtime import Completed

Runner = Callable[[list[str]], Completed]

PROTECTED = frozenset({"develop", "main", "master"})

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_REPO_NAME = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class GitActError(Exception):
    """Fail-loud; cmd_run maps this to die()."""


def _git(cwd: str, *parts: str) -> list[str]:
    return ["git", "-C", cwd, *parts]


def _fail_detail(completed: Completed, fallback: str) -> str:
    detail = (completed.stderr or completed.stdout or fallback).strip()
    return detail or fallback


def _may_be_display(item: dict) -> bool:
    """The entry looks like one of the hub's own, which only show something (ADR-3794): the state of the light checks
    or a dispatched run. `gh pr checks` does not tell such a check run from a commit status, so `_displays` decides."""
    from .coordinator_github import _SHOWN_URL
    from .pr_lifecycle import LIGHT_STATUS

    link = str(item.get("link") or "")
    return item.get("name") == LIGHT_STATUS or (not item.get("workflow") and _SHOWN_URL.fullmatch(link) is not None)


def _displays(runner: Runner, repo: str, number: int) -> frozenset[str]:
    """The names of the entries on the pull request that are no checks: the light checks' and the shown runs'."""
    from .coordinator_github import _shown_run
    from .pr_lifecycle import LIGHT_STATUS

    completed = runner(["gh", "pr", "view", str(number), "--repo", repo, "--json", "statusCheckRollup"])
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "gh failed"))
    try:
        rollup = json.loads(completed.stdout)["statusCheckRollup"]
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise GitActError("gh pr view names no checks") from exc
    if not isinstance(rollup, list):
        raise GitActError("gh pr view names no checks")
    shown = {str(check.get("name")) for check in rollup if isinstance(check, dict) and _shown_run(check)}
    return frozenset({LIGHT_STATUS, *shown})


def push_branch(*, cwd: str, runner: Runner) -> str:
    """Push the current branch if needed. Return HEAD sha (lowercase hex)."""
    completed = runner(_git(cwd, "rev-parse", "--abbrev-ref", "HEAD"))
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "git failed"))
    branch = completed.stdout.strip()
    if not branch:
        raise GitActError("empty branch name")
    if branch in PROTECTED:
        raise GitActError(f"refusing to push protected branch {branch}")

    completed = runner(_git(cwd, "status", "--porcelain", "--untracked-files=all"))
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "git failed"))
    if completed.stdout.strip():
        raise GitActError("uncommitted changes")

    completed = runner(_git(cwd, "rev-parse", "--abbrev-ref", "@{upstream}"))
    if completed.returncode != 0:
        raise GitActError("no upstream")
    upstream = completed.stdout.strip()
    if not upstream:
        raise GitActError("no upstream")

    completed = runner(_git(cwd, "config", "--get", f"branch.{branch}.remote"))
    if completed.returncode != 0 or not completed.stdout.strip():
        raise GitActError("no upstream remote")
    remote = completed.stdout.strip()
    completed = runner(_git(cwd, "config", "--get", f"branch.{branch}.merge"))
    if completed.returncode != 0 or not completed.stdout.strip():
        raise GitActError("no upstream merge ref")
    merge_ref = completed.stdout.strip()
    if not merge_ref.startswith("refs/heads/"):
        raise GitActError(f"unexpected merge ref {merge_ref!r}")
    merge_short = merge_ref[len("refs/heads/") :]
    if merge_short in PROTECTED:
        raise GitActError(f"upstream tracks protected branch {merge_short}")

    completed = runner(_git(cwd, "fetch", "--", remote))
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "git fetch failed"))

    completed = runner(
        _git(cwd, "rev-list", "--left-right", "--count", "@{upstream}...HEAD")
    )
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "git failed"))
    count_raw = completed.stdout.strip()
    parts = count_raw.replace("\t", " ").split()
    if len(parts) != 2:
        raise GitActError(f"bad rev-list count: {count_raw!r}")
    try:
        behind = int(parts[0])
        ahead = int(parts[1])
    except ValueError as exc:
        raise GitActError(f"bad rev-list count: {count_raw!r}") from exc
    if behind < 0 or ahead < 0:
        raise GitActError(f"bad rev-list count: {count_raw!r}")
    if behind > 0:
        raise GitActError("branch is behind upstream")
    if ahead > 0:
        completed = runner(
            _git(cwd, "push", "--", remote, f"HEAD:{merge_ref}")
        )
        if completed.returncode != 0:
            raise GitActError(_fail_detail(completed, "git push failed"))

    completed = runner(_git(cwd, "rev-parse", "HEAD"))
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "git failed"))
    sha = completed.stdout.strip()
    if not _SHA_RE.fullmatch(sha):
        raise GitActError(f"bad HEAD sha: {sha!r}")
    return sha.lower()


def measure_mergeable(
    *,
    cwd: str,
    runner: Runner,
    expected_head: str | None = None,
    repo: str | None = None,
    number: int | None = None,
) -> str:
    """Return a short evidence string when the current branch PR is MERGEABLE
    and every GitHub check is SUCCESS (or there are no checks). Else raise GitActError.

    Prefer an explicit task ``repo`` + PR ``number`` (fork target may differ from
    origin). Otherwise derive the branch via mapped ``git -C`` and a validated
    origin remote. Every ``gh`` call gets both ``--repo`` and a PR selector so
    container-backed accounts do not depend on executor cwd.
    """
    from .github_accounts import GitHubHttpsRemoteError, validate_repo_remote

    selector: str
    target_repo: str
    if repo is not None or number is not None:
        if repo is None or number is None:
            raise GitActError("pull request repo and number must be provided together")
        if not isinstance(repo, str) or _REPO_NAME.fullmatch(repo) is None:
            raise GitActError("invalid pull request repository")
        if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
            raise GitActError("invalid pull request number")
        target_repo = repo
        selector = str(number)
    else:
        try:
            target_repo = validate_repo_remote(runner, cwd, "origin")
        except GitHubHttpsRemoteError as exc:
            raise GitActError(str(exc)) from exc
        completed = runner(_git(cwd, "rev-parse", "--abbrev-ref", "HEAD"))
        if completed.returncode != 0:
            raise GitActError(_fail_detail(completed, "git failed"))
        branch = completed.stdout.strip()
        if not branch or branch == "HEAD":
            raise GitActError("empty branch name")
        selector = branch

    completed = runner(
        [
            "gh", "pr", "view", selector, "--repo", target_repo,
            "--json", "mergeable,state,url,number,headRefOid",
        ]
    )
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "gh failed"))
    raw = completed.stdout.strip()
    if raw == "":
        raise GitActError("gh returned empty output")
    try:
        view = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GitActError("gh returned invalid JSON") from exc
    if not isinstance(view, dict):
        raise GitActError("gh pr view is not a JSON object")
    mergeable = view.get("mergeable")
    state = view.get("state")
    state_ok = isinstance(state, str) and state.upper() == "OPEN"
    if mergeable != "MERGEABLE" or not state_ok:
        raise GitActError(f"mergeable={mergeable!r} state={state!r}")
    view_number = view.get("number")
    if isinstance(view_number, bool) or not isinstance(view_number, int) or view_number <= 0:
        raise GitActError("pr view missing number")
    oid = view.get("headRefOid")
    if not isinstance(oid, str) or oid == "":
        raise GitActError("pr view missing headRefOid")
    oid = oid.lower()
    if expected_head:
        want = expected_head.lower()
        if want != oid and not (7 <= len(want) < len(oid) and oid.startswith(want)):
            raise GitActError(f"pr head {oid} does not match {want}")

    completed = runner(
        ["gh", "pr", "checks", str(view_number), "--repo", target_repo, "--json", "name,state,workflow,link"]
    )
    if completed.returncode != 0:
        raise GitActError(_fail_detail(completed, "gh failed"))
    raw = completed.stdout.strip()
    if raw == "":
        raise GitActError("gh returned empty output")
    try:
        checks = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GitActError("gh returned invalid JSON") from exc
    if not isinstance(checks, list):
        raise GitActError("gh pr checks is not a JSON array")
    displays: frozenset[str] | None = None
    for item in checks:
        if not isinstance(item, dict):
            raise GitActError("check entry is not an object")
        name = item.get("name")
        if not isinstance(name, str) or name == "":
            raise GitActError("check missing name")
        check_state = item.get("state")
        if str(check_state or "").upper() != "SUCCESS":
            if _may_be_display(item):
                if displays is None:
                    displays = _displays(runner, target_repo, view_number)
                if name in displays:
                    continue
            raise GitActError(f"check {name} is {check_state}")

    return f"mergeable number={view_number} checks=ok"
