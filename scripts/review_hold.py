"""The heavy pull request CI of this repository starts only with the label `CI`, ready for review, or Review 1
(ADR-823, amending ADR-692).

The owner's rule of 2026-12-08: a draft without the label `CI` gets no heavy CI on a push; the heavy suites start when
the pull request carries the label `CI` or is ready for review, and an agent sets `CI` once the defect-free Review 1
comment of the head is posted. Light checks (`platform-static`: lint, format, types; `platform-web`: lint, types,
Vitest, build, ADR-854) run on every push; the heavy suites never start on a push to a branch (ADR-854). A run whose
trigger is not met starts no heavy job: its jobs are skipped, never started only to fail or to be cancelled. This
script brings that rule to the suites of `CONFIG.workflows` in two halves; the Review 1 comment is judged with the
guard's own function, `agent_cli.a38_review.first_review_on_head_at` (the guard's record `first_on_head_at`: the oldest
first-run comment of the pull request's author, counted by the guard, that names exactly the head - a first run counts
only with `defects` 0):

- **gate** (`python3 -P scripts/review_hold.py gate --output "$GITHUB_OUTPUT"`): the step `CI trigger` of the job
  `review 1` of every held workflow, run on `pull_request` from a checkout of the default branch (never the pull
  request's code) with the workflow's read-only token. It answers `released=true` when `CONFIG` of the default branch
  is off, while the release workflow is not active (then nothing would start a held run again), when the pull
  request carries the label `CI`, when it is ready for review (not a draft), and when the defect-free Review 1 comment
  of exactly the event's head exists - except for a release pull request (`develop` -> `staging` or `staging` ->
  `main` from this repository itself, ADR-758), which only the label starts (ADR-854: it must be ready to be merged, so
  ready is no request there); otherwise
  `released=false`, and the heavy jobs of the run are skipped. A fact it
  cannot read fails the step, and the deciding jobs fail with it. Without `--output` it answers with its exit code as
  before ADR-823 (0 starts the run, 1 holds it), for workflow files that still call it that way.
- **release** (`python3 -P scripts/review_hold.py release`): the release workflow (`platform-review-hold.yml`), which
  runs from the default branch with a token that may re-run workflows and set labels, on every review comment, when the
  label `CI` is set or a pull request becomes ready for review (the completion of the permissionless signal workflow
  `platform-ci-signal.yml`, `workflow_run`: GitHub restricts `pull_request_target` on public repositories), and twice
  an hour (the sweep). On a review comment whose Review 1 the guard counts for the current head it sets the label
  `CI`; once the pull request carries `CI`, is ready for review or has that comment, it re-runs the newest completed
  run of each held workflow for the current head whose step `review 1` did not run. A re-run keeps the `pull_request`
  event, its head, its read-only token and the privileges of the actor who started it, so a fork's code never runs
  with more, and a fork's run that GitHub holds for approval never ran a gate and is never re-run here. A release pull
  request with the label `CI` has its held runs re-run as well; the release automation opens it
  with the workflow token, which starts no run, so a held workflow without any run for its head is started by hand on
  its head branch (`workflow_dispatch`) while that branch's tip is still the head (ADR-854). The sweep also
  cancels the queued and running runs whose head no open pull request has any more (`cancel_stale`, ADR-817): a closed
  pull request's runs would otherwise still take runners of the organization.

`CONFIG` is the configuration: the copy of this file on the default branch is the one both halves run, so a pull
request cannot change it for itself. A new head is a new event, and the concurrency group of each workflow cancels the
runs of the older head (the owner's correction of 2026-12-08: superseded runs on GitHub are cancelled).

**Delegated to the platform CI** (ADR-817): for a pull request from this repository's own branches that is not a
release pull request (those are never delegated and run their suites here on request), and while the
release workflow is active (else nothing would release a held run, and every run starts as before), the gate reads
the commit statuses of the head (`platform_state`) before it looks at the label `CI`, ready for review or the Review 1
comment. When the newest `agent/ci` status of the head was created by an app `CONFIG.platform_ci` names (the bot
account of the app "agent CI", spec 16 section 18) - under the digest of the base's `.agent/ci.json`, and while no
other open pull request into another base has the same head (GitHub keeps statuses per commit, `platform_state`) - the
platform's CI controller checks this head in its own VMs, and its state alone decides:

- `success`: the platform's suites passed. The gate answers `DELEGATED` and writes `released=true` and
  `delegated=true`; the workflows skip their suites and their deciding jobs pass without running them.
- any other state (`pending`, `failure`, `error`): the gate answers `PLATFORM` naming the state and writes
  `released=false`, so the heavy jobs are skipped like those of any held run (also with the label `CI` or ready for
  review) and no required check of the head is green before the platform's suites passed. The release re-runs the held
  runs once the app's `agent/ci` of the head is `success` (on that status event, and in the sweep).

So the evidence of a delegated head stays the check runs of the gate, which only the default branch's code decides: a
status another account posts (a person with write access, a workflow) never delegates and never releases, and the
newest status of the context counts, so posting one after the app's takes the delegation away. Every fork's head is
decided by its trigger and tested on GitHub as before, whatever statuses it carries, because the gate delegates only
heads of this repository's own branches (the controller does serve a pull request a session opened from its account's
fork, spec 16 D-12); so is a head without the app's status (one a person opened directly on GitHub) and every head
while `CONFIG.platform_ci` is empty. A delegated head takes a few short GitHub jobs per run instead of up to 27
(ADR-552).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
import urllib.parse
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_cli.a38_guard import GitHubApi
from agent_cli.a38_review import (
    ReviewError,
    _head_committed_at,
    first_review_on_head_at,
    parse_review_block,
    review_rules_bound,
)
from agent_cli.readme_only import pull_is_markdown_only

STEP = "review 1"
"""The name of the step that runs only in a released run; the release looks for it in the jobs of a run."""
LABEL = "CI"
"""The label that starts the heavy CI of a pull request (GitHub compares label names without case)."""
HELD = "no label CI, a draft, and no defect-free Review 1 comment of this head"
RELEASED = "the defect-free Review 1 comment of this head exists"
LABELLED = "the pull request carries the label CI"
READY = "the pull request is ready for review"
OFF = "the default branch holds no pull request CI"
RELEASE_HELD = "a release pull request without the label CI"
NO_RELEASE = "the release workflow is not active, so nothing would start a held run again"
DELEGATED = "the platform CI passed this head (agent/ci success); its suites do not run here"
PLATFORM = "the platform CI checks this head and has not passed it yet (agent/ci {state})"
PLATFORM_CONTEXT = "agent/ci"
"""The aggregate commit status of the platform's CI controller (`agent_runner.ci.aggregate.CONTEXT`)."""
DEFINITION = ".agent/ci.json"
"""The checks the controller runs, read on the pull request's base (`agent_runner.ci.definition.PATH`)."""
_STAMP = re.compile(r"\[([0-9a-f]{12})\] ")
"""The digest in front of a status description of the controller (`agent_runner.ci.definition.STAMP`)."""
MAX_ATTEMPTS = 3
"""A run is re-run by the release while its attempt is below this; a gate that keeps failing stays failed."""
LIST_RUNS = 100
"""One page of workflow runs: the runs of one head, the newest completed runs of one held workflow for the sweep, or one
page of the queued and running ones for the stale-run sweep."""
STALE_PAGES = 10
"""The stale-run sweep reads at most this many pages of each state (1000 runs): GitHub lists the newest runs first, and
the runs of closed pull requests are the oldest of a backlog, so they sit on its last pages."""
SWEEP_READS = 60
"""The sweep reads at most this many job lists, comment lists and commit facts (one read each) to confirm a held run and
its trigger."""
SWEEP_PULLS = 20
"""The sweep releases at most this many pull requests, each with a confirmed held run (about ten reads each)."""
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_STALE_STATUSES = ("queued", "in_progress")
_PLATFORM_READS = 3
"""The reads of one `platform_state` (the head's statuses, the pull requests of the head, the base's definition)."""
_HELD_STEP = frozenset({"cancelled", "failure", "skipped"})
"""How the step `review 1` of a held pull request run ends: skipped when the trigger was not met or the gate could not
decide (ADR-823), failed or cancelled under the gate before ADR-823."""


