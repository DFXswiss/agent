"""Git push and GitHub mergeability checks for `agent run`."""

from __future__ import annotations

import json
import re
import time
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


Display = tuple[str, str, str, str, datetime]
"""What an entry is known by where ``gh`` prints no ID: its kind (``check_run``), its name, its status and its
conclusion in small letters (the conclusion empty while it has not ended) and the time of that state (its end, else its
start)."""


class Known(NamedTuple):
    """What the hub says of the checks of a head (ADR-3794 point 4)."""

    displays: Collection[Display] = frozenset()
    """The entries that only show something, of each name the newest one."""
    checks: Collection[tuple[str, str, str, str]] = frozenset()
    """The kind, the name, the status and the conclusion of the entries it keeps as checks."""
    unknown: str = ""
    """Why it says nothing, or not all."""


def clocks() -> tuple[float, float]:
    """Both clocks of this moment: one alone may miss time (``agent_platform.displays.passed``)."""
    return time.monotonic(), time.time()


def known_displays(repo: str, number: int, head: str, started: tuple[float, float]) -> Known:
    """Which entries among the checks of ``head`` only show something (ADR-3794), or why none is known.

    ``gh`` names no App with a check, and neither its name nor its link proves one. The hub of agent.dfx.swiss knows the
    App from GitHub's deliveries, so only what it names is a display; every other entry is a check. ``started`` is
    ``clocks()`` from before the rollup was read: a display the hub knows only since then may be missing there.
    """
    try:
        from agent_platform.displays import read
    except ImportError:
        return Known(unknown="the agent platform's tool is not installed")
    found = read(repo, number, head, started)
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
    """What a display of the hub would be known by if ``entry`` were one. A job of a workflow is none, a commit status
    is none, and neither is an entry of which ``gh`` left out a part or gave one that contradicts another."""
    name, status, conclusion = entry.get("name"), entry.get("status"), entry.get("conclusion")
    if kind_of(entry) != "check_run" or entry.get("workflowName") != "" or not isinstance(name, str):
        return None
    if not isinstance(status, str) or not status or not isinstance(conclusion, str):
        return None
    ended = status.upper() == "COMPLETED"
    at = _time(entry.get("completedAt" if ended else "startedAt"))
    if at is None or ended != bool(conclusion):
        return None
    return "check_run", name, status.lower(), conclusion.lower(), at


def _names(entry: object) -> set[str]:
    """The names an entry of the rollup carries, a check run's and a commit status's, in whatever case."""
    if not isinstance(entry, Mapping):
        return set()
    names = (entry.get("name"), entry.get("context"))
    return {name.strip().casefold() for name in names if isinstance(name, str) and name.strip()}


def without_displays(rollup: Iterable[object], displays: Collection[Display]) -> list[object]:
    """The entries of ``statusCheckRollup`` but those that are proven displays. ``rollup`` is the whole one.

    An entry is left out only when it is the only one of its name, of any kind and also counting the jobs of workflows,
    and the hub knows a display with its kind, name, status, conclusion and time. With a second entry of the name all
    of them count.
    That one entry of the name is the display rests on this: a check suite holds the check runs of one App for one
    commit (GitHub's REST guide on checks), so a check of another App never replaces the display in GitHub's list but
    stands beside it, and ``gh pr view`` reads every page of that list and drops nothing (only ``gh pr checks`` does).
    A commit status is never left out: of a context GitHub shows the newest one alone, whoever posted it.
    """
    entries = list(rollup)
    names = [_names(entry) for entry in entries]
    if not all(names):  # one without a name may carry any
        return entries
    carried = Counter(name for found in names for name in found)
    return [
        entry
        for entry, found in zip(entries, names, strict=True)
        if any(carried[name] > 1 for name in found)
        or not isinstance(entry, Mapping)
        or _display_of(entry) not in displays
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
    """The state `gh pr checks` would give an entry of the rollup: the conclusion only of a check run that ended."""
    status = entry.get("status")
    if status and str(status).upper() != "COMPLETED":
        return status
    return entry.get("state") or entry.get("conclusion") or status


def _listed(entry: Mapping[str, object], state: object, link: object) -> tuple[str, ...] | None:
    """What tells an entry of the rollup from one of ``gh pr checks``: name, state, link, start and end; None when the
    start or the end is missing, for then nothing says that two of them are one."""
    started, ended = entry.get("startedAt"), entry.get("completedAt")
    if not isinstance(started, str) or not isinstance(ended, str):
        return None
    return _name(entry), str(state or "").upper(), str(link or ""), started, ended


def _newest_starts(entries: Iterable[dict], workflow: str) -> dict[tuple[str, str], datetime | None]:
    """The newest start of each job of a workflow by its name and its workflow's, None where no entry has one.

    ``gh pr checks`` keeps of one name, workflow and event the entry that started last, so over all events its newest
    start is the one of the rollup when both lists are of one head, or a later one when a job began in between.
    """
    found: dict[tuple[str, str], datetime | None] = {}
    for item in entries:
        key = (_name(item), str(item.get(workflow) or ""))
        if key[1]:
            starts = [at for at in (found.get(key), _time(item.get("startedAt"))) if at is not None]
            found[key] = max(starts, default=None)
    return found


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

    started = clocks()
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
        [
            "gh", "pr", "checks", str(view_number), "--repo", target_repo,
            "--json", "name,state,workflow,link,startedAt,completedAt",
        ]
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
    seen: set[tuple[str, ...] | None] = set()
    for item in rollup:
        _name(item)  # an entry without a name is an error, whatever else it says
        if not item.get("workflowName"):
            seen.add(_listed(item, _rollup_state(item), item.get("detailsUrl") or item.get("targetUrl")))
    # A job of a workflow is judged in that later list, which has the newest run of each: one that is missing there, or
    # that began before the one of the rollup, says that the list is of another head.
    jobs = _newest_starts(checks, "workflow")
    for (name, workflow), began in _newest_starts(rollup, "workflowName").items():
        if (name, workflow) not in jobs:
            raise GitActError(f"check {name} is missing in gh pr checks")
        later = jobs[name, workflow]
        if began is not None and (later is None or later < began):
            raise GitActError(f"check {name} in gh pr checks is older than the one of the head")
    for item in checks:
        name, listed = _name(item), _listed(item, item.get("state"), item.get("link"))
        # an entry the rollup had is judged there; one it did not have came later, and nothing proves it a display
        if str(item.get("state") or "").upper() != "SUCCESS" and (
            item.get("workflow") or listed is None or listed not in seen
        ):
            raise GitActError(f"check {name} is {item.get('state')}")
    # the hub is asked only when an entry needs it (E-93); then the whole rollup says which names stand alone
    if any(_unproven(item) for item in rollup):
        known = known_displays(target_repo, view_number, oid, started)
        for item in filter(_unproven, without_displays(rollup, known.displays)):
            why = f" ({known.unknown})" if known.unknown else ""
            raise GitActError(f"check {_name(item)} is {_rollup_state(item)}{why}")

    return f"mergeable number={view_number} checks=ok"
