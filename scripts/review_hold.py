"""The pull request CI of this repository waits for the defect-free Review 1 comment of its head (ADR-692).

ADR-655 runs the full suite of a pull request only after the defect-free Review 1 comment of the same head, and the
CI controller already holds the checks of `.agent/ci.json` that way. This repository's own suites run on GitHub
Actions (ADR-552); this script brings the same rule there in two halves that decide with the same guard function,
`agent_cli.a38_review.first_review_on_head_at` (the guard's record `first_on_head_at`: the oldest first-run comment of
the pull request's author, counted by the guard, that names exactly the head - a first run counts only with
`defects` 0):

- **gate** (`python3 -P scripts/review_hold.py gate`): the step `review 1` at the start of every held workflow, run on
  `pull_request` from a checkout of the default branch (never the pull request's code) with the workflow's read-only
  token. It passes when `CONFIG` of the default branch is off, for a release pull request (`develop` -> `staging` or
  `staging` -> `main` from this repository itself, ADR-758), while the release workflow is not active (then nothing
  would start a held run again) and
  once the comment of exactly the event's head exists; otherwise it fails with `HELD`, and the jobs behind it do not
  run. A failed step is never green: the guard's lifecycle refuses it, and every job of a held workflow that is not a
  matrix and that the change's scope needs (`pytest`, `timing`, `combine`, `guest-linux`, `docs`, `static`, `web`)
  fails with it instead of being skipped; the `scope` jobs and the job `plan` of platform-runner, which test nothing,
  pass.
- **release** (`python3 -P scripts/review_hold.py release`): the release workflow (`platform-review-hold.yml`), which
  runs from the default branch with a token that may re-run workflows, on every review comment and twice an hour (the
  sweep, for a comment that came while a gate was deciding). Once the comment of a pull request's current head
  exists, it re-runs the newest
  completed run of each held workflow for that head whose step `review 1` did not pass. A re-run keeps the
  `pull_request` event, its head, its read-only token and the privileges of the actor who started it, so a fork's code
  never runs with more.

`CONFIG` is the configuration: the copy of this file on the default branch is the one both halves run, so a pull
request cannot change it for itself. A new head is a new event: its runs wait for its own comment, and the
concurrency group of each workflow cancels the runs of the older head as before.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_cli.a38_guard import GitHubApi
from agent_cli.a38_review import (
    ReviewError,
    _head_committed_at,
    _pull_facts,
    first_review_on_head_at,
    parse_review_block,
    review_rules_bound,
)
from agent_cli.readme_only import pull_is_markdown_only

STEP = "review 1"
"""The name of the gate step in every held workflow; the release looks for it in the jobs of a run."""
HELD = "waiting for the defect-free Review 1 comment of this head"
RELEASED = "the defect-free Review 1 comment of this head exists"
OFF = "the default branch holds no pull request CI"
RELEASE_PULL = "the release pull request is not held"
NO_RELEASE = "the release workflow is not active, so nothing would start a held run again"
MAX_ATTEMPTS = 3
"""A run is re-run by the release while its attempt is below this; a gate that keeps failing stays failed."""
LIST_RUNS = 100
"""One page of workflow runs: the runs of one head, or the newest failed and cancelled ones for the sweep."""
SWEEP_CHECKS = 40
"""The sweep reads the comments of at most this many pull requests, those with the newest held runs (one read each)."""
SWEEP_PULLS = 20
"""The sweep releases at most this many of them, those with a candidate Review 1 comment (about ten reads each)."""
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_HELD_CONCLUSIONS = ("cancelled", "failure")
_HELD_STEP = frozenset({"cancelled", "failure", "skipped"})
"""How the step `review 1` of a held pull request run ends: failed, cancelled, or skipped when the checkout of the
default branch before it failed (on a pull request nothing else skips it)."""


class HoldError(Exception):
    """A fact the hold needs could not be read or is malformed; the gate then holds, the release re-runs nothing."""


@dataclass(frozen=True)
class HoldConfig:
    """Which workflows wait for Review 1, the workflow that releases them, and the release pull requests that never
    wait (ADR-655 section 4): `release_pairs` names each as (base, head) of this repository's own branches."""

    enabled: bool
    workflows: tuple[str, ...]
    release_workflow: str
    release_pairs: tuple[tuple[str, str], ...]