class HoldError(Exception):
    """A fact the hold needs could not be read or is malformed; the gate then fails, the release re-runs nothing."""


@dataclass(frozen=True)
class HoldConfig:
    """Which workflows wait for their trigger, the workflow that releases them, and the release pull requests (ADR-655
    section 4), which are never delegated and wait only for the label `CI`, never for ready for review or a Review 1
    (ADR-854): `release_pairs` names each as (base, head) of this repository's own branches.
    `platform_ci` names the bot accounts (`<slug>[bot]`) of the app "agent CI" whose `agent/ci` status on a head
    delegates its suites to the platform CI (ADR-817); empty: nothing is delegated."""

    enabled: bool
    workflows: tuple[str, ...]
    release_workflow: str
    release_pairs: tuple[tuple[str, str], ...]
    signal_workflow: str = ".github/workflows/platform-ci-signal.yml"
    """The permissionless workflow whose completion signals the label `CI` or ready for review (ADR-823)."""
    platform_ci: tuple[str, ...] = ()
    event_workflow: str = ""
    """The pull request event signal of the guard (`a38-pr-event.yml`): the sweep cancels its stale runs too."""
    former_workflows: tuple[str, ...] = ()
    """Workflows that were held and no longer are (ADR-854: `platform-web.yml`): a head pushed before still has a held
    run of them, which the release and the sweep re-run like the runs of `workflows` once the trigger is met. They are
    never started by hand. Remove an entry once no open pull request has such a head."""


