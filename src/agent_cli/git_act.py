"""Git push and GitHub mergeability checks for `agent run`."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime
from typing import NamedTuple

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


Display = tuple[str, str, datetime]
"""What an entry is known by where ``gh`` prints no ID: its kind (``check_run``, ``status``), name and time."""


class Known(NamedTuple):
    """What the hub says of the checks of a head (ADR-3794 point 4)."""

    displays: Mapping[Display, int] = {}
    """How many entries that only show something it knows of each kind, name and time."""
    checks: Collection[tuple[str, str]] = frozenset()
    """The kind and the name of the entries it keeps as checks."""
    unknown: str = ""
    """Why it says nothing."""


def known_displays(repo: str, number: int, head: str) -> Known:
    """Which entries among the checks of ``head`` only show something (ADR-3794), or why none is known.

    ``gh`` names no App with a check, and neither its name nor its link proves one. The hub of agent.dfx.swiss knows the
    App from GitHub's deliveries, so only what it names is a display; every other entry is a check.
    """
    try:
        from agent_platform.displays import read
    except ImportError:
        return Known(unknown="the agent platform's tool is not installed")
    found = read(repo, number, head)
    return Known(found.entries, found.checks, found.unknown or "")


def _time(value: object) -> datetime | None:
    """A time of ``gh``, which prints one that is not set as the year 1."""
    try:
        found = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return None if found.tzinfo is None or found.year == 1 else found.astimezone(UTC)


def kind_of(entry: Mapping[str, object]) -> str:
    """The kind of an entry of ``statusCheckRollup`` as the hub names it."""
    return {"CheckRun": "check_run", "StatusContext": "status"}.get(str(entry.get("__typename")), "")


def _display_of(entry: Mapping[str, object]) -> Display | None:
    """What a display of the hub would be known by if ``entry`` were one: a job of a workflow is none, and neither is an
    entry without a kind, a name or a time. The time is the one the hub keeps: a check run's end, else its start."""
    kind = kind_of(entry)
    name = entry.get("name") if kind == "check_run" else entry.get("context")
    if kind == "" or not isinstance(name, str) or entry.get("workflowName"):
        return None
    ended = kind == "check_run" and str(entry.get("status") or "").upper() == "COMPLETED"
    at = (_time(entry.get("completedAt")) if ended else None) or _time(entry.get("startedAt"))
    return None if at is None else (kind, name, at)


def without_displays(rollup: Iterable[object], displays: Mapping[Display, int]) -> list[object]:
    """The entries of ``statusCheckRollup`` but those that are proven displays: kind, name and time are the ones of a
    display the hub knows, and no more entries claim it than it knows. Everything else stays and counts, also an entry
    whose delivery the hub has not read yet. ``rollup`` is the whole one: a passed entry left out claims nothing, and a
    failed check could then take its display."""
    entries = list(rollup)
    keys = [_display_of(entry) if isinstance(entry, Mapping) else None for entry in entries]
    claims = Counter(key for key in keys if key is not None)
    return [
        entry
        for entry, key in zip(entries, keys, strict=True)
        if key is None or claims[key] > displays.get(key, 0)
    ]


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


def _name(entry: object) -> str:
    if not isinstance(entry, dict):
        raise GitActError("check entry is not an object")
    name = entry.get("name") or entry.get("context")
    if not isinstance(name, str) or name == "":
        raise GitActError("check missing name")
    return name


def _rollup_state(entry: Mapping[str, object]) -> object:
    """The state `gh pr checks` would give an entry of the rollup: a check run that has not ended has no conclusion."""
    return entry.get("state") or entry.get("conclusion") or entry.get("status")


def _unproven(entry: object) -> bool:
    """Whether an entry of the rollup without a workflow did not pass, so that only a known display explains it."""
    if not isinstance(entry, Mapping) or entry.get("workflowName"):
        return False
    return str(_rollup_state(entry) or "").upper() != "SUCCESS"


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
            "--json", "mergeable,state,url,number,headRefOid,statusCheckRollup",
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
    if "statusCheckRollup" not in view:
        raise GitActError("pr view missing statusCheckRollup")
    rollup = view["statusCheckRollup"]
    if rollup is None:  # a head without any check
        rollup = []
    if not isinstance(rollup, list):
        raise GitActError("statusCheckRollup is not a JSON array")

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
    # Two entries without a workflow and with one name can come from two Apps, and `gh pr checks` lists only the
    # newer one: the rollup of the head has both. An older run of a workflow stays replaced by its newer one.
    seen: set[tuple[object, ...]] = set()
    for item in rollup:
        name, check_state = _name(item), _rollup_state(item)
        if item.get("workflowName"):
            continue
        seen.add((name, str(check_state or "").upper(), item.get("detailsUrl") or item.get("targetUrl") or ""))
    for item in checks:
        name, state = _name(item), str(item.get("state") or "").upper()
        # an entry the rollup had is judged there, by its kind and time; a newer one is no known display
        if state != "SUCCESS" and (item.get("workflow") or (name, state, item.get("link") or "") not in seen):
            raise GitActError(f"check {name} is {item.get('state')}")
    # the hub is asked only when an entry needs it (E-93); then the whole rollup claims its displays, passed ones too
    if any(_unproven(item) for item in rollup):
        known = known_displays(target_repo, view_number, oid)
        for item in filter(_unproven, without_displays(rollup, known.displays)):
            why = f" ({known.unknown})" if known.unknown else ""
            raise GitActError(f"check {_name(item)} is {_rollup_state(item)}{why}")

    return f"mergeable number={view_number} checks=ok"