CONFIG = HoldConfig(
    enabled=True,
    workflows=(
        ".github/workflows/test.yml",
        ".github/workflows/platform-static.yml",
        ".github/workflows/platform-web.yml",
        ".github/workflows/platform-runner.yml",
    ),
    release_workflow=".github/workflows/platform-review-hold.yml",
    # develop -> staging -> main (ADR-758): each commit of both was reviewed in its own pull request to develop
    release_pairs=(("staging", "develop"), ("main", "staging")),
)


@dataclass(frozen=True)
class PullEvent:
    """The facts of a `pull_request` event the gate decides on (GitHub's own payload, passed through env)."""

    repo: str
    number: int
    head: str
    base_ref: str
    head_repo: str
    head_ref: str


def _candidate(comment: object, head: str, author_id: int) -> bool:
    """A comment of the author whose A38 machine block names exactly `head` with 0 defects; the guard decides the rest.

    The guard counts a first run of `head` only from such a comment, so this filter never drops one it would count."""
    if not isinstance(comment, Mapping):
        return False
    user = comment.get("user")
    poster = user.get("id") if isinstance(user, Mapping) else None
    if type(poster) is not int or poster != author_id:
        return False
    body = comment.get("body")
    try:
        payload = parse_review_block(body if isinstance(body, str) else "")
    except ReviewError:
        return False
    defects = payload.get("defects")
    return payload.get("head") == head and type(defects) is int and defects == 0


def review_1_at(api: Any, *, repo: str, number: int, head: str) -> str:
    """`created_at` of the defect-free Review 1 comment of exactly `head` as the guard records it, "" when it has none.

    Only the pull request's current head can have one: a head the pull request has moved past answers "". The guard's
    own `first_review_on_head_at` judges the comments, with the facts the guard reads for it."""
    facts = _pull_facts(api, repo, number)
    if facts is None:
        raise HoldError("pull request unavailable")
    current, base_sha, author_id = facts
    if current != head:
        return ""
    comments = [
        item for item in api.paginate(f"/repos/{repo}/issues/{number}/comments") if _candidate(item, head, author_id)
    ]
    if not comments:
        return ""
    guard_id, _login = api.resolve_own_user()
    committed_at = _head_committed_at(api, repo, head)
    if committed_at is None:
        raise HoldError("head commit time unavailable")
    rules_bound = review_rules_bound(api, repo, base_sha)
    if rules_bound is None:
        raise HoldError("review rules unavailable")
    found: str = first_review_on_head_at(
        comments,
        author_id=author_id,
        guard_user_id=guard_id,
        committed_at=committed_at,
        head=head,
        markdown_only=pull_is_markdown_only(api, repo, number),
        rules_bound=rules_bound,
    )
    return found


def gate(api: Callable[[], Any], config: HoldConfig, event: PullEvent) -> tuple[bool, str]:
    """Whether the jobs of `event` may start, and why (module docstring). `api` makes the client only when needed."""
    if not config.enabled:
        return True, OFF
    if event.head_repo == event.repo and (event.base_ref, event.head_ref) in config.release_pairs:
        return True, RELEASE_PULL
    client = api()
    if not release_active(client, event.repo, config):
        return True, NO_RELEASE
    if review_1_at(client, repo=event.repo, number=event.number, head=event.head):
        return True, RELEASED
    return False, HELD