CONFIG = HoldConfig(
    enabled=True,
    # platform-static (lint, format, types, ADR-823) and platform-web (lint, types, Vitest, build, ADR-854) are light
    # checks and run on every push
    workflows=(
        ".github/workflows/test.yml",
        ".github/workflows/platform-runner.yml",
    ),
    release_workflow=".github/workflows/platform-review-hold.yml",
    # develop -> staging -> main (ADR-758): each commit of both was reviewed in its own pull request to develop; they
    # are never delegated and start their suites only with the label CI (ADR-854)
    release_pairs=(("staging", "develop"), ("main", "staging")),
    event_workflow=".github/workflows/a38-pr-event.yml",
    # held until ADR-854: the held runs of heads pushed before it are still re-run
    former_workflows=(".github/workflows/platform-web.yml",),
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


def labelled(pull: Mapping[str, Any]) -> bool:
    """Whether the pull request carries the label `CI` (any case, as GitHub compares label names)."""
    labels = pull.get("labels")
    if not isinstance(labels, list):
        return False
    return any(
        isinstance(item, Mapping) and isinstance(item.get("name"), str) and item["name"].casefold() == LABEL.casefold()
        for item in labels
    )


def triggered(pull: Mapping[str, Any]) -> str:
    """Why the pull request's heavy CI may start without a Review 1 comment: the label `CI` or ready for review; ""
    for a draft without the label. Only `draft` false is ready: a pull request that does not say is a draft."""
    if labelled(pull):
        return LABELLED
    if pull.get("draft") is False:
        return READY
    return ""


def _pull(api: Any, repo: str, number: int) -> Mapping[str, Any]:
    status, data, _headers = api.request("GET", f"/repos/{repo}/pulls/{number}")
    if status != 200 or not isinstance(data, Mapping):
        raise HoldError("pull request unavailable")
    return data


def _facts(pull: Mapping[str, Any]) -> tuple[str, str, int]:
    """Head SHA, base SHA and author ID of the pull request, as the guard's `_pull_facts` reads them."""
    head = pull.get("head")
    base = pull.get("base")
    user = pull.get("user")
    head_sha = head.get("sha") if isinstance(head, Mapping) else None
    base_sha = base.get("sha") if isinstance(base, Mapping) else None
    author = user.get("id") if isinstance(user, Mapping) else None
    if not isinstance(head_sha, str) or _SHA_RE.fullmatch(head_sha) is None:
        raise HoldError("pull request unavailable")
    if not isinstance(base_sha, str) or _SHA_RE.fullmatch(base_sha) is None:
        raise HoldError("pull request unavailable")
    if type(author) is not int or author < 1:
        raise HoldError("pull request unavailable")
    return head_sha, base_sha, author


def review_1_at(api: Any, *, repo: str, number: int, head: str, pull: Mapping[str, Any] | None = None) -> str:
    """`created_at` of the defect-free Review 1 comment of exactly `head` as the guard records it, "" when it has none.

    Only the pull request's current head can have one: a head the pull request has moved past answers "". The guard's
    own `first_review_on_head_at` judges the comments, with the facts the guard reads for it. `pull` is the pull
    request when the caller has read it already."""
    current, base_sha, author_id = _facts(_pull(api, repo, number) if pull is None else pull)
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
    """Whether the heavy jobs of `event` may start, and why (module docstring). `api` makes the client only when
    needed."""
    if not config.enabled:
        return True, OFF
    # a release pull request (ADR-758) is never delegated and has no Review 1: only the label `CI` starts its suites
    # (ADR-854; each of its commits was tested on request in its own pull request)
    release_pull = event.head_repo == event.repo and (event.base_ref, event.head_ref) in config.release_pairs
    client = api()
    if not release_active(client, event.repo, config):
        return True, NO_RELEASE  # nothing would release a held run: also a delegated head runs its suites here
    # a head the platform CI checks is decided by its `agent/ci` alone, before the label, ready and Review 1 (ADR-817)
    own = event.head_repo == event.repo and not release_pull
    decided = _delegation(client, config, event) if config.platform_ci and own else None
    if decided is not None:
        return decided
    pull = _pull(client, event.repo, event.number)
    if release_pull:
        # ready is no request here: a release pull request must be ready to be merged, and it stays open across many
        # heads of its head branch; only the label asks for its suites (ADR-854)
        return (True, LABELLED) if labelled(pull) else (False, RELEASE_HELD)
    # the label and ready need no comment read; only a draft without the label looks for its Review 1
    reason = triggered(pull) or (
        RELEASED if review_1_at(client, repo=event.repo, number=event.number, head=event.head, pull=pull) else ""
    )
    return (True, reason) if reason else (False, HELD)


def _delegation(client: Any, config: HoldConfig, event: PullEvent) -> tuple[bool, str] | None:
    """The gate's answer for a head the platform CI checks (module docstring), None for any other head."""
    state = platform_state(
        client, event.repo, event.head, config.platform_ci, number=event.number, base_ref=event.base_ref
    )
    if state is None:
        return None
    return (True, DELEGATED) if state == "success" else (False, PLATFORM.format(state=state))


def platform_state(api: Any, repo: str, head: str, apps: Sequence[str], *, number: int, base_ref: str) -> str | None:
    """The state of the platform CI's check of pull request `number` (into `base_ref`) on `head`, None when the platform
    does not check it (module docstring, "Delegated to the platform CI").

    GitHub keeps commit statuses per commit, not per pull request, so the newest `agent/ci` of `head` counts only when
    the bot account of an app of `apps` created it (a status another account posted later takes the delegation away),
    when no other open pull request into another base has the same head (its checks would post on the same commit; such
    a head is tested on GitHub), and under the digest the controller stamps for the definition it checked
    (`definition.stamped`): `.agent/ci.json` on `base_ref` now. A status under another digest - the base changed its
    definition, and the controller has not posted under the new one yet - answers `superseded`, which holds the run.
    A state that is not text counts as `unknown`, never as `success`."""
    newest: Mapping[str, Any] | None = None
    for item in api.paginate(f"/repos/{repo}/commits/{head}/statuses"):
        status = _object(item, "commit status")
        if status.get("context") == PLATFORM_CONTEXT:
            newest = status
            break
    if newest is None:
        return None
    creator = newest.get("creator")
    login = creator.get("login") if isinstance(creator, Mapping) else None
    kind = creator.get("type") if isinstance(creator, Mapping) else None
    if kind != "Bot" or not isinstance(login, str) or login not in apps:
        return None
    if _shared_head(api, repo, number, head, base_ref):
        return None
    digest = _definition_digest(api, repo, base_ref)
    if digest is None:
        return None  # the base defines no checks: the controller checks nothing of this pull request
    description = newest.get("description")
    found = _STAMP.match(description) if isinstance(description, str) else None
    if found is None or found.group(1) != digest:
        return "superseded"
    state = newest.get("state")
    return state if isinstance(state, str) else "unknown"


def _shared_head(api: Any, repo: str, number: int, head: str, base_ref: str) -> bool:
    """Whether another open pull request into another base has `head` as its head (`GET
    /repos/{repo}/commits/{head}/pulls`): the platform's statuses of both land on the one commit."""
    for item in api.paginate(f"/repos/{repo}/commits/{head}/pulls"):
        pull = _object(item, "pull request of the head")
        if pull.get("number") == number or pull.get("state") != "open":
            continue
        base = _object(pull.get("base"), "pull request base").get("ref")
        head_sha = _object(pull.get("head"), "pull request head").get("sha")
        if head_sha == head and base != base_ref:
            return True
    return False


def _definition_digest(api: Any, repo: str, ref: str) -> str | None:
    """The digest the controller stamps (`agent_runner.ci.definition.version_of`: the first 12 hex digits of the
    SHA-256) of `.agent/ci.json` on `ref`, None when `ref` has no such file."""
    status, data, _headers = api.request(
        "GET", f"/repos/{repo}/contents/{DEFINITION}?ref={urllib.parse.quote(ref, safe='')}"
    )
    if status == 404:
        return None
    content = data.get("content") if isinstance(data, Mapping) else None
    if status != 200 or not isinstance(content, str) or data.get("encoding") != "base64":
        raise HoldError(f"{DEFINITION} on {ref} unreadable (HTTP {status})")
    try:
        raw = base64.b64decode(content, validate=False)
    except binascii.Error as exc:
        raise HoldError(f"{DEFINITION} on {ref} unreadable ({exc})") from exc
    return hashlib.sha256(raw).hexdigest()[:12]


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
    return _run_page(api, repo, query)[0]


def _run_page(api: Any, repo: str, query: str) -> tuple[list[Mapping[str, Any]], object]:
    """One page of workflow runs and the list's `total_count`."""
    data = _object(api.get_json(f"/repos/{repo}/actions/runs?{query}&per_page={LIST_RUNS}"), "workflow run list")
    return [_object(run, "workflow run") for run in _list(data.get("workflow_runs"), "workflow runs")], data.get(
        "total_count"
    )


def _all_runs(api: Any, repo: str, query: str) -> list[Mapping[str, Any]]:
    """The runs of `query` page by page, up to `STALE_PAGES` pages: until a page is short or `total_count` is reached.
    A run that ends between two reads moves the later ones a place up, so one of them can be missed; the next sweep
    finds it."""
    runs: list[Mapping[str, Any]] = []
    for page in range(1, STALE_PAGES + 1):
        batch, total = _run_page(api, repo, query if page == 1 else f"{query}&page={page}")
        runs.extend(batch)
        if len(batch) < LIST_RUNS or (type(total) is int and len(runs) >= total):
            break
    return runs


def _held(api: Any, repo: str, run_id: int) -> bool:
    """Whether the latest attempt of the run has a job whose step `review 1` was skipped, failed or was cancelled."""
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
    did not run and whose attempt is below `MAX_ATTEMPTS`."""
    runs = [
        run
        for run in _runs(api, repo, f"head_sha={sha}&event=pull_request")
        if run.get("head_sha") == sha
        and _object(run.get("head_repository"), "run head repository").get("full_name") == head_repo
    ]
    held: list[tuple[int, int]] = []
    for path in (*config.workflows, *config.former_workflows):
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


def _set_label(api: Any, repo: str, number: int, dry_run: bool) -> list[str]:
    """Set the label `CI` on the pull request (GitHub creates the label when the repository has none)."""
    if dry_run:
        return [f"dry-run:label:{LABEL}"]
    status, _data, _headers = api.request("POST", f"/repos/{repo}/issues/{number}/labels", body={"labels": [LABEL]})
    if status != 200:
        raise HoldError(f"label {LABEL} answered HTTP {status}")
    return [f"label:{LABEL}"]


def release_pull(
    api: Any, config: HoldConfig, *, repo: str, number: int, dry_run: bool = False, review: bool = False
) -> list[str]:
    """Release the held runs of the current head of pull request `number` once its trigger is met.

    The trigger is the label `CI`, ready for review, or the defect-free Review 1 comment of the current head; that
    comment also sets the label. The comment is checked only when the label and ready do not release already and there
    is a held run, or `review` asks for it (the event is a review comment): a reviewed head whose suites ran stays
    among the runs the sweep reads, and costs then a few reads instead of the guard's whole check of the comment."""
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
    base_ref = _object(pull.get("base"), "pull request base").get("ref")
    if head_repo == repo and (base_ref, head.get("ref")) in config.release_pairs:
        return _release_pull_request(api, config, repo=repo, pull=pull, sha=sha, dry_run=dry_run)
    held = _held_runs(api, config, repo=repo, sha=sha, head_repo=head_repo)
    # a head the platform CI checks is released by the app's `agent/ci` success alone, as its gate decides (ADR-817):
    # while that status is not `success` nothing is re-run, so no attempt is spent on a run its gate would hold again
    state = (
        platform_state(api, repo, sha, config.platform_ci, number=number, base_ref=str(base_ref))
        if held and config.platform_ci and head_repo == repo
        else None
    )
    released = bool(triggered(pull)) if state is None else state == "success"
    writes: list[str] = []
    wanted = not labelled(pull) and (review or (held and not released and state is None))
    if wanted and review_1_at(api, repo=repo, number=number, head=sha, pull=pull):
        writes.extend(_set_label(api, repo, number, dry_run))
        released = released or state is None
    if not held or not released:
        return writes
    return writes + _rerun(api, repo, held, dry_run)


def _rerun(api: Any, repo: str, held: Sequence[tuple[int, int]], dry_run: bool) -> list[str]:
    """Re-run the held runs `(id, attempt)`; one another release started already is no error."""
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


def _has_run(api: Any, repo: str, path: str, sha: str) -> bool:
    """Whether the workflow `path` has any run, of any event, for the commit `sha`: GitHub's count of that workflow's
    runs for the commit (one read), so the runs of other workflows on the same commit - the default branch's tip
    carries every comment, schedule and status run - never hide one."""
    name = path.rsplit("/", 1)[-1]
    data = _object(api.get_json(f"/repos/{repo}/actions/workflows/{name}/runs?head_sha={sha}&per_page=1"), "run list")
    total = data.get("total_count")
    if type(total) is not int:
        raise HoldError(f"the run count of {name} is unreadable")
    return total > 0


def _release_pull_request(
    api: Any, config: HoldConfig, *, repo: str, pull: Mapping[str, Any], sha: str, dry_run: bool
) -> list[str]:
    """A release pull request (ADR-758) whose label `CI` is set (ADR-854; ready for review is no request for it): never
    a Review 1 and never the platform CI. Its held runs are re-run. The release automation opens it with the workflow
    token, which starts no run, so a held workflow without any run for the head - of any event, also a manual one - is
    started by hand on the head branch (`workflow_dispatch`), and only while that branch's tip is still the head: a
    manual run tests the tip, and its check runs land on the head."""
    if not labelled(pull):
        return []
    head_ref = _object(pull.get("head"), "pull request head").get("ref")
    writes = _rerun(api, repo, _held_runs(api, config, repo=repo, sha=sha, head_repo=repo), dry_run)
    missing = [path for path in config.workflows if not _has_run(api, repo, path, sha)]
    if not missing:
        return writes
    ref = _object(api.get_json(f"/repos/{repo}/git/ref/heads/{head_ref}"), "head branch")
    if _object(ref.get("object"), "head branch object").get("sha") != sha:
        return writes  # the branch moved on: its new head gets a pull request event of its own
    for path in missing:
        name = path.rsplit("/", 1)[-1]
        if dry_run:
            writes.append(f"dry-run:dispatch:{name}")
            continue
        status, _data, _headers = api.request(
            "POST", f"/repos/{repo}/actions/workflows/{name}/dispatches", body={"ref": head_ref}
        )
        if status != 204:
            raise HoldError(f"manual run of {name} on {head_ref} answered HTTP {status}")
        writes.append(f"dispatch:{name}")
    return writes


def _restarted(api: Any, repo: str, run_id: int, attempt: int) -> bool:
    """Whether another release already started the run again: a review comment and the schedule can release the same
    head at once, and GitHub refuses the second re-run of a run that is no longer completed."""
    run = _object(api.get_json(f"/repos/{repo}/actions/runs/{run_id}"), "workflow run")
    newer = run.get("run_attempt")
    return run.get("status") != "completed" or (type(newer) is int and newer > attempt)


def stale_runs(api: Any, config: HoldConfig, repo: str) -> list[int]:
    """Queued and running `pull_request` runs of the held workflows and of `config.event_workflow` whose head is the
    head of no open pull request (ADR-817): a closed or merged pull request's runs, which no newer push of the same
    pull request cancels through the workflow's concurrency group. On 2026-12-08 19 of 58 queued runs belonged to two
    closed pull requests and had waited 23 hours for one of the organization's 20 runners. A fork's run counts by its
    head SHA as well; a run of an open pull request's current head is never touched: the runs are listed before the
    open pull requests, so a push between the two reads finds its new head among the open ones, and a list with an
    entry it cannot read cancels nothing. Each state is read page by page (`_all_runs`, at most `STALE_PAGES` pages):
    the stale runs are the oldest of a backlog and sit on its last pages."""
    paths = {*config.workflows, *((config.event_workflow,) if config.event_workflow else ())}
    listed = [
        run
        for status in _STALE_STATUSES
        for run in _all_runs(api, repo, f"event=pull_request&status={status}")
        if run.get("path") in paths
    ]
    heads = {pull.sha for pull in _open_pulls(api, repo, strict=True)}
    # a run whose head or ID cannot be read is left alone: it could be an open pull request's current head
    return sorted(
        {
            run["id"]
            for run in listed
            if isinstance(run.get("head_sha"), str) and run["head_sha"] not in heads and type(run.get("id")) is int
        }
    )


def cancel_stale(api: Any, config: HoldConfig, repo: str, *, dry_run: bool = False) -> list[str]:
    """Cancel the runs of `stale_runs`; one that ended meanwhile (`409`) is no error."""
    writes: list[str] = []
    for run_id in stale_runs(api, config, repo):
        if dry_run:
            writes.append(f"dry-run:cancel:{run_id}")
            continue
        status, _data, _headers = api.request("POST", f"/repos/{repo}/actions/runs/{run_id}/cancel")
        if status in (202, 409):
            writes.append(f"cancel:{run_id}" if status == 202 else f"cancel:{run_id}:ended")
        else:
            raise HoldError(f"cancel of workflow run {run_id} answered HTTP {status}")
    return writes


@dataclass(frozen=True)
class OpenPull:
    """An open pull request as the sweep reads it."""

    sha: str
    number: int
    author: int
    own: bool
    """Its head is a branch of this repository (no fork)."""
    base: str = ""
    """Its base branch ("" when GitHub names none)."""
    triggered: bool = False
    """It carries the label `CI` or is ready for review (`triggered`); a release pull request only with the label
    (ADR-854)."""
    release: bool = False
    """It is a release pull request of `HoldConfig.release_pairs` (ADR-758): never delegated, no Review 1 (ADR-854)."""


def _open_pulls(
    api: Any, repo: str, *, strict: bool = False, release_pairs: Sequence[tuple[str, str]] = ()
) -> list[OpenPull]:
    """Every open pull request; one whose head, number or author cannot be read is left out, or with `strict` (a write
    depends on the list being complete) ends the read with `HoldError`."""
    found: list[OpenPull] = []
    for item in api.paginate(f"/repos/{repo}/pulls?state=open"):
        pull = _object(item, "pull request")
        head = _object(pull.get("head"), "pull request head")
        sha, number, user, source = head.get("sha"), pull.get("number"), pull.get("user"), head.get("repo")
        author = user.get("id") if isinstance(user, Mapping) else None
        if isinstance(sha, str) and type(number) is int and type(author) is int:
            own = isinstance(source, Mapping) and source.get("full_name") == repo
            base = pull.get("base")
            ref = base.get("ref") if isinstance(base, Mapping) else None
            base_ref = ref if isinstance(ref, str) else ""
            release = own and (base_ref, head.get("ref")) in release_pairs
            met = labelled(pull) if release else bool(triggered(pull))
            found.append(OpenPull(sha, number, author, own, base_ref, met, release))
        elif strict:
            raise HoldError("an open pull request is unreadable")
    return found


def _status_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    """A commit status (ADR-817): the platform CI's `agent/ci` became `success` - the open pull requests whose head is
    that commit. Who posted it is checked by the release of each (`platform_state`), never taken from the event."""
    sha = payload.get("sha")
    if payload.get("context") != PLATFORM_CONTEXT or payload.get("state") != "success" or not isinstance(sha, str):
        return []
    return sorted(pull.number for pull in _open_pulls(api, repo) if pull.sha == sha)


def _completed_runs(api: Any, repo: str, path: str) -> list[Mapping[str, Any]]:
    """The newest completed `pull_request` runs of one held workflow: one page per workflow, so the runs of other
    workflows never push a held run out of the sweep's window."""
    name = path.rsplit("/", 1)[-1]
    query = f"event=pull_request&status=completed&per_page={LIST_RUNS}"
    data = _object(api.get_json(f"/repos/{repo}/actions/workflows/{name}/runs?{query}"), "workflow run list")
    return [_object(run, "workflow run") for run in _list(data.get("workflow_runs"), "workflow runs")]


def _newest_runs(api: Any, config: HoldConfig, repo: str, heads: Mapping[str, object]) -> dict[str, list[Any]]:
    """Head SHA -> the newest completed run of each held workflow for that head, newest first."""
    newest: dict[tuple[str, str], Mapping[str, Any]] = {}
    for path in (*config.workflows, *config.former_workflows):
        for run in _completed_runs(api, repo, path):
            sha = run.get("head_sha")
            if isinstance(sha, str) and sha in heads:
                key = (sha, path)
                if key not in newest or _run_key(run) > _run_key(newest[key]):
                    newest[key] = run
    by_head: dict[str, list[Any]] = {}
    for (sha, _path), run in newest.items():
        by_head.setdefault(sha, []).append(run)
    return {sha: sorted(runs, key=_run_key, reverse=True) for sha, runs in by_head.items()}


@dataclass
class _Budget:
    """The reads the sweep may still spend on job lists, comment lists and commit facts (`SWEEP_READS`)."""

    left: int

    def take(self, count: int = 1) -> bool:
        if self.left < count:
            return False
        self.left -= count
        return True


def _any_held(api: Any, repo: str, runs: Sequence[Mapping[str, Any]], budget: _Budget) -> bool:
    """Whether one of the runs, below `MAX_ATTEMPTS`, is held; a job list that cannot be read counts as held, so the
    release names the error."""
    for run in runs:
        run_id, attempt = run.get("id"), run.get("run_attempt")
        if type(run_id) is not int or type(attempt) is not int or attempt >= MAX_ATTEMPTS:
            continue
        if not budget.take():
            return False
        try:
            if _held(api, repo, run_id):
                return True
        except (HoldError, GuardError):
            return True
    return False


def sweep_numbers(api: Any, config: HoldConfig, repo: str) -> list[int]:
    """Open pull requests whose current head has a confirmed held run and whose trigger may be met.

    For each open pull request the newest completed run of each held workflow for its current head is taken from one
    page of each held workflow's completed runs. A pull request is named only when one of those runs is held (`_held`,
    one read each, below `MAX_ATTEMPTS`) and its trigger may be met. For a head the platform CI checks (ADR-817: this
    repository's own branch while `CONFIG.platform_ci` names an app) that is the app's `agent/ci` `success` alone
    (`platform_state`, `_PLATFORM_READS` reads), a missed status event; for every other head the label `CI` or ready
    for review (from the list, no read), or a comment of the author that may be its Review 1 (`_candidate`, one read).
    Pull requests with the newest runs come first; the reads are bounded by `SWEEP_READS` and the names by
    `SWEEP_PULLS`, so a pull request whose runs are all released never takes a place: every read shares the
    repository's hourly token quota with the guard. A read that fails names the pull request, so its release names the
    error. A release pull request with the label `CI` of which a held workflow never ran on the head is named as well
    (`_unstarted_releases`, ADR-854), so a start by hand that failed is tried again; it is checked first, so the held
    drafts never spend its reads."""
    heads = {pull.sha: pull for pull in _open_pulls(api, repo, release_pairs=config.release_pairs)}
    by_head = _newest_runs(api, config, repo, heads)
    budget = _Budget(SWEEP_READS)
    numbers = _unstarted_releases(api, config, repo, list(heads.values()), budget=budget, room=SWEEP_PULLS)
    for sha in sorted(by_head, key=lambda head: _run_key(by_head[head][0]), reverse=True):
        if len(numbers) >= SWEEP_PULLS or budget.left <= 0:
            break
        pull = heads[sha]
        if not _any_held(api, repo, by_head[sha], budget):
            continue
        if config.platform_ci and pull.own and not pull.release:
            if not budget.take(_PLATFORM_READS):
                break
            try:
                state = platform_state(api, repo, sha, config.platform_ci, number=pull.number, base_ref=pull.base)
            except (HoldError, GuardError):
                numbers.append(pull.number)  # unreadable now: its release names the error, the next sweep tries again
                continue
            if state is not None:
                if state == "success":
                    numbers.append(pull.number)
                continue
        # a release pull request has no Review 1: only the label starts it (ADR-854)
        if pull.triggered or pull.release:
            numbers.extend([pull.number] if pull.triggered else [])
            continue
        if not budget.take():
            break
        try:
            comments = api.paginate(f"/repos/{repo}/issues/{pull.number}/comments")
        except GuardError:
            numbers.append(pull.number)  # unreadable now: its release names the error, the next sweep tries again
            continue
        if any(_candidate(item, sha, pull.author) for item in comments):
            numbers.append(pull.number)
    return sorted(set(numbers))


def _unstarted_releases(
    api: Any, config: HoldConfig, repo: str, pulls: Sequence[OpenPull], *, budget: _Budget, room: int
) -> list[int]:
    """Release pull requests with the label `CI` of which a held workflow has no run at all for the head (ADR-854): its
    start by hand failed, or its signal was lost; their release starts them again. One count read per workflow from the
    sweep's budget; a count it cannot read names the pull request, so its release names the error."""
    found: list[int] = []
    for pull in pulls:
        if len(found) >= room:
            break
        if not (pull.release and pull.triggered):
            continue
        for path in config.workflows:
            if not budget.take():
                return found
            try:
                started = _has_run(api, repo, path, pull.sha)
            except (HoldError, GuardError):
                started = False
            if not started:
                found.append(pull.number)
                break
    return found


def _comment_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    issue = _object(payload.get("issue"), "issue")
    number = issue.get("number")
    return [number] if "pull_request" in issue and type(number) is int else []


def _signal_numbers(api: Any, config: HoldConfig, payload: Mapping[str, Any], repo: str) -> list[int]:
    """`workflow_run`: the open pull requests whose head is the head of a successful run of the signal workflow (the
    label `CI` set or ready for review). Only the run's head SHA and head repository are taken from the event; the pull
    requests come from the API, never from the run's own pull request links (empty for a fork)."""
    run = _object(payload.get("workflow_run"), "workflow run")
    path = str(run.get("path") or "").split("@", 1)[0]
    if path != config.signal_workflow or run.get("conclusion") != "success" or run.get("event") != "pull_request":
        return []
    sha = run.get("head_sha")
    head_repo = _object(run.get("head_repository"), "run head repository").get("full_name")
    if not isinstance(sha, str) or _SHA_RE.fullmatch(sha) is None or not isinstance(head_repo, str):
        return []
    numbers: list[int] = []
    for item in api.paginate(f"/repos/{repo}/pulls?state=open"):
        pull = _object(item, "pull request")
        head = _object(pull.get("head"), "pull request head")
        where = head.get("repo")
        number = pull.get("number")
        if (
            head.get("sha") == sha
            and isinstance(where, Mapping)
            and where.get("full_name") == head_repo
            and type(number) is int
        ):
            numbers.append(number)
    return sorted(numbers)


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
    "workflow_run": _signal_numbers,
    "workflow_dispatch": _dispatch_numbers,
    "schedule": _schedule_numbers,
    "status": _status_numbers,
}


def event_numbers(api: Any, config: HoldConfig, *, event_name: str, payload: Mapping[str, Any], repo: str) -> list[int]:
    """The pull requests an event of the release workflow may release; never from the event's own pull request links."""
    numbers = _EVENTS.get(event_name)
    return [] if numbers is None else numbers(api, config, payload, repo)


def release(
    api: Any, config: HoldConfig, *, event_name: str, payload: Mapping[str, Any], repo: str, dry_run: bool = False
) -> dict[str, Any]:
    """Release every pull request the event names; one that fails does not stop the others, and a failure to find them
    is an error of the result as well, never an exception (main turns errors into warnings). A review comment also
    sets the label `CI` once the guard counts its Review 1 for the current head."""
    writes: list[str] = []
    errors: list[str] = []
    if not config.enabled:
        return {"ok": True, "writes": writes, "errors": errors, "reason": OFF}
    try:
        numbers = event_numbers(api, config, event_name=event_name, payload=payload, repo=repo)
    except (HoldError, GuardError) as exc:
        return {"ok": False, "writes": writes, "errors": [f"{event_name}: {exc}"]}
    review = event_name == "issue_comment"
    for number in numbers:
        try:
            writes.extend(release_pull(api, config, repo=repo, number=number, dry_run=dry_run, review=review))
        except (HoldError, GuardError) as exc:
            errors.append(f"#{number}: {exc}")
    inputs = payload.get("inputs")
    every_open = isinstance(inputs, Mapping) and inputs.get("all_open") in (True, "true")
    if event_name == "schedule" or (event_name == "workflow_dispatch" and every_open):
        try:
            writes.extend(cancel_stale(api, config, repo, dry_run=dry_run))
        except (HoldError, GuardError) as exc:
            errors.append(f"stale runs: {exc}")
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
            handle.write(f"### CI trigger\n\n{text}\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    api_factory: Callable[[str], Any] | None = None,
    config: HoldConfig = CONFIG,
) -> int:
    """`gate --output FILE`: writes `released=true` or `released=false` to FILE (`$GITHUB_OUTPUT`) and exits 0; exit 1
    when it cannot decide. `gate` without `--output`: exit 0 lets the jobs start, 1 holds them (before ADR-823).
    `release`: exit 0 also when a pull request failed to release or the pull requests could not be found (a warning
    names it, and the next event or the schedule tries again), 1 only when its own setup fails (no token, an event file
    that cannot be read).

    The release's runs carry the default branch's tip, the head of the release pull request, so a red run there would
    mark that pull request as failing wherever every check counts."""
    environ: Mapping[str, str] = os.environ if env is None else env
    factory: Callable[[str], Any] = GitHubApi if api_factory is None else api_factory
    parser = argparse.ArgumentParser(prog="review_hold.py")
    parser.add_argument("command", choices=("gate", "release"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)
    try:
        if args.command == "gate":
            event = pull_event(environ)
            passed, reason = gate(lambda: factory(_token(environ)), config, event)
            if args.output:
                delegated = reason == DELEGATED
                with open(args.output, "a", encoding="utf-8") as handle:
                    handle.write(f"released={'true' if passed else 'false'}\n")
                    if delegated:
                        handle.write("delegated=true\n")  # the suites ran on the platform CI (ADR-817)
                print(f"CI trigger: {reason} ({event.head[:12]}): heavy CI {'starts' if passed else 'held'}")
                if delegated:
                    _summary(environ, f"{DELEGATED} (`{event.head}`): the suites are skipped, the checks pass.")
                elif not passed and reason == HELD:
                    _summary(
                        environ,
                        f"{HELD} (`{event.head}`): the heavy jobs are skipped. Set the label `{LABEL}`, mark the pull "
                        "request ready for review, or post the defect-free Review 1 comment; platform-review-hold "
                        "then starts this run again.",
                    )
                elif not passed and reason == RELEASE_HELD:
                    _summary(
                        environ,
                        f"{RELEASE_HELD} (`{event.head}`): the heavy jobs are skipped. Set the label `{LABEL}`; "
                        "platform-review-hold then starts this run again (ADR-854).",
                    )
                elif not passed:
                    _summary(
                        environ,
                        f"{reason} (`{event.head}`): the heavy jobs are skipped; platform-review-hold starts this run "
                        "again once the platform CI passed this head.",
                    )
                return 0
            if passed:
                # the gate before ADR-823's output: a delegated head runs its suites here, as it writes no `delegated`
                print(f"{STEP}: {reason} ({event.head[:12]})")
                return 0
            print(f"::error title={STEP}::{reason}")
            _summary(environ, f"{reason} (`{event.head}`); platform-review-hold starts this run again once it may run.")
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