def release_active(api: Any, repo: str, config: HoldConfig) -> bool:
    """Whether the release workflow exists and is active (`GET /repos/{repo}/actions/workflows/{file}`)."""
    name = config.release_workflow.rsplit("/", 1)[-1]
    status, data, _headers = api.request("GET", f"/repos/{repo}/actions/workflows/{name}")
    if status == 404:
        return False
    if status != 200 or not isinstance(data, Mapping) or not isinstance(data.get("state"), str):
        raise HoldError(f"state of the release workflow unreadable (HTTP {status})")
    return bool(data["state"] == "active")


def _object(value: object, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise HoldError(f"{what} is not an object")
    return value


def _list(value: object, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise HoldError(f"{what} is not a list")
    return value


def _runs(api: Any, repo: str, query: str) -> list[Mapping[str, Any]]:
    data = _object(api.get_json(f"/repos/{repo}/actions/runs?{query}&per_page={LIST_RUNS}"), "workflow run list")
    return [_object(run, "workflow run") for run in _list(data.get("workflow_runs"), "workflow runs")]


def _held(api: Any, repo: str, run_id: int) -> bool:
    """Whether the latest attempt of the run has a job whose step `review 1` failed, was cancelled or was skipped."""
    data = _object(api.get_json(f"/repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"), "job list")
    for job in _list(data.get("jobs"), "jobs"):
        for item in _list(_object(job, "job").get("steps") or [], "steps"):
            step = _object(item, "step")
            if step.get("name") == STEP and step.get("conclusion") in _HELD_STEP:
                return True
    return False


def _run_key(run: Mapping[str, Any]) -> tuple[str, int]:
    ident = run.get("id")
    return str(run.get("created_at") or ""), ident if type(ident) is int else 0


def _held_runs(api: Any, config: HoldConfig, *, repo: str, sha: str, head_repo: str) -> list[tuple[int, int]]:
    """`(id, attempt)` of the newest completed run of each held workflow for `sha` and `head_repo` whose step `review 1`
    did not pass and whose attempt is below `MAX_ATTEMPTS`."""
    runs = [
        run
        for run in _runs(api, repo, f"head_sha={sha}&event=pull_request")
        if run.get("head_sha") == sha
        and _object(run.get("head_repository"), "run head repository").get("full_name") == head_repo
    ]
    held: list[tuple[int, int]] = []
    for path in config.workflows:
        mine = [run for run in runs if run.get("path") == path]
        if not mine:
            continue
        run = max(mine, key=_run_key)
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if type(run_id) is not int or type(attempt) is not int:
            raise HoldError("workflow run id or attempt unreadable")
        if run.get("status") == "completed" and attempt < MAX_ATTEMPTS and _held(api, repo, run_id):
            held.append((run_id, attempt))
    return held


def release_pull(api: Any, config: HoldConfig, *, repo: str, number: int, dry_run: bool = False) -> list[str]:
    """Re-run the held runs of the current head of pull request `number` once its Review 1 comment exists.

    The held runs are found first and the comment is checked only when there is one: a reviewed head whose suites ran
    and failed on their own stays among the failed runs the sweep reads, and costs then a few reads instead of the
    guard's whole check of the comment."""
    pull = _object(api.get_json(f"/repos/{repo}/pulls/{number}"), "pull request")
    if pull.get("state") != "open":
        return []
    head = _object(pull.get("head"), "pull request head")
    if head.get("repo") is None:
        return []  # the fork of the head was deleted: no run of it can be re-run
    sha = head.get("sha")
    head_repo = _object(head.get("repo"), "pull request head repository").get("full_name")
    if not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None or not isinstance(head_repo, str):
        raise HoldError("pull request head unreadable")
    held = _held_runs(api, config, repo=repo, sha=sha, head_repo=head_repo)
    if not held or not review_1_at(api, repo=repo, number=number, head=sha):
        return []
    writes: list[str] = []
    for run_id, attempt in held:
        if dry_run:
            writes.append(f"dry-run:rerun:{run_id}")
            continue
        status, _data, _headers = api.request("POST", f"/repos/{repo}/actions/runs/{run_id}/rerun")
        if status == 201:
            writes.append(f"rerun:{run_id}")
        elif _restarted(api, repo, run_id, attempt):
            writes.append(f"rerun:{run_id}:already")
        else:
            raise HoldError(f"re-run of workflow run {run_id} answered HTTP {status}")
    return writes


def _restarted(api: Any, repo: str, run_id: int, attempt: int) -> bool:
    """Whether another release already started the run again: a review comment and the schedule can release the same
    head at once, and GitHub refuses the second re-run of a run that is no longer completed."""
    run = _object(api.get_json(f"/repos/{repo}/actions/runs/{run_id}"), "workflow run")
    newer = run.get("run_attempt")
    return run.get("status") != "completed" or (type(newer) is int and newer > attempt)


def sweep_numbers(api: Any, config: HoldConfig, repo: str) -> list[int]:
    """Open pull requests whose current head has a failed or cancelled run of a held workflow among the newest and a
    comment of the author that may be its Review 1 (`_candidate`).

    Every push leaves held runs, so the newest held runs belong mostly to pull requests still being pushed, without a
    Review 1; a reviewed head whose release was missed has older runs. The sweep therefore reads the comments of at
    most `SWEEP_CHECKS` pull requests, those with the newest held runs, and names at most `SWEEP_PULLS` of them that
    have such a comment: every read shares the repository's hourly token quota with the guard."""
    heads: dict[str, tuple[int, int]] = {}
    for item in api.paginate(f"/repos/{repo}/pulls?state=open"):
        pull = _object(item, "pull request")
        sha = _object(pull.get("head"), "pull request head").get("sha")
        number = pull.get("number")
        user = pull.get("user")
        author = user.get("id") if isinstance(user, Mapping) else None
        if isinstance(sha, str) and type(number) is int and type(author) is int:
            heads[sha] = (number, author)
    found = sorted(
        (
            run
            for conclusion in _HELD_CONCLUSIONS
            for run in _runs(api, repo, f"event=pull_request&status={conclusion}")
            if run.get("path") in config.workflows and run.get("head_sha") in heads
        ),
        key=_run_key,
        reverse=True,
    )
    checked: list[int] = []
    numbers: list[int] = []
    for run in found:
        sha = str(run.get("head_sha"))
        number, author = heads[sha]
        if number in checked:
            continue
        if len(checked) >= SWEEP_CHECKS or len(numbers) >= SWEEP_PULLS:
            break
        checked.append(number)
        try:
            comments = api.paginate(f"/repos/{repo}/issues/{number}/comments")
        except GuardError:
            numbers.append(number)  # unreadable now: its release names the error, the next sweep tries again
            continue
        if any(_candidate(item, sha, author) for item in comments):
            numbers.append(number)
    return sorted(numbers)


def _comment_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    issue = _object(payload.get("issue"), "issue")
    number = issue.get("number")
    return [number] if "pull_request" in issue and type(number) is int else []


def _dispatch_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    inputs = _object(payload.get("inputs") or {}, "inputs")
    if inputs.get("all_open") in (True, "true"):
        return sweep_numbers(api, config, repo)
    pr = str(inputs.get("pr") or "")
    return [int(pr)] if pr.isascii() and pr.isdigit() and int(pr) > 0 else []


def _schedule_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    return sweep_numbers(api, config, repo)


_EVENTS: dict[str, Callable[[Any, HoldConfig, Mapping[str, Any], str], list[int]]] = {
    "issue_comment": _comment_numbers,
    "workflow_dispatch": _dispatch_numbers,
    "schedule": _schedule_numbers,
}


def event_numbers(api: Any, config: HoldConfig, *, event_name: str, payload: Mapping[str, Any], repo: str) -> list[int]:
    """The pull requests an event of the release workflow may release; never from the event's own pull request links."""
    numbers = _EVENTS.get(event_name)
    return [] if numbers is None else numbers(api, config, payload, repo)


def release(
    api: Any, config: HoldConfig, *, event_name: str, payload: Mapping[str, Any], repo: str, dry_run: bool = False
) -> dict[str, Any]:
    """Release every pull request the event names; one that fails does not stop the others, and a failure to find them
    is an error of the result as well, never an exception (main turns errors into warnings)."""
    writes: list[str] = []
    errors: list[str] = []
    if not config.enabled:
        return {"ok": True, "writes": writes, "errors": errors, "reason": OFF}
    try:
        numbers = event_numbers(api, config, event_name=event_name, payload=payload, repo=repo)
    except (HoldError, GuardError) as exc:
        return {"ok": False, "writes": writes, "errors": [f"{event_name}: {exc}"]}
    for number in numbers:
        try:
            writes.extend(release_pull(api, config, repo=repo, number=number, dry_run=dry_run))
        except (HoldError, GuardError) as exc:
            errors.append(f"#{number}: {exc}")
    return {"ok": not errors, "writes": writes, "errors": errors}


def _token(env: Mapping[str, str]) -> str:
    token = env.get("GH_TOKEN") or ""
    if not token:
        raise HoldError("GH_TOKEN is not set")
    return token


def _repo(value: str | None) -> str:
    if not isinstance(value, str) or _REPO_RE.fullmatch(value) is None:
        raise HoldError("repository must be owner/name")
    return value


def pull_event(env: Mapping[str, str]) -> PullEvent:
    """The gate's event from the step's environment (`HOLD_*`, set from GitHub's `pull_request` payload)."""
    number = env.get("HOLD_PR", "")
    head = env.get("HOLD_HEAD", "")
    if not number.isdigit() or int(number) < 1 or _SHA_RE.fullmatch(head) is None:
        raise HoldError("HOLD_PR or HOLD_HEAD is not a pull request number and head SHA")
    return PullEvent(
        repo=_repo(env.get("HOLD_REPO")),
        number=int(number),
        head=head,
        base_ref=env.get("HOLD_BASE_REF", ""),
        head_repo=env.get("HOLD_HEAD_REPO", ""),
        head_ref=env.get("HOLD_HEAD_REF", ""),
    )


def _summary(env: Mapping[str, str], text: str) -> None:
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"### {STEP}\n\n{text}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    api_factory: Callable[[str], Any] | None = None,
    config: HoldConfig = CONFIG,
) -> int:
    """`gate`: exit 0 lets the jobs start, 1 holds them. `release`: exit 0 also when a pull request failed to release or
    the pull requests could not be found (a warning names it, and the next event or the schedule tries again), 1 only
    when its own setup fails (no token, an event file that cannot be read).

    The release's runs carry the default branch's tip, the head of the release pull request, so a red run there would
    mark that pull request as failing wherever every check counts."""
    environ: Mapping[str, str] = os.environ if env is None else env
    factory: Callable[[str], Any] = GitHubApi if api_factory is None else api_factory
    parser = argparse.ArgumentParser(prog="review_hold.py")
    parser.add_argument("command", choices=("gate", "release"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "gate":
            event = pull_event(environ)
            passed, reason = gate(lambda: factory(_token(environ)), config, event)
            if passed:
                print(f"{STEP}: {reason} ({event.head[:12]})")
                return 0
            print(f"::error title={STEP}::{HELD}")
            _summary(environ, f"{HELD} (`{event.head}`); platform-review-hold starts this run again once it exists.")
            return 1
        payload = json.loads(Path(environ.get("GITHUB_EVENT_PATH", "")).read_text(encoding="utf-8"))
        result = release(
            factory(_token(environ)),
            config,
            event_name=environ.get("GITHUB_EVENT_NAME", ""),
            payload=_object(payload, "event payload"),
            repo=_repo(environ.get("GITHUB_REPOSITORY")),
            dry_run=args.dry_run,
        )
    except (HoldError, GuardError, OSError, ValueError) as exc:
        print(f"::error title={STEP}::{exc}")
        return 1
    for error in result["errors"]:
        print(f"::warning title={STEP}::{error}")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
