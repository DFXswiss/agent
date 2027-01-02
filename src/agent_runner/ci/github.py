"""The controller's calls at GitHub with the GitHub App "DFX Agent" (decision D-4 as changed on 2026-11-30, spec 16
section 18.4). No GitHub Actions: GitHub only keeps the code and the pull requests.

The app key stays in the controller's account: `app_jwt` (`agent_runner.github.app`, shared with the company identity
of ADR-681) signs a short app JWT (RS256, `iat` 60 s back for clock skew, `exp` 9 minutes ahead, `iss` the app's
client ID) and `AppGitHub` exchanges it for an installation token of the repository's installation (`app.mint`, `POST
/app/installations/{id}/access_tokens`), kept until 5 minutes before it expires. The JWT and the tokens are never
written anywhere and never leave the controller.

- `app`: `GET /app` with the app JWT -> the app's slug (`app_slug`), which the controller names to the runner for
  the merge gate;
- `open_pulls`: one GraphQL query per hundred open pull requests (`open_pulls_query`, `query CiOpenPulls`, on the
  `graphql` budget; ADR-1052 section 5), else `GET /repos/{repo}/pulls?state=open` -> `Pull(number, head_sha,
  base_ref, draft, created_at, head_ref, same_repository, title, labels, pull_id)`; `pull_id` is GitHub's immutable
  ID of the pull request (REST `id`, GraphQL `fullDatabaseId`), which the runner compares with the ID its creation
  recorded (`area.Area.pull`); `same_repository` compares GitHub's
  numeric repository IDs of head and base (a release rule serves no fork, `repos.Repository.release`); `title` and
  the label names order the checks that wait for room (`controller.priority_of`, ADR-817), `draft` and the label
  `ci` decide whether light checks start (`controller.light_allowed`, ADR-889);
- `definition`: `GET /repos/{repo}/contents/.agent/ci.json?ref=<ref>` -> the file's bytes, None when it is missing
  (`read_definition`; the controller asks for the base branch of the pull request);
- `archive`: `GET /repos/{repo}/tarball/<sha>` (one redirect to codeload, without the token) into a file of the spool
  (mode 0640), at most `ARCHIVE_MAX` bytes;
- `archive_url` (ML-20): the same request with the redirect not followed: the short-lived codeload link of the head,
  which carries GitHub's own grant for that one archive, for the device a check is placed on (spec 16 section 18.1a);
  the installation token stays here;
- `status`: `POST /repos/{repo}/statuses/<sha>` with `state` (`pending`, `success`, `failure`, `error`), `context`,
  `description` (cut to 140 characters) and the optional `target_url` - while the repository reports as statuses
  (`Repository.reports`), and as check run while it reports as check runs (`check_run`). A name that has a check run on
  the commit gets its word there as well after the repository went back to statuses, so none is left behind it;
- `check_run` (ADR-871 section 10, ADR-4550): the same result as a check run of the app named `context`: `queued` while
  held or waiting for capacity, `in_progress` with `started_at` once it runs, `completed` with the conclusion
  (`failure` for a check that failed or timed out, `cancelled` for every `error`, which is no result) and
  `completed_at` (`run_phase`), so GitHub shows its duration; `details_url` the head's page, `external_id` the
  definition's digest (the merge gate counts it as the status's stamp, `merge.app_runs_of`), the title and summary
  the result's text (Checks: write). A new phase that is no end is a new run (`POST /repos/{repo}/check-runs`), and the
  run before it is ended `cancelled`; a new text or the end updates the run (`PATCH …/check-runs/{id}`; `_show`). Which
  runs are the controller's own is kept over a restart (`runs`, `ci.check_runs`). GitHub is never asked what stands
  there (KONZEPT E-93): on a creation without an answer the hub decides from its record of GitHub's deliveries
  (`ci.reports`, `_find_asked`; E-76), and nothing is created for that name without its word. Where GitHub refuses
  check runs (`forbidden`, `ci.check_run_forbidden`) the hub is asked as well, and until it answers no check run of that
  name is written again, also after a restart (`_after_refusal`). A report goes out as a commit status in place of its
  check run only where the hub answers `status` (`ci.check_run_as_status`);
- `retire_run` (ADR-4550): the newest check run of a check the definition no longer names becomes `neutral`;
- `tidy_runs` (ADR-4550): once per poll and repository, what is left to do at its check runs; from the same record it
  takes once per new head the statuses of the app that already stand there, since such a one has to be kept up to date
  beside the check run (`_beside`), and the unfinished check runs a lost file no longer names;
- `first_review` (spec 16 section 18.6): `GET /repos/{repo}/issues/{number}/comments`. A comment releases the head's
  checks only when all of these hold: its A38 machine block is well-formed (`parse_review_block`), names exactly the
  head and reports `defects` 0 (`_block_ok`); its author's numeric GitHub user ID equals that of the pull request's
  author (`GET /repos/{repo}/pulls/{number}`, never the login); and the A38 guard's own check
  (`agent_cli.a38_review.check_comment`, the check `github.comment` runs before it posts a review), run as posted by
  that author at its time through the app's token (`github.a38.GuardApi`), counts it as the first run on that head
  (`run` first, no reason, `head` the head). Anything else releases nothing. A rate limit or server failure of these
  reads is `GitHubUnavailable`; a fact the guard could not read leaves that comment uncounted for now;
- `series`, `listing`, `changes`, `blob`, `released` (HOT-54, ADR-504 sections 6 and 7, `migrations.MigrationGate`):
  the base's `.agent/migrations.json` with its `.agent/migration-ids.json`, the file names of a directory on the base,
  the files of a pull request, the content of one of them (`GET /repos/{repo}/git/blobs/<sha>`, `merge_base.blob`) and
  `released.txt` of a series directory on the base (`agent_runner.github.migration_numbers`);
- `ahead` (spec 16 section 18.2, the release pull request): `GET /repos/{repo}/compare/{base}...{head}` -> GitHub's
  `ahead_by`, the commits of the head branch the base branch lacks; None when GitHub answers `404` (a branch of the
  pair does not exist);
- `open_release`: `POST /repos/{repo}/pulls` with `title`, `head`, `base` and `body` -> the number of the new pull
  request (Pull requests: write; GitHub refuses a second open pull request of the same head and base with `422`);
- `orders` (ADR-889, the manual start of checks): `GET /repos/{repo}/issues/comments?sort=created&direction=desc`
  (the newest `ORDER_PAGE` comments of the repository, one request per poll, answered from the response cache while
  nothing changed) -> every comment with a line `/agent-ci run <40-hex head sha> [<check> ...]` (`COMMAND`) whose
  author is a person's account (`user.type` `User`, never a bot or an app) with write access to the repository
  (`GET /repos/{repo}/collaborators/{login}/permission` answers `admin`, `maintain` or `write`, `WRITE`; Metadata
  read) as
  `Order(comment_id, number, sha, names, created_at)`, together in `Commands`. The login is used for that one read and
  kept nowhere. An answer that does not have GitHub's shape is `invalid_response`, no read - comments that are no list,
  a permission that is no object with a `permission` text (Review 2 of #900). A single comment that `order_of` cannot
  judge (no object or no `body` text; with the command: no numeric `id`, no issue in `issue_url`, no `created_at`
  time, no `user` with `login` and `type` texts - GitHub sends `user: null` for some accounts) fails only itself: the
  read goes on and names it in `Commands.unjudged`, so the read is incomplete (`Commands.complete` False). The
  controller applies the judged commands of an incomplete read, but forgets no handled command and ends no seeding
  with it (Review 1 of #900 at b4030829).

- `gate_started` (ADR-1145): `GET /repos/{repo}/actions/workflows/<light workflow>/runs?head_sha=<sha>` for each of
  `LIGHT_WORKFLOWS` -> whether each light workflow the repository has has a run on the head (the gate dispatched
  them; a heavy suite a person started does not count; Actions read; ADR-1921);
- `gate_due` (ADR-1145): the comments and the author of the pull request, for a draft its issue events
  (`GET /repos/{repo}/issues/{number}/events`, a `labeled` of `ci`), then for a label after the comment the gate's
  dispatched runs since that label (`…/runs?event=workflow_dispatch&created=>=<time>`, paged; the runs named `gate pr
  <n> dispatch`, `dispatch_name`), else the gate's run of the Review 1 comment itself among the runs of the comment
  event created within `GATE_RUN_CREATED_S` of it (`GET /repos/{repo}/actions/workflows/ci-after-review-1.yml/runs?
  event=issue_comment&created=<time>..<time>`, paged; the run is the one named `gate pr <n> comment <id>`,
  `run_name`) -> whether the comment's gate cannot have started the light checks: the label came after the comment
  and no dispatched run of the gate since it is still queued or running (the platform's own start when it added the
  label), or the comment's run has ended, or it is not listed once that window has passed (while it is open: not
  due); only a block of the first review run is the Review 1 comment (`_block_ok`);
- `dispatch_gate` (ADR-1145): `POST /repos/{repo}/actions/workflows/ci-after-review-1.yml/dispatches` with `ref` (the
  pull request's base branch) and `inputs.pr` -> `dispatched`, or `absent` when GitHub answers `404` (no such workflow;
  Actions write).
- `light_workflows` (ADR-902 addendum of 2026-12-18, `light`): `GET /repos/{repo}/contents/.github/pr-guard.json`
  without `ref` (the file at the tip of the default branch; one request, no `GET /repos/{repo}` before it, whose
  answer changes with every push and so was counted on almost every poll), read with the guard's loader
  (`agent_cli.pr_guard_config.load_pr_guard_config`) -> the file names of `lifecycle.light_workflows`, None without the
  file or the key; a file the guard's schema refuses is `config_invalid`;
- `first_review_at`: the reads of `first_review` -> when the oldest comment it counts for the head was posted;
- `light_started`: `GET /repos/{repo}/actions/workflows/<workflow>/runs?head_sha=<sha>&created=>=<Review 1 time>` ->
  whether that light workflow has a run on the head created since its Review 1 comment (`404`: none);
- `head_of`: `GET /repos/{repo}/pulls/{number}` -> the pull request's current head, read right before each light
  dispatch;
- `workflow_inputs`: `GET /repos/{repo}/contents/.github/workflows/<workflow>?ref=<sha>` -> the inputs its
  `workflow_dispatch` declares at the head (`light.dispatch_inputs`), None for a missing file or one without
  `workflow_dispatch`;
- `dispatch_light`: `POST /repos/{repo}/actions/workflows/<workflow>/dispatches` with `ref` (the head branch) and the
  inputs the file declares among `pr`, `head` and `base` -> `dispatched`, `absent` (`404`) or `refused` (`422`; Actions
  write).

Permissions (manifest of `setup.py`): Pull requests write, Contents read, Commit statuses write, Checks write. The
installation tokens are not narrowed, so `gate_started` and `dispatch_gate` work where the installation grants Actions
(the approval gate of ADR-871, `github.approval_gate`, asks for Actions write); where it does not, GitHub refuses
them, the controller logs it (`ci.github_failed call=gate`) and asks again on a later poll. Every
failure is
`GitHubUnavailable(<kind>)`. `GET` answers are kept in one response cache of the app (`cache`), so an unchanged answer
is asked again with `If-None-Match` and its `304` is not counted; the answers of an installation's tokens are kept
under one key of the installation (`quota.installation_key`), so objects named by their SHA outlive the hourly token.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import os
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from agent_cli.a38_errors import GuardError
from agent_cli.a38_review import ReviewError, check_comment, parse_review_block
from agent_cli.pr_guard_config import CONFIG_PATH as GUARD_CONFIG
from agent_cli.pr_guard_config import PrGuardConfigError, load_pr_guard_config
from agent_runner.ci import aggregate, light
from agent_runner.ci.check_runs import (
    NEW,
    OLDER_END,
    OVERTAKEN,
    OWN,
    SAVED,
    Book,
    Commit,
    Creation,
    Key,
    Place,
    Word,
)
from agent_runner.ci.definition import PATH, STAMP, stamped, version_in
from agent_runner.ci.reports import CREATIONS_MAX, Decision, OwnRun, Reports, reports_of
from agent_runner.ci.repos import DEFAULT_API, CiConfig, Repository
from agent_runner.crypto.ids import uuid7
from agent_runner.github import absent, budgets, gitobj, merge_base, migration_numbers, quota, ready_shapes
from agent_runner.github.a38 import GuardApi, Transient
from agent_runner.github.app import JWT_AHEAD_S, JWT_BACK_S, TOKEN_MARGIN_S, app_jwt, mint
from agent_runner.github.client import GitHubClient, GitHubError, GitHubResponse, RateGate, ReadyRefused, TextRefused
from agent_runner.github.review_once import run_of

__all__ = [
    "JWT_AHEAD_S",
    "JWT_BACK_S",
    "TOKEN_MARGIN_S",
    "AppGitHub",
    "GitHubUnavailable",
    "Order",
    "Pull",
    "app_jwt",
]

CI_KIND = "ci"
"""The type of work of the controller's requests (`quota.CALLER`): its polls are reads a person waits for - they wait
below the write reserve or while the fair share of their session holds them (`CI_SESSION`), never below the
background floor (ADR-1051 addendum of 2026-12-15, not in `quota.BACKGROUND_KINDS`) -, its status and check-run writes
in the write lane by their method (ADR-1051)."""
CI_SESSION = "ci"
"""The session the controller's requests count for (`quota.CALLER`): its polls are one consumer among the sessions, so
the fair share of `quota.Budget.hold` bounds them like a session's reads once the budget falls behind its window - they
never take what the sessions' reads need (ADR-1051 addendum of 2026-12-15). It is no session ID, so the report to the
hub leaves it out (`budgets.collect`): only this controller counts it."""
APP_PENDING = "app:pending"
"""The gate of the App's JWT while its numeric ID is not known yet (`AppGitHub.gates`)."""
SHA = gitobj.OID_RE
REF = re.compile(r"[A-Za-z0-9._/-]{1,255}")
ARCHIVE_MAX = 2 * 1024**3
DESCRIPTION_MAX = 140
STATES = frozenset({"pending", "success", "failure", "error"})
RUNNING = re.compile(r"running|[1-9][0-9]* of [0-9]+ running")
"""The start of a `pending` description that says a check runs: the check's own, and the aggregate's
(`aggregate.aggregate`)."""
BETWEEN = re.compile(r"0 of [0-9]+ running")
"""The aggregate's description while no check runs and one waits: between two checks of a head that began, the check run
`agent/ci` stays `in_progress` (`AppGitHub._phase`)."""
UNANSWERED = frozenset({"unreachable", "server_error", "invalid_response"})
"""The kinds of a failed creation after which GitHub may have made the check run (`Place.asked`)."""
RUN_LOST = frozenset({"not_found", "gone", "unprocessable"})
"""The refusals of a check run's update that no later one changes: GitHub does not know the run any more, or holds it
ended."""
AWAITED = "hub_awaited"
"""The kind of a report that waits for the hub's decision on an earlier creation (`AppGitHub._find_asked`) or for room
in the book (`Book.place`): no check run was sent, and it is made again later."""
AS_STATUS = "hub_status"
"""The kind of a report for which the hub answered `status`: no check run is created, and it goes out as a commit status
(`AppGitHub.status`)."""
ASK_S = 10.0
"""How often the hub is asked the same question about a commit at most (`AppGitHub._reported`)."""
ROOMLESS_MAX = 10_000
"""How many reports without room in the book are remembered (`AppGitHub.roomless`), the oldest forgotten first: the
commit status of such a one stands, and its name gets a check run with its next report."""
REPLACED = "no result of its own: the newer report of this name counts"
"""The text of a check run that ends because a newer one of its name was created."""
OUTDATED = "outdated: another controller reported here since; order the check again"
"""The text in place of a saved success another controller's report overtook (`AppGitHub._give_way`)."""
SKEW_S = 60.0
"""How far GitHub's clock may be from this one's, as the hub counts it (`agent_hub.ghmirror.cireports.SKEW`)."""
NEUTRAL = "neutral"
"""The conclusion, and the state of the report (`Word`), of a check the definition no longer names (`retire_run`). It is
no state of a commit status (`STATES`)."""
REMOVED = "no check of this head any more: the definition does not name it"
APPROVAL = "agent/approval"
"""The approval gate's check (`approval_policy` `check_name`), posted through the same App: never a result of agent CI;
the definition reserves the name too (`definition.RESERVED`)."""
RUN_TITLES = {
    "queued": "queued",
    "in_progress": "running",
    "success": "passed",
    "failure": "failed",
    "cancelled": "cancelled",
    NEUTRAL: "removed",
}


def iso(wall: float) -> str:
    """A time for GitHub's check runs (ISO 8601, UTC, seconds)."""
    return datetime.fromtimestamp(wall, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_phase(state: str, description: str) -> tuple[str, str | None]:
    """The check run's `status` and `conclusion` for a status `state` and its description (module docstring,
    `check_run`): `pending` is `in_progress` once the check runs (its description, after the digest, starts with
    `running`, the aggregate's with "1 of 2 running": `RUNNING`), else `queued` (held, waiting for capacity); `success`
    and `failure` (a check that failed or timed out)
    complete as such; every `error` completes `cancelled`: it is no result of the check - superseded, closed,
    stopped, cancelled, the runner restarted (Review 1 pass 2 of #900)."""
    text = STAMP.sub("", description, count=1)
    if state == "pending":
        return ("in_progress" if RUNNING.match(text) else "queued"), None
    if state == "error":
        return "completed", "cancelled"
    return "completed", state


COMMENT_PAGES = 10
"""At most 1000 comments of a pull request are read for its Review 1 comment."""
GATE = "ci-after-review-1.yml"
"""The gate of the light checks of GitHub Actions (ADR-902) the controller starts for a label `ci` that came after the
Review 1 comment (`dispatch_gate`, ADR-1145)."""
LIGHT_WORKFLOWS = ("platform-pr-check.yml", "platform-static.yml")
"""The light workflows the gate dispatches (its `LIGHT`): a run of each of them on a head means the gate ran for it
(`gate_started`, ADR-1921); a heavy suite a person started on the head does not count."""
ORDER_PAGE = 100
"""The newest comments of a repository `orders` reads per poll."""
COMMAND = re.compile(r"^/agent-ci run ([0-9a-f]{40})((?:[ \t]+[a-z0-9][a-z0-9_-]{0,39})*)[ \t]*\r?$", re.MULTILINE)
"""The manual start of checks for exactly one head (ADR-889): `/agent-ci run <head sha> <name> ...` starts the named
light checks of the base's `.agent/ci.json`; without a name it starts nothing (ADR-4552)."""
WRITE = frozenset({"admin", "maintain", "write"})
"""The answers of GitHub's `permission` of a collaborator that may order checks: write access, as the A38 guard's
`agent_cli.a38_guard.collaborator_has_write` counts it (`write`, `maintain`, `admin`; GitHub's legacy field answers
`write` for `maintain`, the set names it for any answer that does). That function is not called here because its job
differs: it decides a waiver fail-closed - every answer but a `2xx` (`401`, `403`, any other status) reads as "no
write" - while `orders` must tell "no write" (`404`, another role) from a read that failed: that is no read, so the
controller forgets no handled command and ends no seeding (`Controller._reconcile`)."""
ISSUE_URL = re.compile(r"/issues/([1-9][0-9]{0,9})$")


VENDOR_NAMES = "vendor_names"
"""The reason of a write the GitHub client refused for a vendor or model name of AI (ADR-657)."""
READY_NOT_PERMITTED = "ready_not_permitted"
"""The kind of a write the GitHub client refused for want of a permit of the Ready rule (ADR-1298)."""


class GitHubUnavailable(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class Pull:
    number: int
    head_sha: str
    base_ref: str
    draft: bool = False
    created_at: float | None = None
    """When the pull request was opened (Unix seconds), None when GitHub's answer has no readable time."""
    head_ref: str | None = None
    """The head branch, None when GitHub's answer has no readable one."""
    same_repository: bool = False
    """GitHub's repository ID of the head equals that of the base (no fork; a deleted fork's head has none)."""
    title: str = ""
    """The pull request's title ("" when GitHub's answer has none); it only orders waiting checks (ADR-817)."""
    labels: tuple[str, ...] = ()
    """The names of the pull request's labels: they order waiting checks (ADR-817), and the label `ci` lets the light
    checks of a draft start (`controller.light_allowed`, ADR-889)."""
    pull_id: int | None = None
    """GitHub's immutable ID of the pull request (REST `id`, GraphQL `fullDatabaseId`), None when the answer names
    none: the runner's `pull` counts no creation that names another ID (`area.Area.pull`)."""


@dataclass(frozen=True)
class Order:
    """A person's manual start of checks for one head (module docstring, `orders`; ADR-889)."""

    comment_id: int
    number: int
    sha: str
    names: tuple[str, ...]
    """The named checks; empty: none, the order starts nothing."""
    created_at: float
    """When the comment was posted (Unix seconds)."""


@dataclass(frozen=True)
class Commands:
    """One read of the manual commands of a repository (module docstring, `orders`)."""

    orders: tuple[Order, ...] = ()
    """The commands of persons with write access among the comments that could be judged."""
    unjudged: tuple[int | None, ...] = ()
    """The IDs of the comments `order_of` could not judge (None: a comment without a numeric ID)."""

    @property
    def complete(self) -> bool:
        """Every comment of the read was judged: only then can a command missing from it never be read again."""
        return not self.unjudged


def order_of(item: object) -> tuple[Order, str] | None:
    """`(order, author login)` of a repository issue comment that carries the command (`COMMAND`) and was posted by a
    person's account (`user.type` `User`); None for a comment without the command or of a bot or an app. A comment
    whose fields do not have GitHub's shape - no object, no `body` text, or with the command but without a numeric
    `id`, an `issue_url` of an issue, a `created_at` time, or a `user` with `login` and `type` texts - raises
    `ValueError`: it may be a command, so the read is incomplete (`AppGitHub.orders`, `Commands.unjudged`)."""
    body = item.get("body") if isinstance(item, dict) else None
    if not isinstance(item, dict) or not isinstance(body, str):
        raise ValueError("comment")
    found = COMMAND.search(body)
    if found is None:
        return None
    user, ident, url = item.get("user"), item.get("id"), item.get("issue_url")
    number = ISSUE_URL.search(url) if isinstance(url, str) else None
    created = _time(item.get("created_at"))
    login, kind = (user.get("login"), user.get("type")) if isinstance(user, dict) else (None, None)
    if type(ident) is not int or number is None or created is None:
        raise ValueError("comment")
    if not isinstance(login, str) or not isinstance(kind, str):
        raise ValueError("comment")
    if kind != "User":
        return None
    names = tuple(dict.fromkeys(found.group(2).split()))
    return Order(ident, int(number.group(1)), found.group(1), names, created), login


def _labels(value: object) -> tuple[str, ...]:
    """The names of GitHub's `labels` list; an entry without a name is left out."""
    if not isinstance(value, list):
        return ()
    names = (item.get("name") if isinstance(item, dict) else None for item in value)
    return tuple(name for name in names if isinstance(name, str))


def _user_id(value: object) -> int | None:
    """The numeric GitHub ID of a `user` (or `repo`) object, None when it has none (a boolean is no ID)."""
    ident = value.get("id") if isinstance(value, dict) else None
    return ident if isinstance(ident, int) and not isinstance(ident, bool) else None


def _comment(item: object) -> tuple[str, int, str] | None:
    """`(body, author ID, created_at)` of an issue comment, None when it does not fit."""
    if not isinstance(item, dict):
        return None
    body, poster, created = item.get("body"), _user_id(item.get("user")), item.get("created_at")
    if not isinstance(body, str) or not isinstance(created, str) or poster is None:
        return None
    return body, poster, created


def _block_ok(body: str, sha: str) -> bool:
    """The comment's A38 machine block is well-formed, is one of the first review run, names exactly `sha` and reports
    0 defects (module docstring). Of the first run: the lanes decide the run as the guard's `check_comment` reads them
    (`review_once.run_of`), so a defect-free Review 2 of the head is never taken for its Review 1 (Review 2 of #1145).
    Exactly `sha`: the guard's own check (`check_comment`) reports the pull request's current head and still counts a
    Review 1 of an ancestor when only markdown changed after it, or nothing (an empty commit), but a new commit voids
    Review 1 for the CI controller (ADR-902), as for the platform's hold (`full_suite.reviewed`)."""
    try:
        payload = parse_review_block(body)
    except ReviewError:
        return False
    defects = payload.get("defects")
    if run_of(payload) != "first":
        return False
    return payload.get("head") == sha and isinstance(defects, int) and not isinstance(defects, bool) and defects == 0


def _at(text: object) -> datetime | None:
    """A GitHub time (`2026-12-14T11:07:52Z`) in UTC, None when it does not read."""
    if not isinstance(text, str):
        return None
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ci_labeled(events: list[Any]) -> list[datetime]:
    """When the label `ci` (compared without case, as the gate compares it) was added to the issue (`labeled`
    events of `GET /repos/{repo}/issues/{number}/events`)."""
    found: list[datetime] = []
    for event in events:
        if not isinstance(event, dict) or event.get("event") != "labeled":
            continue
        label = event.get("label")
        name = label.get("name") if isinstance(label, dict) else None
        moment = _at(event.get("created_at"))
        if isinstance(name, str) and name.lower() == "ci" and moment is not None:
            found.append(moment)
    return found


def _count(answer: GitHubResponse) -> int:
    """`total_count` of a list of workflow runs (`invalid_response` when it has none)."""
    count = answer.data.get("total_count") if isinstance(answer.data, dict) else None
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise GitHubError("invalid_response", status=answer.status)
    return count


def run_name(number: int, comment_id: object) -> str:
    """The name the gate gives its run of a comment (`run-name` of `ci-after-review-1.yml`)."""
    return f"gate pr {number} comment {comment_id}"


def dispatch_name(number: int) -> str:
    """The name the gate gives its run of a dispatch for pull request `number` (`run-name` of
    `ci-after-review-1.yml`): the platform's own start when it adds the label `ci` (`pull_update.start_gate`) and the
    controller's (`dispatch_gate`)."""
    return f"gate pr {number} dispatch"


RUNS_PAGE = 100
"""Runs of the gate per page of `_gate_runs` (GitHub's largest page)."""
GATE_RUN_CREATED_S = 600
"""How long after a Review 1 comment the gate's run of that comment is looked for (`_gate_run_ended`): GitHub creates
the run of an `issue_comment` event within seconds of the comment. So the comment's run is looked for only among the
runs created in `<comment>..<comment + this>` (GitHub's `created` range), which no number of later comment runs of the
repository can push off the pages read, and a run that is not listed once this long has passed - one GitHub never
created, or one that predates the gate's `run-name` and carries another name - never will be: the head is settled
with one dispatch, kept in the ledger (`Controller._gate`). Like `controller.UNJUDGED_KEEP_S`, it is how long the
device waits for a fact of another system before it reads it as absent."""


async def _gate_runs(
    client: GitHubClient, repo: str, name: str, event: str, created: str, *, first: bool
) -> list[object] | None:
    """The `status` of the gate's runs named `name` of the trigger `event` whose creation time matches `created`
    (GitHub's `created` qualifier: `>=<time>` or `<time>..<time>`), newest first as GitHub lists them: the runs are
    paged until a page is not full, at most `COMMENT_PAGES` pages, and with `first` only until the first run of that
    name. None for a repository without the gate (`404`)."""
    found: list[object] = []
    for page in range(1, COMMENT_PAGES + 1):
        try:
            answer = await client.request(
                "GET",
                f"/repos/{repo}/actions/workflows/{GATE}/runs",
                params={"event": event, "created": created, "per_page": RUNS_PAGE, "page": page},
            )
        except GitHubError as error:
            if error.kind == "not_found":
                return None  # no gate in this repository
            raise
        runs = answer.data.get("workflow_runs") if isinstance(answer.data, dict) else None
        if not isinstance(runs, list):
            raise GitHubError("invalid_response", status=answer.status)
        for run in runs:
            if isinstance(run, dict) and run.get("display_title") == name:
                found.append(run.get("status"))
                if first:
                    return found
        if len(runs) < RUNS_PAGE:
            break
    return found


async def _gate_run_ended(client: GitHubClient, repo: str, name: str, at: datetime, now: datetime) -> bool:
    """Whether the gate's run named `name` (one comment's run, `run_name`) of a comment posted `at` has ended, or will
    never be listed: the newest run of that name among the runs of the comment event created within
    `GATE_RUN_CREATED_S` of the comment (`_gate_runs`). Not found: False while that window is open at `now`, True
    once it has passed (`GATE_RUN_CREATED_S`). A repository without the gate (`404`): True (the start answers
    `absent`)."""
    end = at + timedelta(seconds=GATE_RUN_CREATED_S)
    statuses = await _gate_runs(client, repo, name, "issue_comment", f"{_iso(at)}..{_iso(end)}", first=True)
    if statuses is None:
        return True
    return statuses == ["completed"] if statuses else now > end


async def _dispatch_in_flight(client: GitHubClient, repo: str, number: int, since: datetime) -> bool:
    """Whether a dispatched run of the gate for pull request `number` (`dispatch_name`) created since `since` is still
    queued or running (any `status` but `completed`): it may still dispatch the light checks of the head, as the
    platform's own start does right after it added the label `ci` (`pull_update.start_gate`). Not listed - no such
    start, or a repository without the gate (`404`) - or ended: False."""
    created = f">={_iso(since)}"
    statuses = await _gate_runs(client, repo, dispatch_name(number), "workflow_dispatch", created, first=False)
    return any(status != "completed" for status in statuses or [])


async def _author(client: GitHubClient, repo: str, number: int) -> int:
    """The numeric GitHub user ID of the pull request's author (`GET /repos/{repo}/pulls/{number}`)."""
    answer = await client.request("GET", f"/repos/{repo}/pulls/{number}")
    found = _user_id(answer.data.get("user")) if isinstance(answer.data, dict) else None
    if found is None:
        raise GitHubError("invalid_response", status=answer.status)
    return found


def web_url(api_url: str) -> str:
    """The web host of the API (codeload of a tarball): github.com for GitHub, the same origin for a double."""
    return "https://github.com" if api_url == DEFAULT_API else api_url


def _discard(target: Path) -> None:
    """Remove what a failed download left; a spool that refuses that too keeps it for the controller's sweep."""
    with contextlib.suppress(OSError):
        target.unlink(missing_ok=True)


def _pull(item: object) -> Pull | None:
    if not isinstance(item, dict):
        return None
    number, head, base = item.get("number"), item.get("head"), item.get("base")
    sha = head.get("sha") if isinstance(head, dict) else None
    ref = base.get("ref") if isinstance(base, dict) else None
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(ref, str)
        or REF.fullmatch(ref) is None
    ):
        return None
    head_ref = head.get("ref") if isinstance(head, dict) else None
    title = item.get("title")
    return Pull(
        number,
        sha,
        ref,
        item.get("draft") is True,
        _time(item.get("created_at")),
        head_ref if isinstance(head_ref, str) and REF.fullmatch(head_ref) else None,
        _same_repository(head, base),
        title if isinstance(title, str) else "",
        _labels(item.get("labels")),
        _pull_id(item.get("id")),
    )


def _pull_id(value: object) -> int | None:
    """GitHub's ID of a pull request: a positive integer within `bigint`, None for anything else."""
    return value if type(value) is int and 0 < value < 2**63 else None


def _same_repository(head: object, base: object) -> bool:
    """GitHub's numeric repository IDs of head and base are equal (never the names: a fork can have the same name)."""
    ids = [_user_id(part.get("repo")) if isinstance(part, dict) else None for part in (head, base)]
    return ids[0] is not None and ids[0] == ids[1]


def _time(value: object) -> float | None:
    """Unix seconds of a GitHub time (`2026-12-05T12:00:00Z`), None when it is not one."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


PULL_PAGES = 10
"""At most this many pages of a hundred open pull requests (REST pages or GraphQL queries)."""
OPEN_PULLS = "CiOpenPulls"
OPEN_PULLS_QUERY = (
    f"query {OPEN_PULLS}($owner: String!, $name: String!, $after: String) {{ repository(owner: $owner, name: $name) {{"
    " databaseId pullRequests(states: OPEN, first: 100, after: $after, orderBy: {field: CREATED_AT, direction: DESC})"
    " { pageInfo { hasNextPage endCursor } nodes { number fullDatabaseId title isDraft createdAt headRefName"
    " headRefOid baseRefName headRepository { databaseId }"
    " labels(first: 100) { pageInfo { hasNextPage } nodes { name } } } } } }"
)
DECIMAL = re.compile(r"[1-9][0-9]{0,18}")
"""GraphQL's `BigInt` of `fullDatabaseId`, a decimal text."""


def _node_pull(node: object, base_id: object) -> dict[str, Any] | None:
    """One pull request of the query in the form of `GET /repos/{repo}/pulls` as far as `_pull` reads it, None for a
    node outside the form (the query then cannot answer)."""
    if not isinstance(node, dict):
        return None
    labels = node.get("labels")
    info = labels.get("pageInfo") if isinstance(labels, dict) else None
    names = labels.get("nodes") if isinstance(labels, dict) else None
    if not isinstance(info, dict) or info.get("hasNextPage") is not False or not isinstance(names, list):
        return None  # more labels than one page: REST lists them all
    head_repo = node.get("headRepository")
    head_id = head_repo.get("databaseId") if isinstance(head_repo, dict) else None
    full = node.get("fullDatabaseId")
    return {
        "number": node.get("number"),
        "id": int(full) if isinstance(full, str) and DECIMAL.fullmatch(full) else None,
        "title": node.get("title"),
        "draft": node.get("isDraft"),
        "created_at": node.get("createdAt"),
        "head": {"sha": node.get("headRefOid"), "ref": node.get("headRefName"), "repo": {"id": head_id}},
        "base": {"ref": node.get("baseRefName"), "repo": {"id": base_id}},
        "labels": names,
    }


async def open_pulls_query(client: GitHubClient, repo: str) -> list[dict[str, Any]] | None:
    """The open pull requests of `repo`, newest first (REST's order of `GET /pulls`), with one GraphQL query per
    hundred on GitHub's `graphql` budget instead of REST's pages on `core` (ADR-1052 section 5): in the form `_pull`
    reads. None when the query cannot answer - any failure or error, an answer outside the form, a pull request with
    more than one page of labels, more than `PULL_PAGES` pages: the caller reads REST's pages, as before. A used-up
    `graphql` budget fails the query at once (`GitHubClient.graphql_try`, ADR-1052 section 6): no wait in the poll."""
    owner, name = repo.split("/", 1)
    found: list[dict[str, Any]] = []
    after: str | None = None
    for _ in range(PULL_PAGES):
        try:
            data, errors = await client.graphql_try(OPEN_PULLS_QUERY, {"owner": owner, "name": name, "after": after})
        except GitHubError:
            return None
        repository = data.get("repository") if isinstance(data, dict) else None
        pulls = repository.get("pullRequests") if isinstance(repository, dict) else None
        info = pulls.get("pageInfo") if isinstance(pulls, dict) else None
        nodes = pulls.get("nodes") if isinstance(pulls, dict) else None
        if errors or not isinstance(info, dict) or not isinstance(nodes, list):
            return None
        for node in nodes:
            item = _node_pull(node, repository.get("databaseId") if isinstance(repository, dict) else None)
            if item is None:
                return None
            found.append(item)
        cursor = info.get("endCursor")
        if info.get("hasNextPage") is not True:
            return found
        if not isinstance(cursor, str):
            return None
        after = cursor
    return None


async def read_definition(client: GitHubClient, repo: str, ref: str) -> bytes | None:
    """`.agent/ci.json` at `ref` (module docstring, `definition`); also the merge gate's read of the base branch
    (`agent_runner.github.merge`). None when the file is missing; a failure is the client's `GitHubError`."""
    return await read_file(client, repo, PATH, ref)


async def read_file(client: GitHubClient, repo: str, path: str, ref: str | None) -> bytes | None:
    """The bytes of the file `path` at `ref` (`github.absent`: over the Git protocol, else
    `GET /repos/{repo}/contents/{path}?ref=<ref>`), at the tip of the repository's default branch for None; None when it
    is missing; a failure is the client's `GitHubError`."""
    answer = await absent.contents(client, repo, path, ref)
    if answer is None:
        return None
    data = answer.data
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, str) or data.get("encoding") != "base64":
        raise GitHubError("invalid_response", status=answer.status)
    try:
        return base64.b64decode(content, validate=False)
    except (binascii.Error, ValueError):
        raise GitHubError("invalid_response", status=answer.status) from None


def _nothing(_text: str) -> None:
    """The log and the failure count of an `AppGitHub` nobody gave one."""


@dataclass
class AppGitHub:
    config: CiConfig
    read_key: Callable[[], bytes]
    transport: httpx.AsyncBaseTransport | None = None
    wall: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    tokens: dict[int, tuple[str, float]] = field(default_factory=dict)
    gates: dict[str, RateGate] = field(default_factory=dict)
    """The rate gates by the quota they count against (ADR-1051): `installation:<id>` for an installation token, the
    App's own (`app:<numeric App ID>`) for its JWT - the keys the central executors use for the same installation and
    App (`github.ops.app_client`, `github.ops.jwt_client`), so the hub's view adds the controller's requests to theirs
    (`budgets.collect`). The App ID comes from the configuration (`app.app_id`) or, in an older one, from the first
    `GET /app` (`app_id`); until then the JWT's gate is `APP_PENDING` and moves to its numeric key then."""
    app_id: int | None = None
    """The App's numeric ID as `GET /app` named it (`app_slug`); the configuration's `app.app_id` comes first."""
    cache: quota.ResponseCache = field(default_factory=quota.ResponseCache)
    meter: quota.Meter = field(default_factory=quota.Meter)
    """The controller's one meter (ADR-2032 S0): every client counts its requests here by type of work, endpoint and
    outcome, and the controller's textfile shows them (`controller.Metrics.requests`,
    `agent_ci_github_requests_total`); before, each client counted into a meter of its own that nobody read."""
    events: list[str] | None = None
    """The webhook events of the App as `GET /app` named them last (`app_slug`), None before the first read."""
    slug: str | None = None
    """The App's slug as `GET /app` named it last (`app_slug`)."""
    open_by_repo: dict[str, int] = field(default_factory=dict)
    """The open pull requests per repository (lower case) as `open_pulls` read them last."""
    runs: Book = field(default_factory=Book)
    """The check runs the controller created and the App's statuses that stand beside them (`ci.check_runs`), kept in a
    file over a restart (`controller.main`)."""
    reports: Callable[[str, str, int, list[dict[str, Any]], dict[str, str] | None], Awaitable[object]] | None = None
    """Asks the hub what the App reported on a commit (repository, SHA, the seconds this controller runs, its creations
    without an answer, the report GitHub refused as a check run) and what becomes of these; None while it cannot be
    asked (`ci.reports`, `Controller.mirrored`)."""
    heard: dict[tuple[Commit, str | None], tuple[float, dict[str, Any], Reports | None]] = field(default_factory=dict)
    """The answers of the last `ASK_S` with the time each was asked for and what was asked (`_reported`)."""
    partly: dict[Commit, dict[str, Word]] = field(default_factory=dict)
    """The statuses known on a commit whose record is not whole yet (`_read_commit`); then they are `Book.standing`."""
    ended: deque[int] = field(default_factory=lambda: deque(maxlen=5_000))
    """The runs this process ended last, which the hub's record may still name unfinished."""
    roomless: dict[Key, Word] = field(default_factory=dict)
    """The last report of each name whose commit status GitHub took while the book had no room for its check run
    (`Book.place`), at most `ROOMLESS_MAX`: a poll creates the check run once there is room (`_make_roomless`)."""
    saved: set[Key] = field(default_factory=set)
    """The names whose last report is one of an earlier start (`check_runs.SAVED`)."""
    posted: dict[Key, list[str]] = field(default_factory=dict)
    """The states of the commit statuses this process posted of each name, in order, after the last one from before."""
    made: dict[Key, set[int]] = field(default_factory=dict)
    """The check runs this process created, or took for the run of a creation of its own (`_find_asked`). These three
    hold the commits that are followed (`tidy_runs`)."""
    began: float = field(init=False)
    log: Callable[[str], None] = _nothing
    failed: Callable[[str], None] = _nothing
    """Counts a failed call that is no failure of the report (`agent_ci_github_errors_total`, `controller.main`)."""

    def __post_init__(self) -> None:
        self.began = self.wall()

    def _client(self, token: str, owner: str, installation_id: int | None = None) -> GitHubClient:
        """A client of `token` counting against the gate `owner` (`gates`: `installation:<id>` or the App's own); of an
        installation's token (`installation_id`) its kept answers are the installation's, so the token renewed every
        hour finds them (ADR-809 section 1): the controller mints every token of an installation alike, without
        narrowing (`token`), so each reaches exactly what the one before did."""
        key = None if installation_id is None else quota.installation_key(0, installation_id, None, {})
        return GitHubClient(
            api_url=self.config.api_url,
            web_url=web_url(self.config.api_url),
            token=token,
            wall=self.wall,
            sleep=self.sleep,
            gate=self.gates.setdefault(owner, RateGate()),
            transport=self.transport,
            cache=self.cache,
            cache_key=key,
            meter=self.meter,
        )

    def _jwt(self) -> str:
        try:  # client_id is set: the controller runs only when `ready`
            return app_jwt(str(self.config.client_id), self.read_key(), self.wall())
        except (OSError, ValueError, TypeError):
            raise GitHubUnavailable("key_invalid") from None

    async def app_slug(self) -> str:
        """The slug of the app (`GET /app` with the app JWT): the merge gate counts the statuses of `<slug>[bot]`
        (module docstring, `app`)."""
        from agent_runner.ci.setup import SLUG  # noqa: PLC0415 - setup imports this module

        jwt = self._jwt()
        caller = quota.CALLER.set((CI_KIND, CI_SESSION))
        try:
            async with self._client(jwt, self._app_gate()) as client:
                answer = await client.request("GET", "/app")
        except GitHubError as error:
            raise GitHubUnavailable(error.kind) from None
        finally:
            quota.CALLER.reset(caller)
        slug = answer.data.get("slug") if isinstance(answer.data, dict) else None
        if not isinstance(slug, str) or SLUG.fullmatch(slug) is None:
            raise GitHubUnavailable("invalid_response")
        named = budgets.app_events(answer)
        self.events = None if named is None else named[1]  # ADR-1051 section 5: the webhook's events, for the hub
        self.slug = slug
        self._learn_app_id(answer.data.get("id"))
        return slug

    def _learn_app_id(self, value: object) -> None:
        """The App's numeric ID of `GET /app` (`app_id`), kept once; the JWT's gate so far moves to its key."""
        if self.config.app_id is not None or self.app_id is not None:
            return
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            return
        self.app_id = value
        pending = self.gates.pop(APP_PENDING, None)
        if pending is not None:
            self.gates.setdefault(self._app_gate(), pending)

    def _app_gate(self) -> str:
        """The gate of the App's own JWT requests (`gates`): `app:<numeric App ID>`, the key of the central executors
        (`github.ops.jwt_client`); `APP_PENDING` while the ID is not known yet."""
        known = self.config.app_id if self.config.app_id is not None else self.app_id
        return APP_PENDING if known is None else quota.app_gate(known)

    async def token(self, installation_id: int) -> str:
        """An installation token (module docstring)."""
        cached = self.tokens.get(installation_id)
        if cached is not None and cached[1] - TOKEN_MARGIN_S > self.wall():
            return cached[0]
        jwt = self._jwt()
        async with self._client(jwt, self._app_gate()) as client:
            token, until = await mint(client, installation_id)
        self.tokens[installation_id] = (token, until)
        return token

    async def _call(self, repository: Repository, act: Callable[[GitHubClient], Awaitable[Any]]) -> Any:
        if repository.installation_id is None:
            raise GitHubUnavailable("not_installed")
        caller = quota.CALLER.set((CI_KIND, CI_SESSION))  # reads of its own session, writes in the write lane
        try:
            token = await self.token(repository.installation_id)
            gate = quota.installation_gate(repository.installation_id)
            async with self._client(token, gate, repository.installation_id) as client:
                return await act(client)
        except TextRefused:
            # ADR-657: a status or release text with a vendor or model name of AI was refused before it was sent; the
            # log line names that reason for the operator (`ci.github_failed ... error=vendor_names`)
            raise GitHubUnavailable(VENDOR_NAMES) from None
        except ReadyRefused:
            # ADR-1298: a create or Ready the GitHub client refused before it was sent (no permit); the log line names
            # that reason for the operator (`ci.github_failed ... error=ready_not_permitted`)
            raise GitHubUnavailable(READY_NOT_PERMITTED) from None
        except GitHubError as error:
            if error.kind == "unauthorized":
                self.tokens.pop(repository.installation_id, None)
            raise GitHubUnavailable(error.kind) from None
        finally:
            quota.CALLER.reset(caller)

    async def open_pulls(self, repository: Repository) -> list[Pull]:
        """The open pull requests, newest first (module docstring, `open_pulls`): one GraphQL query per hundred
        (`open_pulls_query`), REST's pages when the query cannot answer. Their number per repository is kept for the
        hub's webhook alarms (`owners`, ADR-1051 section 5)."""

        async def read(client: GitHubClient) -> list[Any]:
            found = await open_pulls_query(client, repository.repo)
            if found is not None:
                return found
            return await client.items(f"/repos/{repository.repo}/pulls?state=open", max_pages=PULL_PAGES)

        items = await self._call(repository, read)
        found = [pull for pull in (_pull(item) for item in items) if pull is not None]
        self.open_by_repo[repository.repo.lower()] = len(found)
        return found

    def owners(self) -> list[dict[str, Any]]:
        """The open pull requests per GitHub owner of the repositories `open_pulls` read last (ADR-1051 section 5: the
        hub alarms an active hook that stays silent while its owner has some)."""
        counts: dict[str, int] = {}
        for repo, count in self.open_by_repo.items():
            owner = repo.split("/", 1)[0]
            counts[owner] = counts.get(owner, 0) + count
        return [{"owner": owner, "open": count} for owner, count in sorted(counts.items())][: budgets.MAX_OWNERS]

    async def definition(self, repository: Repository, ref: str) -> bytes | None:
        found: bytes | None = await self._call(repository, lambda client: read_definition(client, repository.repo, ref))
        return found

    async def archive(self, repository: Repository, sha: str, target: Path) -> int:
        """The tarball of `sha` into `target` (module docstring); the bytes written. A spool that cannot be written -
        a full disk, a missing directory - is `GitHubUnavailable` `spool_unwritable` like an archive GitHub did not
        give: the caller asks again on its next poll and goes on with every other head, and no partial file stays."""

        async def fetch(client: GitHubClient) -> int:
            path = f"/repos/{repository.repo}/tarball/{sha}"
            try:  # the file alone raises `OSError` here: the client answers a failed transfer with its own error
                descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
                with os.fdopen(descriptor, "wb") as handle:

                    def write(chunk: bytes) -> None:
                        handle.write(chunk)

                    return await client.download(path, write, max_bytes=ARCHIVE_MAX)
            except OSError as error:
                raise GitHubUnavailable("spool_unwritable") from error

        try:
            written: int = await self._call(repository, fetch)
        except GitHubUnavailable:
            _discard(target)
            raise
        return written

    async def archive_url(self, repository: Repository, sha: str) -> str:
        """The short-lived codeload link of the tarball of `sha` (`GET /repos/{repo}/tarball/<sha>`, the redirect not
        followed): the download of a CI check the hub placed on another device (ML-20). The link carries GitHub's own
        grant for that one archive for a few minutes; the installation token stays here."""

        async def read(client: GitHubClient) -> str:
            return await client.location(f"/repos/{repository.repo}/tarball/{sha}")

        found: str = await self._call(repository, read)
        return found

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
        basis: str = NEW,
    ) -> None:
        """Report a result (module docstring, `status`). `basis` is what it rests on (`check_runs.NEW`, `MIXED`,
        `SAVED`): a saved one waits for the hub's record (`AWAITED`) and gives way to another controller's (`stand`,
        `_give_way`)."""
        if state not in STATES or context == APPROVAL:  # the approval gate's name is never agent CI's (ADR-871)
            raise ValueError(f"{context}: {state}")
        text = description if len(description) <= DESCRIPTION_MAX else description[: DESCRIPTION_MAX - 3] + "..."
        word, key, saved = Word(state, text, target_url), (repository.key, sha, context), basis == SAVED
        stands = await self._may_go(repository, key, word, basis)
        if stands is None:
            return
        if repository.as_statuses:
            # an older report, whose check run nobody needs any more, also when GitHub took this one without an answer
            self.roomless.pop(key, None)
            if not stands:  # a green one there is not repeated: it might follow a newer one of another controller
                await self._post_status(repository, key, word)
        if not repository.as_check_runs and key not in self.runs.places:
            return  # a name that has a check run on this commit goes on with it, or that one would contradict it
        try:
            await self.check_run(
                repository, sha, state=state, context=context, description=text, target_url=target_url, saved=saved
            )
        except GitHubUnavailable as refused:
            if refused.kind not in (AWAITED, AS_STATUS, "forbidden"):
                raise
            if refused.kind == "forbidden":  # GitHub does not let the App write check runs here
                self.failed("check_run")
                self.log(f"ci.check_run_forbidden context={context} state={state}")
            if repository.as_statuses:
                self._said(key, word)
                return
            if refused.kind == AWAITED:
                raise
            if refused.kind == "forbidden":
                await self._after_refusal(repository, key, self.runs.places[key])
            # the hub's decision: a commit status can be sent any number of times, and the next report on this commit
            # takes it along (`_beside`)
            self.log(f"ci.check_run_as_status context={context} state={state}")
            await self._post_status(repository, key, word)
            return
        if not repository.as_statuses:
            await self._beside(repository, key, word)

    async def _may_go(self, repository: Repository, key: Key, word: Word, basis: str) -> bool | None:
        """Whether a report on `basis` goes out (`status`): None where it gave way, True where the commit status says
        its success already."""
        saved, stands = basis == SAVED, False
        if basis == NEW:
            self._renewed(key, word.state)
        else:
            found = await self.stand(repository, key, word.state)
            if found is None and (saved or word.state == "pending"):
                raise GitHubUnavailable(AWAITED)  # a failure of this process never waits for it
            if saved and found == OVERTAKEN:
                await self._give_way(repository, key, word)
                return None
            stands = word.state == "success" and await self._stands(repository, key)
        if saved:
            self.saved.add(key)
        else:
            self.saved.discard(key)
        return stands

    async def stand(self, repository: Repository, key: Key, state: str) -> str | None:
        """How a report `state` from before this start stands to the hub's record of its name (`check_runs.OVERTAKEN`,
        `OWN`). None while the record is not whole for everything from before this process began (`Reports.settled`), or
        while the run of a creation of this controller is looked for: then nobody knows yet.

        A check run is of another controller when it is newer than the file knew at the start and this process did not
        make it. A status names neither time nor author: one that says what neither this process posted nor the file
        knows of this controller's last one (`Book.posted`) is another controller's; where the file knows none, a
        `pending` may be its own. The check run counts before the status; where the repository reports statuses only it
        is the older one, so the status counts first, and it alone once this controller posted one. What another one
        said is kept (`Book.others`) until a new result follows it (`_renewed`)."""
        place = self.runs.places.get(key)
        if place is not None and place.asked is not None and not place.asked.over:
            return None
        found = await self._reported(repository, key[1])
        if found is None or (found.kept and not found.settled):
            return None
        before, made = 0 if place is None else place.before, self.made.get(key, set())
        newest = next((run for run in found.runs if run.name == key[2] and run.number not in made), None)
        there, kept = found.statuses.get(key[2]), self.runs.posted.get(key)
        own = {*self.posted.get(key, ()), *((state, "pending") if kept is None else (kept,))}
        status = there if there not in own else None
        run = self._state_of(newest) if newest is not None and newest.number > before else None
        said = (run or status) if repository.as_check_runs else (status or (run if kept is None else None))
        if said is not None:
            self.runs.others[key] = said
        self.runs.save()
        return OWN if self.runs.others.get(key, state) == state else OVERTAKEN

    @staticmethod
    def _state_of(run: OwnRun) -> str:
        """What a check run says as the state of a commit status: any end but a result is an `error`."""
        if run.phase != "completed":
            return "pending"
        return run.conclusion if run.conclusion in ("success", "failure") else "error"

    def overtaken(self, repository: Repository, sha: str, context: str) -> bool:
        """Whether another controller said anything but `success` of the name since the last new result here."""
        return self.runs.others.get((repository.key, sha, context), "success") != "success"

    def _renewed(self, key: Key, state: str) -> None:
        """A new report of this process follows what another controller said (`Book.others`). A success of it is over
        with any new result; anything else only with a new success, since the aggregate rests on saved results too."""
        there = self.runs.others.get(key)
        if there is not None and state != "pending" and "success" in (state, there):
            del self.runs.others[key]

    async def _stands(self, repository: Repository, key: Key) -> bool:
        """Whether the commit status of the name says `success` already."""
        mine = self.posted.get(key)
        if mine is not None:
            return mine[-1] == "success"
        found = await self._reported(repository, key[1])
        return found is not None and found.statuses.get(key[2]) == "success"

    async def _give_way(self, repository: Repository, key: Key, word: Word) -> None:
        """A saved report (`word`) another controller's overtook is not made. What that one left unfinished is ended
        without a result, since nobody works on it any more; what this process itself said after it, or left open
        before, would stand for good, so that says `word`, and `OUTDATED` instead of a success."""
        self.roomless.pop(key, None)
        found = await self._reported(repository, key[1])
        instead = word
        if word.state == "success":
            version = version_in(word.description)
            instead = Word("error", OUTDATED if version is None else stamped(version, OUTDATED), word.link)
        mine = self.posted.get(key)
        there = None if found is None else found.statuses.get(key[2])
        own = there == "pending" if mine is None else there in (None, mine[-1]) and mine[-1] != instead.state
        if own:
            await self._post_status(repository, key, instead)
        place = self.runs.place(key) if repository.as_check_runs else self.runs.places.get(key)
        if place is None:
            return
        if place.word is None:
            place.word = word
        place.fresh = place.owed = False
        yielded = found is not None and self._yields(found.runs, key, place)
        if yielded or place.run is None:
            await self._end_older(repository, key, place)
        elif place.phase != "completed" or place.run in self.made.get(key, set()):
            await self.check_run(
                repository,
                key[1],
                state=instead.state,
                context=key[2],
                description=instead.description,
                target_url=instead.link,
                saved=True,
            )
        self.runs.save()

    def _said(self, key: Key, word: Word) -> None:
        """The commit status says `word` and its check run could not be written. The report is made all the same: made
        again it would follow a newer one of another pull request on the commit. The check run follows with a poll
        (`tidy_runs`), by `Place.owed`, or by `roomless` where the book has no room for a place."""
        if key not in self.runs.places:
            self.roomless[key] = word
            if len(self.roomless) > ROOMLESS_MAX:
                del self.roomless[next(iter(self.roomless))]
        self.runs.save()

    async def _after_refusal(self, repository: Repository, key: Key, place: Place) -> str | None:
        """Ask the hub about the report GitHub refused as a check run (`Place.refused`, E-76): the report it lets go out
        as a commit status, None where GitHub refused none or the end of an earlier run (`OLDER_END`, for the hub a
        `cancelled`). After its answer a check run of the name may be written again. While it does not say, the report
        stays refused and nothing of the name goes to GitHub (`AWAITED`)."""
        refused = place.refused
        if refused is None:
            return None
        report = "cancelled" if refused == OLDER_END else refused
        found = await self._reported(repository, key[1], refused={"name": key[2], "report": report})
        if found is None or found.as_status != (key[2], report):
            raise GitHubUnavailable(AWAITED)
        place.refused = None
        self.runs.save()
        return None if refused == OLDER_END else report

    def _refused(self, key: Key, place: Place, report: str) -> None:
        """GitHub answered a write of a check run that says `report` with `403`: no further one of the name before the
        hub answered (`_after_refusal`). An answer from before this refusal says nothing about it, so none is kept."""
        place.refused = report
        self.heard = {asked: found for asked, found in self.heard.items() if asked[0] != key[:2]}
        self.runs.save()

    async def _post_status(self, repository: Repository, key: Key, word: Word) -> None:
        """`word` as a commit status; it stands on the commit from now on (`Book.standing`), also when the statuses of
        the commit were not read yet: that read finds it."""
        body: dict[str, object] = {"state": word.state, "context": key[2], "description": word.description}
        if word.link is not None:
            body["target_url"] = word.link

        async def post(client: GitHubClient) -> None:
            await client.request("POST", f"/repos/{repository.repo}/statuses/{key[1]}", body=body)

        await self._call(repository, post)
        self.posted.setdefault(key, [self.runs.posted.get(key, "pending")]).append(word.state)
        self.runs.posted[key] = word.state
        there = self.runs.standing.get(key[:2])
        if there is None and not repository.as_statuses:
            self.partly.setdefault(key[:2], {})[key[2]] = word
        elif there is not None:
            there[key[2]] = word
        self.runs.save()

    def _not_done(self, error: GitHubUnavailable) -> None:
        """A write that a later poll makes. What waits for the hub, or what it decided, is no failure of GitHub."""
        if error.kind not in (AWAITED, AS_STATUS):
            self.failed("check_run")
            self.log(f"ci.github_failed call=check_run error={error.kind}")

    async def _beside(self, repository: Repository, key: Key, word: Word) -> None:
        """Post `word` as a commit status as well where one of the App stands on the commit and says something else: a
        status can never be deleted, so one posted before the repository reported check runs only would stay `pending`,
        or red after the check passed. A commit without one, every new head, gets check runs only. Of one the hub's
        record named only the state is known, which is enough: what matters is that the two do not contradict."""
        standing = self.runs.standing.get(key[:2])
        there = (self.partly.get(key[:2], {}) if standing is None else standing).get(key[2])
        if there is None or word.says(there) or (there.description == "" and there.state == word.state):
            return
        await self._post_status(repository, key, word)

    async def check_run(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
        saved: bool = False,
    ) -> int:
        """The result `status` names, as a check run of the app (module docstring, `check_run`); the ID of the run that
        shows it. One of an earlier start (`saved`) gives way to a newer run (`Place.fresh`)."""
        if state not in STATES:
            raise ValueError(state)
        if context == APPROVAL:
            raise ValueError(context)  # the approval gate's name: agent CI never reports under it (ADR-871 section 2)
        key = (repository.key, sha, context)
        if not repository.as_statuses and key[:2] not in self.runs.standing:
            self.runs.unread.add(key[:2])  # the place may have made room for another one before the next poll
        place = self.runs.place(key)
        if place is None:
            raise GitHubUnavailable(AWAITED)  # the book has no room to note it: made again later
        place.word, place.owed = Word(state, description, target_url), repository.as_statuses
        place.fresh = not saved
        answered = await self._after_refusal(repository, key, place)
        if answered == self._report(key, place.word) and not repository.as_statuses:
            raise GitHubUnavailable(AS_STATUS)  # the hub's answer to the report GitHub refused before
        return await self._show(repository, key, place, place.word)

    async def _show(self, repository: Repository, key: Key, place: Place, word: Word) -> int:
        """Bring the newest check run of `key` to what `word` says (`_write`). A report GitHub refuses is kept
        (`Place.refused`): the hub is asked about it before the next check run of the name is written. Written or
        refused it is owed no more (`Place.owed`), or a right that stays away would cost a write with every poll."""
        await self._after_refusal(repository, key, place)
        try:
            number = await self._write(repository, key, place, word)
        except GitHubUnavailable as error:
            if error.kind == "forbidden" and place.refused is None:  # a creation noted it already (`_create_run`)
                place.owed = False
                self._refused(key, place, self._report(key, word))
            raise
        place.owed = False
        self.runs.save()
        return number

    async def _write(self, repository: Repository, key: Key, place: Place, word: Word) -> int:
        """The writes of `_show`.

        An unfinished run is updated while its phase stays and when it ends. Every other change of the phase creates a
        run: GitHub never moves a completed one back, and it tells the hub of a creation and an end only, so the run
        that says "running" is created `in_progress` (ADR-3794 point 4). The run before it, still `queued` (or
        `in_progress`, of a check that waits again), is ended right after as `cancelled`, no result - after, so the
        newest run of the name is never an ended one that says nothing. The same report again writes nothing.

        A report this process did not make gets a new run only on a grant or once the hub's record shows nothing newer
        (`_unseen`).

        After an adopted run the earlier ones are ended first; where GitHub refuses that (`403`), the report waits for
        the hub. A creation that is sent again goes before those ends, or a right that stays away would hold it back."""
        again: Creation | None = None
        if place.asked is not None:
            again = await self._find_asked(repository, key, place, place.asked, word=word)
            if again is None:
                await self._end_older(repository, key, place)
        phase, conclusion = self._phase(key, place, word)
        same = place.shown == word or (conclusion is not None and word.says(place.shown))
        if place.run is not None and place.phase == phase and same:
            self._answered(place, again)
            return place.run
        if place.refused is not None:
            raise GitHubUnavailable(AWAITED)
        if place.run is not None and place.phase != "completed" and phase in (place.phase, "completed"):
            try:
                await self._update_run(repository, place.run, self._run_body(key[2], word, phase, conclusion))
            except GitHubUnavailable as error:
                if error.kind not in RUN_LOST:
                    raise
                # GitHub lost the run or holds it ended: a new one says it
                place.older.append(place.run)
                place.run = place.phase = place.shown = None
            else:
                place.phase, place.shown = phase, word
                self._answered(place, again)
                return place.run
        if again is None and not place.fresh and not await self._unseen(repository, key, place):
            if place.run is None or place.shown != word:
                raise GitHubUnavailable(AWAITED)
            return place.run
        body = self._run_body(key[2], word, phase, conclusion)
        if phase == "in_progress":
            body["started_at"] = iso(self.wall())
        number = await self._create_run(repository, key, place, word, body, again=again)
        if place.run is not None and place.phase != "completed":
            place.older.append(place.run)
        place.run, place.phase, place.shown = number, phase, word
        self._answered(place, place.asked)
        await self._end_older(repository, key, place)
        return number

    def _answered(self, place: Place, creation: Creation | None) -> None:
        """No creation of the place waits any more; `creation`, the last one, is looked for further where nothing
        proved that its earlier attempts made no run (`_late`)."""
        place.asked = None
        if creation is not None and creation.unproven:
            place.unsure = creation
        self.runs.save()

    @staticmethod
    def _phase(key: Key, place: Place, word: Word) -> tuple[str, str | None]:
        """`run_phase` of `word`, but the aggregate of a head whose checks began stays `in_progress` between two of
        them ("0 of 3 running, 1 queued, 2 passed"): the hub reads from it that the checks began, and it is no check
        that waits. A held one ("waiting for ...") is `queued`."""
        phase, conclusion = run_phase(word.state, word.description)
        between = phase == "queued" and key[2] == aggregate.CONTEXT and place.phase == "in_progress"
        if between and BETWEEN.match(STAMP.sub("", word.description, count=1)):
            return "in_progress", None
        return phase, conclusion

    def _run_body(self, name: str, word: Word, phase: str, conclusion: str | None) -> dict[str, object]:
        """The fields of a check run that says `word` (without `started_at`, which only its creation names)."""
        title = RUN_TITLES[phase if conclusion is None else conclusion]
        body: dict[str, object] = {
            "status": phase,
            "output": {"title": f"{name}: {title}", "summary": word.description},
        }
        if word.link is not None:
            body["details_url"] = word.link
        version = version_in(word.description)
        if version is not None:
            body["external_id"] = version
        if conclusion is not None:
            body["conclusion"], body["completed_at"] = conclusion, iso(self.wall())
        return body

    async def _create_run(
        self,
        repository: Repository,
        key: Key,
        place: Place,
        word: Word,
        body: dict[str, object],
        *,
        again: Creation | None,
    ) -> int:
        """Create a check run; its ID. That it is asked for, with what and when, is written down before it is sent
        (`Place.asked`), and stays so when no answer came: the next report asks the hub about it first
        (`_find_asked`).

        Without that note on the disk nothing is sent, the first time as little as later (`AWAITED`, the report is made
        again): a restart would know of no creation and send another one without asking. `again` is the creation the hub
        lets be sent once more. Refused by GitHub it made no run: an authorization without a proof stays the only one
        then. After a `403` the end of the creation and the refusal are one write of the file (`_refused`): a stop
        before it leaves the creation, one after it the refusal, and the hub is asked about either."""

        async def create(client: GitHubClient) -> int:
            answer = await client.request(
                "POST", f"/repos/{repository.repo}/check-runs", body={"name": key[2], "head_sha": key[1], **body}
            )
            found = answer.data.get("id") if isinstance(answer.data, dict) else None
            if type(found) is not int or found <= 0:
                raise GitHubError("invalid_response", status=answer.status)
            return found

        report = str(body.get("conclusion") or body["status"])
        if again is None:
            place.asked = Creation(uuid7(), self.wall(), known=place.known, sent=word, report=report)
        else:
            place.asked = replace(again, attempts=again.attempts + 1, sent=word, report=report)
        if not self.runs.save():
            place.asked = again
            raise GitHubUnavailable(AWAITED)
        if again is not None and again.unproven:
            self.log("ci.check_run_given_up")
        try:
            number: int = await self._call(repository, create)
        except GitHubUnavailable as error:
            if error.kind not in UNANSWERED:
                place.asked = again if again is not None and again.unproven else None
                if error.kind == "forbidden":
                    place.owed = False
                    self._refused(key, place, self._report(key, word))
                else:
                    self.runs.save()
            raise
        self.made.setdefault(key, set()).add(number)
        if body["status"] == "completed":
            self.ended.append(number)
        return number

    async def _update_run(self, repository: Repository, number: int, body: dict[str, object]) -> None:
        async def update(client: GitHubClient) -> None:
            await client.request("PATCH", f"/repos/{repository.repo}/check-runs/{number}", body=body)

        await self._call(repository, update)
        if body["status"] == "completed":
            self.ended.append(number)

    def _report(self, key: Key, word: Word) -> str:
        """What a check run that says `word` is for the hub: its conclusion, or its status while it has none."""
        phase, conclusion = self._phase(key, self.runs.places[key], word)
        return conclusion or phase

    async def _reported(
        self,
        repository: Repository,
        sha: str,
        *,
        about: Creation | None = None,
        refused: dict[str, str] | None = None,
    ) -> Reports | None:
        """What the hub holds of the App's check runs and statuses on a commit, and decides on the creations there whose
        answer never came and on a report GitHub `refused` (`ci.reports`); None while it does not say. The controller
        never reads GitHub for it (KONZEPT E-93).

        An answer holds for `ASK_S`, and only for what was asked: one for another attempt or another report of the
        creation `about`, or for another refused report, decides nothing, so the hub is asked anew at once. One is
        kept for each refused name, and none from before a refusal (`_refused`); without `refused` the newest one that
        fits is taken."""
        commit, now = (repository.key, sha), self.wall()
        self.heard = {one: found for one, found in self.heard.items() if 0 <= now - found[0] < ASK_S}
        asked = self._creations(commit, now)
        content = {str(one["id"]): {**one, "age": None} for one in asked}
        of = None if about is None else about.id
        for (of_commit, _name), (_at, before, found) in reversed(self.heard.items()):
            same = of_commit == commit and (of is None or before.get(of) == content.get(of))
            if same and (refused is None or before["refused"] == refused):
                return found
        answer: object = None
        if self.reports is not None:
            answer = await self.reports(repository.repo, sha, max(0, int(now - self.began)), asked, refused)
        found = reports_of(answer)
        question = (commit, None if refused is None else refused["name"])
        self.heard.pop(question, None)  # the newest answer goes last
        self.heard[question] = (now, {**content, "refused": refused}, found)
        return found

    def _creations(self, commit: Commit, now: float) -> list[dict[str, Any]]:
        """The creations of the commit whose run is looked for, in the form the hub takes; the waiting ones first. What
        the newest attempt said and what is to be said now are facts for the hub, which decides on both."""

        def said(name: str, word: Word | None) -> str | None:
            return None if word is None else self._report((*commit, name), word)

        places = [(key[2], place) for key, place in self.runs.places.items() if key[:2] == commit]
        asked = [(name, place.asked, place.known, False) for name, place in places if place.asked is not None]
        asked += [(name, place.unsure, 0, True) for name, place in places if place.unsure is not None]
        return [
            {
                "id": one.id,
                "name": name,
                "age": max(0, int(now - one.at)),
                "attempts": one.attempts,
                "known": max(one.known, known),
                "given_up": given_up,
                "sent": one.report or said(name, one.sent),
                "report": said(name, self.runs.places[(*commit, name)].word or one.sent) or "queued",
            }
            for name, one, known, given_up in asked[:CREATIONS_MAX]
        ]

    async def _told(self, repository: Repository, sha: str, creation: Creation) -> tuple[Reports | None, Decision]:
        """The hub's record of the commit and its decision on `creation`: `wait` while it does not say, and for a
        decision on fewer attempts than were made."""
        found = await self._reported(repository, sha, about=creation)
        decision = None if found is None else found.decisions.get(creation.id)
        if decision is None or decision.attempts < creation.attempts:
            decision = Decision(creation.attempts, "wait", None, None)
        return found, decision

    def _unfinished(self, runs: Sequence[OwnRun], key: Key, place: Place) -> list[int]:
        """The unfinished runs of the name in the hub's record that the place does not know. The record may be seconds
        behind, so one this process ended itself is none."""
        known = {place.run, *place.older, *self.ended}
        return [
            run.number for run in runs if run.name == key[2] and run.phase != "completed" and run.number not in known
        ]

    def _take_up(self, runs: Sequence[OwnRun], key: Key, place: Place) -> None:
        """Take up the unfinished runs of the name in the hub's record (`runs`) that the place does not know, as of an
        earlier attempt: the newest one where it is newer than the place's, which a later write brings to the report, so
        the newest run of the name says what holds; the others are ended. So is one under a newer run that ended: what
        it says nobody sees."""
        unknown = self._unfinished(runs, key, place)
        newest, ended = max(unknown, default=0), self._last_ended(runs, key)
        if newest > max(place.run or 0, 0 if ended is None else ended.number):
            if place.run is not None and place.phase != "completed":
                place.older.append(place.run)
            place.run, place.shown = newest, None
            place.phase = next(run.phase for run in runs if run.number == newest)
        place.older += [number for number in unknown if number != place.run]

    @staticmethod
    def _last_ended(runs: Sequence[OwnRun], key: Key) -> OwnRun | None:
        """The newest ended run of the name in the hub's record (`runs`, newest first)."""
        return next((run for run in runs if run.name == key[2] and run.phase == "completed"), None)

    def _overtaken(self, runs: Sequence[OwnRun], key: Key, place: Place, word: Word) -> None:
        """Where the hub's record (`runs`) names an ended run of the name that is newer than the place's, that one is
        what GitHub shows, so it is the place's from now on, and the run before it is ended if it is unfinished. With
        the conclusion of the last report (`word`) it stands for it; else the report is owed as a new run
        (`Place.owed`). That run is the first one for this state and rests on what the hub named; once it gets no answer
        the hub decides on it (`_find_asked`). Only for a report of this process; any other gives way (`_yields`)."""
        ended = self._last_ended(runs, key)
        if not place.fresh or place.run is None or ended is None or ended.number <= place.run:
            return
        conclusion = self._phase(key, place, word)[1]
        if place.phase != "completed":
            place.older.append(place.run)
        same = conclusion is not None and ended.conclusion == conclusion
        place.run, place.phase, place.shown = ended.number, "completed", word if same else None
        place.owed = place.owed or not same

    def _yields(self, runs: Sequence[OwnRun], key: Key, place: Place, *, since: float = 0.0) -> bool:
        """Whether the last report gives way to a newer run of the name in the hub's record (`runs`) that the place does
        not know, one from `since` on. Only a report this process did not make (`Place.fresh`) does: it may be older
        than that run, as after another controller took over for a while.

        Then the report is written nowhere and owed no more, and the newer run is the place's: an ended one stays as it
        is, and one that is unfinished is ended without a result, since nobody may work on it any more. So the next
        report of this process gets a run of its own over it, unless that one ended with the same conclusion."""
        known = {*place.older, *self.ended}
        newer = [
            run for run in runs if run.name == key[2] and run.number > (place.run or 0) and run.number not in known
        ]
        before = all(run.as_of is not None and run.as_of < since for run in newer)
        if place.fresh or place.word is None or before:
            return False
        newest, conclusion = newer[0], self._phase(key, place, place.word)[1]
        if place.run is not None and place.phase != "completed":
            place.older.append(place.run)
        place.older += [run.number for run in newer if run.phase != "completed"]
        same = conclusion is not None and newest.conclusion == conclusion
        place.run, place.phase, place.shown = newest.number, "completed", place.word if same else None
        place.owed = False
        self.runs.others[key] = self._state_of(newest)
        return True

    async def _unseen(self, repository: Repository, key: Key, place: Place) -> bool:
        """Whether a report this process did not make may get a run of its own without a grant of the hub: only once the
        hub's record is whole for everything from before this process began (`Reports.settled`), and it gives way to no
        run there (`_yields`). Until then it waits (`AWAITED`). Where the hub keeps no record of the repository there is
        nothing to wait for."""
        found = await self._reported(repository, key[1])
        if found is not None and self._yields(found.runs, key, place):
            self.runs.save()
            return False
        if found is None or (found.kept and not found.settled):
            raise GitHubUnavailable(AWAITED)
        return True

    def _leave_behind(self, runs: Sequence[OwnRun], key: Key, place: Place) -> None:
        """Where the hub's record (`runs`) names an ended run of the name that is newer than the place's, the report
        needs a new run: GitHub shows the newest one of the name, so a failure written to an earlier one would stand
        under somebody's success. The place's own is ended then, if it is unfinished."""
        ended = self._last_ended(runs, key)
        if place.run is None or ended is None or ended.number <= place.run:
            return
        if place.phase != "completed":
            place.older.append(place.run)
        place.run = place.phase = place.shown = None

    async def _find_asked(
        self, repository: Repository, key: Key, place: Place, asked: Creation, *, word: Word
    ) -> Creation | None:
        """Carry out what the hub decides on the creation whose answer never came (`Place.asked`; `ci.reports`,
        KONZEPT E-76):

        - `adopt`: the run it names is taken up, and what was unfinished before it is ended; an unfinished one that is
          newer takes its place and gets the report (`_take_up`), since ended it would stand over the result. An ended
          one that is newer, which only a hub from before its rule on those leaves above it, is no result of this
          creation: the report gets a new run over it (`_overtaken`);
        - `create`: the creation may be sent once more, with `word` where the grant is for that report; it is returned
          for `_create_run`, which makes a run even where an earlier one is unfinished, if an ended one is newer than
          that (`_leave_behind`);
        - `wait`, `stop`, `done`, and while the hub does not say: nothing is created (`AWAITED`, the report is made
          again later). After `done` the creation may be forgotten with its commit (`Creation.over`);
        - `status`: nothing is created, the unfinished run of the name says `word` as far as GitHub takes it (`_bring`),
          and the report goes out as a commit status (`AS_STATUS`); then as after `done`.

        With each of them but `wait` and `stop` a report this process did not make first gives way to a newer run
        (`_yields`), and its creation is given up (`_given_up`).

        The creation stays the place's until one of the first two: a new report never gets one of its own beside it.
        With `create`, `done` and `status` no run the record names is the one of the newest attempt, so the unfinished
        ones are of earlier ones and are taken up (`_take_up`); while the hub waits they stay as they are."""
        found, decision = await self._told(repository, key[1], asked)
        if decision.attempts > asked.attempts:  # the file is an older one: the hub's number holds
            asked = place.asked = replace(asked, attempts=decision.attempts, sent=None, report=None, unproven=True)
        runs = () if found is None else found.runs
        taken = next((run for run in runs if run.number == decision.run), None)
        if decision.what == "adopt" and taken is not None:
            if place.run is not None and place.phase != "completed":
                place.older.append(place.run)
            place.run, place.phase, sent = taken.number, taken.phase, asked.sent
            self.made.setdefault(key, set()).add(taken.number)
            if sent is None and taken.phase == "completed":  # an older file: the hub took it for what is said now
                sent = word
            # an ended one shows what was sent only with the same result: another one never stands for it
            says = sent is not None and (
                taken.phase != "completed" or taken.conclusion == run_phase(sent.state, sent.description)[1]
            )
            place.shown = sent if says else None
            if self._yields(runs, key, place):
                self._given_up(place, asked, word)
                return None
            self._take_up(runs, key, place)
            self._overtaken(runs, key, place, word)
            self._answered(place, asked)
            return None
        if decision.what in ("create", "done", "status"):
            # GitHub's clock may be off by `SKEW_S`: in doubt a success gives way, and any other report does not
            skew = -SKEW_S if place.word is not None and place.word.state == "success" else SKEW_S
            if self._yields(runs, key, place, since=asked.at + skew):
                unproven = asked.unproven or decision.reason != "absent"
                self._given_up(place, replace(asked, unproven=unproven), word)
                return None
            self._take_up(runs, key, place)
        if decision.what == "create" and decision.report == self._report(key, word):
            self._leave_behind(runs, key, place)
            return replace(asked, unproven=decision.reason != "absent", over=False)
        as_status = decision.what == "status"
        place.asked = replace(asked, over=as_status or decision.what == "done")
        self.runs.save()
        if as_status:
            await self._bring(repository, key, place, word)
        raise GitHubUnavailable(AS_STATUS if as_status else AWAITED)

    def _given_up(self, place: Place, asked: Creation, word: Word) -> None:
        """The creation of a report that gave way (`_yields`) waits no more. Nothing is written for the report
        (`AWAITED`), unless the newer run says the same."""
        self._answered(place, asked)
        if place.shown != word:
            raise GitHubUnavailable(AWAITED)

    async def _bring(self, repository: Repository, key: Key, place: Place, word: Word) -> None:
        """Bring the unfinished check run of the name to `word` where none may be created: the newest one the place
        knows, also from the hub's record (`_take_up`). It says every phase then, and ends with the result. What GitHub
        does not take now the next poll sends again, after a `403` once the hub answered (`_refused`). A run it does not
        know any more, or holds ended, is given up like in `_write`."""
        phase, conclusion = self._phase(key, place, word)
        if place.run is None or place.phase == "completed" or (place.phase == phase and place.shown == word):
            return
        body = self._run_body(key[2], word, phase, conclusion)
        if phase == "in_progress" and place.phase != phase:
            body["started_at"] = iso(self.wall())
        try:
            await self._update_run(repository, place.run, body)
        except GitHubUnavailable as error:
            if error.kind not in RUN_LOST:
                self._not_done(error)
                if error.kind == "forbidden":
                    self._refused(key, place, conclusion or phase)
                return
            # the hub's record may name it for a while: known, it is not taken up again
            place.older.append(place.run)
            place.run = place.phase = place.shown = None
        else:
            place.phase, place.shown = phase, word
        self.runs.save()

    async def _late(self, repository: Repository, key: Key, place: Place, *, followed: bool) -> None:
        """Look for the run of a creation another one followed without a proof (`Place.unsure`): one the hub's record
        names after all is ended, or brought to the last report where it is the newest of the name (`_take_up`), since
        ended without one it would stand over the result. Over one that ended with something else the report gets a new
        run (`_overtaken`). The search is over once the hub says so: `done`, or `status` on a commit
        nobody follows any more. While a creation waits the runs of the name may be its own."""
        if place.unsure is None or (place.asked is not None and (followed or not place.asked.over)):
            return
        found, decision = await self._told(repository, key[1], place.unsure)
        if found is not None and not self._yields(found.runs, key, place):
            self._take_up(found.runs, key, place)
            if place.word is not None and place.asked is None:
                self._overtaken(found.runs, key, place, place.word)
        if decision.attempts > place.unsure.attempts:
            place.unsure = replace(place.unsure, attempts=decision.attempts)
        if decision.what == "done" or (decision.what == "status" and not followed):
            place.unsure = None
        self.runs.save()

    async def _end_older(self, repository: Repository, key: Key, place: Place) -> None:
        """End the earlier runs of the name (`Place.older`) as `cancelled`: no result, which no gate takes for a
        success and none for a failure. One GitHub does not take now stays for the next poll (`tidy_runs`); one it does
        not know any more is forgotten. After a `403` the hub is asked first (`Place.refused`)."""
        if place.refused is not None:
            return
        version = None if place.word is None else version_in(place.word.description)
        text = REPLACED if version is None else stamped(version, REPLACED)
        for number in list(place.older):
            try:
                await self._update_run(
                    repository, number, self._run_body(key[2], Word("error", text), "completed", "cancelled")
                )
            except GitHubUnavailable as error:
                if error.kind not in RUN_LOST:
                    self.failed("check_run")
                    self.log(f"ci.github_failed call=check_run error={error.kind}")
                    if error.kind == "forbidden":
                        self._refused(key, place, OLDER_END)
                        break
                    continue
                self.ended.append(number)
            place.older.remove(number)
        self.runs.save()

    def red_runs(self, repository: Repository) -> list[tuple[str, str]]:
        """Commit and name of every check whose newest check run ended without passing."""
        ended = [
            (key, place.shown)
            for key, place in self.runs.of(repository.key)
            if not place.open and place.asked is None and place.shown is not None
        ]
        return [(key[1], key[2]) for key, shown in ended if shown.state in ("failure", "error")]

    async def retire_run(self, repository: Repository, sha: str, context: str) -> None:
        """The definition no longer names the check: its newest check run says so, `neutral`, which passes no gate and
        holds no head. One that is unfinished ends so; one that ended red gets a newer one, since GitHub takes no end
        back and nothing else would ever replace it."""
        if context in (APPROVAL, aggregate.CONTEXT):
            raise ValueError(context)
        key = (repository.key, sha, context)
        place = self.runs.places.get(key)
        if place is None:
            return
        version = None if place.word is None else version_in(place.word.description)
        place.word = Word(NEUTRAL, REMOVED if version is None else stamped(version, REMOVED))
        place.fresh = True
        self.saved.discard(key)
        self.runs.others.pop(key, None)
        await self._show(repository, key, place, place.word)

    def open_runs(self, repository: Repository) -> list[tuple[str, str, str]]:
        """Commit, name and last text of every check run of the repository that is not ended."""
        return [
            (key[1], key[2], "" if place.word is None else place.word.description)
            for key, place in self.runs.of(repository.key)
            if place.open
        ]

    def owed_end(self, repository: Repository, sha: str, context: str) -> Awaitable[None] | None:
        """Bring the check run of a name to its last report, where that one is an end already; None where it is none.
        The commit status, if any, says it since that report."""
        key = (repository.key, sha, context)
        place = self.runs.places.get(key)
        if place is None or place.word is None or place.word.state == "pending":
            return None
        return self._show_end(repository, key, place, place.word)

    async def _show_end(self, repository: Repository, key: Key, place: Place, word: Word) -> None:
        await self._show(repository, key, place, word)

    def forget_run(self, repository: Repository, sha: str, context: str) -> None:
        """GitHub refuses the end of a check run for good, as on a commit it no longer has: ask no more."""
        self.runs.places.pop((repository.key, sha, context), None)
        self.runs.save()

    async def tidy_runs(self, repository: Repository, shas: set[str]) -> None:
        """What a poll owes the check runs of a repository, with the heads of its open pull requests (`shas`):

        - what the hub's record names on a commit reported on for the first time is taken up, statuses and unfinished
          check runs (`Book.standing`, `_read_commit`), again with every poll until that is done, also once no name of
          the commit has a place any more (`Book.unread`);
        - an earlier run GitHub did not let end is ended, an unfinished run behind its last report is brought up to it
          (GitHub had refused it, `forbidden`, and the hub answered since, or its creation got no answer), and a status
          that stands beside it as well (`_beside`);
        - a last report that went out as a status alone is written as a check run: one for which the hub was awaited
          (`Place.owed`), and one the book had no room for (`_make_roomless`);
        - commits with nothing left to do are forgotten.

        A failed call is counted and logged; the next poll does the rest."""
        for key, place in self.runs.of(repository.key):
            try:
                await self._tidy_place(repository, key, place, shas)
            except GitHubUnavailable as error:
                self._not_done(error)
                if error.kind not in ("forbidden", AWAITED, AS_STATUS):
                    break  # GitHub does not answer now; the refusal of one call says nothing about the next one
        if repository.as_statuses:  # every report is a status: read again once it reports check runs only
            for commit in [commit for commit in self.runs.standing if commit[0] == repository.key]:
                del self.runs.standing[commit]
            self.runs.unread = {commit for commit in self.runs.unread if commit[0] != repository.key}
        for repo, sha in sorted(self.runs.unread):  # one a place had read just now gets the same answer (`_reported`)
            if repo == repository.key and sha in shas:
                await self._read_commit(repository, sha)
        self.runs.forget(repository.key, shas)
        known = {key[:2] for key in self.runs.places} | self.runs.unread
        self.partly = {commit: words for commit, words in self.partly.items() if commit in known}
        await self._make_roomless(repository, shas)
        gone = {key for key in (*self.saved, *self.posted, *self.made) if key[0] == repository.key}
        for key in {key for key in gone if key[1] not in shas and key not in self.runs.places}:
            self.saved.discard(key)
            self.posted.pop(key, None)
            self.made.pop(key, None)
        self.runs.save()

    async def _make_roomless(self, repository: Repository, shas: set[str]) -> None:
        """Create the check runs the book had no room for (`roomless`), oldest first, until it is full again; those of
        commits nobody follows any more are forgotten. One with a place is the place's from then on, whatever became of
        the creation (`Place.owed`)."""
        for key in [key for key in self.roomless if key[0] == repository.key and key[1] not in shas]:
            del self.roomless[key]
        # no report comes in between: the controller polls and reports one after the other (`controller.serve`)
        for key, word in [(key, word) for key, word in self.roomless.items() if key[0] == repository.key]:
            try:
                await self.check_run(
                    repository,
                    key[1],
                    state=word.state,
                    context=key[2],
                    description=word.description,
                    target_url=word.link,
                    saved=key in self.saved,
                )
            except GitHubUnavailable as error:
                if key not in self.runs.places:
                    return  # still no room, and none for the others either
                self._not_done(error)
                if error.kind not in ("forbidden", AWAITED, AS_STATUS):
                    del self.roomless[key]
                    return  # GitHub does not answer now
            del self.roomless[key]

    async def _tidy_place(self, repository: Repository, key: Key, place: Place, shas: set[str]) -> None:
        """`tidy_runs` for one name on one commit."""
        followed = key[1] in shas
        await self._late(repository, key, place, followed=followed)
        given_up = place.asked is not None and place.asked.over and not followed
        if given_up and place.run is not None and place.phase != "completed":
            # nobody waits for the newer one any more, so the last run GitHub confirmed ends as well
            place.older.append(place.run)
            place.run = place.phase = place.shown = None
        if place.older:
            await self._after_refusal(repository, key, place)
            await self._end_older(repository, key, place)
        word = place.word
        if word is None or given_up:
            return  # taken up from the hub's record, and no report of this controller names it; or nobody follows it
        owed = (place.owed and followed) or (place.open and place.shown != word)
        if owed or place.asked is not None:  # the run asked for may turn up yet
            await self._show(repository, key, place, word)
        if repository.as_statuses or key[1] not in shas or word.state == NEUTRAL:
            return
        if key[:2] not in self.runs.standing:
            await self._read_commit(repository, key[1])
            # what the read found; the names after this one do theirs, those before it with the next poll
            if place.asked is None and (place.owed or (place.open and place.shown != word)):
                await self._show(repository, key, place, word)
            await self._end_older(repository, key, place)
        if not place.fresh and (word.state == "pending" or await self.stand(repository, key, word.state) != OWN):
            return  # the other controller's status stands, as its check run does; of a check that runs the next report
        await self._beside(repository, key, word)

    async def _read_commit(self, repository: Repository, sha: str) -> None:
        """Take up what the hub's record names on a commit and this controller does not know: the App's statuses
        (`partly`) and its unfinished check runs, as after a lost file. One of a name this controller reported is
        brought to that report where it is the newest (`_take_up`), and every other one is ended, by this poll or the
        next; over a newer one that ended with something else the report gets a run of its own (`_overtaken`). What the
        record names is taken at once; the commit is done (`Book.standing`) once the hub says that
        nothing an earlier controller wrote is still under way (`Reports.settled`). Until then, and while the hub cannot
        tell, a later poll asks again (`Book.unread`)."""
        self.runs.unread.add((repository.key, sha))
        found = await self._reported(repository, sha)
        if found is None or not found.kept:
            return
        whole = found.settled
        for name in dict.fromkeys(run.name for run in found.runs):
            key = (repository.key, sha, name)
            place = self.runs.places.get(key)
            if place is not None and place.asked is not None:
                whole = False  # the run of that creation is no earlier one (`_find_asked`)
                continue
            if place is not None and place.word is not None:
                if not self._yields(found.runs, key, place):
                    self._take_up(found.runs, key, place)  # a newer one gets the report: ended it would stand over it
                    self._overtaken(found.runs, key, place, place.word)
                continue
            left = self._unfinished(found.runs, key, place or Place())
            if left and (place := self.runs.place(key)) is not None:
                place.older += left
            elif left:
                whole = False  # the book has no room to note them
        words = {context: Word(state, "") for context, state in found.statuses.items()}
        self.partly[(repository.key, sha)] = {**words, **self.partly.get((repository.key, sha), {})}
        if whole:
            self.runs.standing[(repository.key, sha)] = self.partly.pop((repository.key, sha))
            self.runs.unread.discard((repository.key, sha))
        self.runs.save()

    async def first_review(self, repository: Repository, number: int, sha: str) -> bool:
        """Whether a comment of pull request `number` is the defect-free Review 1 of `sha` as the A38 guard counts it
        (module docstring, spec 16 section 18.6) and whose machine block names exactly `sha` (`_block_ok`): the guard's
        verdict alone would also count a Review 1 of an ancestor after markdown-only or empty commits."""
        return await self._first_review_posted(repository, number, sha) is not None

    async def first_review_at(self, repository: Repository, number: int, sha: str) -> float | None:
        """When the oldest comment `first_review` counts for `sha` was posted (Unix seconds), None when there is none
        (or its time does not read): the light path counts only a workflow run created since then as started
        (`light_started`), so a run of an earlier dispatch that landed on this head and failed its head check never
        stands for this head's light checks."""
        posted = await self._first_review_posted(repository, number, sha)
        return None if posted is None else _time(posted)

    async def _first_review_posted(self, repository: Repository, number: int, sha: str) -> str | None:
        """`created_at` of the oldest comment of pull request `number` that counts as the defect-free Review 1 of `sha`
        (`first_review`), None when none counts."""

        async def read(client: GitHubClient) -> str | None:
            items = await client.items(f"/repos/{repository.repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
            loop = asyncio.get_running_loop()
            candidates = [
                comment for comment in map(_comment, items) if comment is not None and _block_ok(comment[0], sha)
            ]
            if not candidates:
                return None
            author = await _author(client, repository.repo, number)
            for body, poster, posted_at in candidates:  # oldest first, as GitHub lists the comments
                if poster != author:
                    continue  # the numeric GitHub user ID of the pull request's author, never the login
                try:
                    verdict = await asyncio.to_thread(
                        check_comment,
                        GuardApi(client, loop),
                        repo=repository.repo,
                        number=number,
                        body=body,
                        poster_id=poster,
                        posted_at=posted_at,
                    )
                except Transient as transient:
                    raise transient.taken() from None
                except GuardError:
                    continue  # the guard could not read a fact: this comment does not count now
                if not verdict.reasons and verdict.run == "first" and verdict.head == sha:
                    return posted_at
            return None

        found: str | None = await self._call(repository, read)
        return found

    async def series(self, repository: Repository, ref: str) -> tuple[migration_numbers.Series, ...]:
        found: tuple[migration_numbers.Series, ...] = await self._call(
            repository, lambda client: migration_numbers.read_series(client, repository.repo, ref)
        )
        return found

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]:
        found: tuple[str, ...] = await self._call(
            repository, lambda client: migration_numbers.read_listing(client, repository.repo, ref, directory)
        )
        return found

    async def changes(self, repository: Repository, number: int) -> tuple[migration_numbers.Change, ...]:
        found: tuple[migration_numbers.Change, ...] = await self._call(
            repository, lambda client: migration_numbers.read_changes(client, repository.repo, number)
        )
        return found

    async def blob(self, repository: Repository, sha: str) -> bytes:
        found: bytes = await self._call(repository, lambda client: merge_base.blob(client, repository.repo, sha))
        return found

    async def ahead(self, repository: Repository, base: str, head: str) -> int | None:
        """The commits of branch `head` that branch `base` lacks, None when one of the two does not exist (module
        docstring)."""

        async def read(client: GitHubClient) -> int | None:
            try:
                answer = await client.request(
                    "GET", f"/repos/{repository.repo}/compare/{base}...{head}", params={"per_page": 1}
                )
            except GitHubError as error:
                if error.kind == "not_found":
                    return None
                raise
            count = answer.data.get("ahead_by") if isinstance(answer.data, dict) else None
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise GitHubError("invalid_response", status=answer.status)
            return count

        found: int | None = await self._call(repository, read)
        return found

    async def gate_started(self, repository: Repository, sha: str) -> bool:
        """Whether every light workflow of the repository (`LIGHT_WORKFLOWS`, the ones the gate dispatches) has a run
        on the commit `sha` (module docstring, `gate_started`); a heavy suite a person started there does not count. A
        head with a run of only one of them is not started: the develop merge gate requires each (ADR-1921), and a
        Review 1 comment from before a workflow became required dispatched only the others, so the controller starts
        the gate again, which dispatches just the missing ones."""

        async def read(client: GitHubClient) -> bool:
            present = 0
            for workflow in LIGHT_WORKFLOWS:
                try:
                    answer = await client.request(
                        "GET",
                        f"/repos/{repository.repo}/actions/workflows/{workflow}/runs",
                        params={"head_sha": sha, "per_page": 1},
                    )
                except GitHubError as error:
                    if error.kind == "not_found":
                        continue  # the repository has no such workflow
                    raise
                if _count(answer) == 0:
                    return False
                present += 1
            return present > 0

        found: bool = await self._call(repository, read)
        return found

    async def gate_due(self, repository: Repository, number: int, sha: str, draft: bool) -> bool:
        """Whether the comment's own gate cannot have started the light checks of `sha` (module docstring,
        `gate_due`): the Review 1 comment of the head is the newest comment of the pull request's author whose block
        names `sha` with 0 defects (`_block_ok`; the guard's count was made before, `first_review`); the gate is due
        when a draft's label `ci` was added after it (a `labeled` event of the issue) and no dispatched run of the gate
        for the pull request (`gate pr <n> dispatch`, `dispatch_name`) created since that label is still queued or
        running (`_dispatch_in_flight`: the platform's own start right after it added the label, `pull_update.
        start_gate`, has not dispatched the light checks yet - once it ended and not every light workflow has a run
        on the head, which the caller asked first, the gate is due), or when the gate's own run of that comment has
        ended (it did not dispatch every light workflow, ADR-1921). The run of the comment is the one whose name the
        gate gives it, `gate pr <n> comment <id>` (`run_name`; the comment runs of every other pull request of the
        repository are listed as well); the runs of the comment event created within `GATE_RUN_CREATED_S` of the comment
        are paged until it is found, at most `COMMENT_PAGES` pages. Not listed: not due while that window is open, due
        once it has passed (the run never comes; `_gate_run_ended`). Only a block of the first review run counts
        (`_block_ok`): a defect-free Review 2 of the head is no Review 1. A repository without the gate (`404`): due, so
        the start is `absent`."""

        async def read(client: GitHubClient) -> bool:
            items = await client.items(f"/repos/{repository.repo}/issues/{number}/comments", max_pages=COMMENT_PAGES)
            author = await _author(client, repository.repo, number)
            posted = [
                (moment, item.get("id"))
                for item, found in ((item, _comment(item)) for item in items)
                if found is not None and found[1] == author and _block_ok(found[0], sha)
                for moment in [_at(found[2])]
                if moment is not None
            ]
            if not posted:
                return False
            # the newest of them by GitHub's `created_at`: a fact of the record read, no choice (`not-decisions.json`
            # `format`, as `queries.refetch.latest_name`)
            review_at, comment_id = max(posted, key=lambda pair: pair[0])
            if draft:
                events = await client.items(f"/repos/{repository.repo}/issues/{number}/events", max_pages=COMMENT_PAGES)
                later = [labeled for labeled in _ci_labeled(events) if labeled > review_at]
                if later:
                    return not await _dispatch_in_flight(client, repository.repo, number, min(later))
            now = datetime.fromtimestamp(self.wall(), UTC)
            return await _gate_run_ended(client, repository.repo, run_name(number, comment_id), review_at, now)

        found: bool = await self._call(repository, read)
        return found

    async def dispatch_gate(self, repository: Repository, number: int, ref: str) -> str:
        """Start the gate `GATE` on `ref` for pull request `number`: `dispatched`, or `absent` when the repository has
        no such workflow (`404`; module docstring, `dispatch_gate`)."""

        async def post(client: GitHubClient) -> str:
            try:
                await client.request(
                    "POST",
                    f"/repos/{repository.repo}/actions/workflows/{GATE}/dispatches",
                    body={"ref": ref, "inputs": {"pr": str(number)}},
                )
            except GitHubError as error:
                if error.kind == "not_found":
                    return "absent"
                raise
            return "dispatched"

        found: str = await self._call(repository, post)
        return found

    async def light_workflows(self, repository: Repository) -> tuple[str, ...] | None:
        """The light workflows the repository's trusted `.github/pr-guard.json` names (module docstring,
        `light_workflows`): the file at the tip of the default branch, read with one request without `ref` (GitHub reads
        the default branch then, so no read of the repository names it first), with the guard's own loader; None without
        the file or without `lifecycle.light_workflows` (the gate stays). A file the guard's schema refuses is
        `GitHubUnavailable("config_invalid")`: nothing is dispatched and nothing falls back to the gate."""

        async def read(client: GitHubClient) -> tuple[str, ...] | None:
            raw = await read_file(client, repository.repo, GUARD_CONFIG, None)
            if raw is None:
                return None
            try:
                config = load_pr_guard_config(raw.decode("utf-8"))
            except (PrGuardConfigError, UnicodeDecodeError):
                raise GitHubUnavailable("config_invalid") from None
            return light.workflows_of(config)

        found: tuple[str, ...] | None = await self._call(repository, read)
        return found

    async def light_started(self, repository: Repository, workflow: str, sha: str, since: float) -> bool:
        """Whether the workflow has a run on the commit `sha` created at or after `since`, the time of the head's
        Review 1 comment (`GET …/actions/workflows/<workflow>/runs?head_sha=<sha>&created=>=<since>`): dispatched for
        this head before, by this controller before a restart or a failed later step, or by a person. A run created
        before that comment - a dispatch for the previous head that landed on this commit after a push and failed its
        head check - does not count. A missing workflow (`404`) has none."""
        created = f">={_iso(datetime.fromtimestamp(since, UTC))}"

        async def read(client: GitHubClient) -> bool:
            try:
                answer = await client.request(
                    "GET",
                    f"/repos/{repository.repo}/actions/workflows/{workflow}/runs",
                    params={"head_sha": sha, "created": created, "per_page": 1},
                )
            except GitHubError as error:
                if error.kind == "not_found":
                    return False
                raise
            return _count(answer) > 0

        found: bool = await self._call(repository, read)
        return found

    async def head_of(self, repository: Repository, number: int) -> str | None:
        """The current head commit of pull request `number` (`GET /repos/{repo}/pulls/{number}`), read right before a
        light dispatch; None when the answer names none."""

        async def read(client: GitHubClient) -> str | None:
            answer = await client.request("GET", f"/repos/{repository.repo}/pulls/{number}")
            head = answer.data.get("head") if isinstance(answer.data, dict) else None
            sha = head.get("sha") if isinstance(head, dict) else None
            return sha if isinstance(sha, str) and SHA.fullmatch(sha) is not None else None

        found: str | None = await self._call(repository, read)
        return found

    async def workflow_inputs(self, repository: Repository, workflow: str, sha: str) -> frozenset[str] | None:
        """The inputs the workflow file at the commit `sha` declares for `workflow_dispatch` (`light.dispatch_inputs`);
        None when the file is missing there or has no `workflow_dispatch`."""

        async def read(client: GitHubClient) -> frozenset[str] | None:
            raw = await read_file(client, repository.repo, f"{light.WORKFLOW_PREFIX}{workflow}", sha)
            if raw is None:
                return None
            try:
                return light.dispatch_inputs(raw.decode("utf-8"))
            except UnicodeDecodeError:
                return None

        found: frozenset[str] | None = await self._call(repository, read)
        return found

    async def dispatch_light(self, repository: Repository, workflow: str, ref: str, inputs: dict[str, str]) -> str:
        """Start the light workflow on the head branch `ref` with `inputs` (`POST …/actions/workflows/<workflow>/
        dispatches`): `dispatched`, `absent` when GitHub knows no such workflow (`404`), `refused` when it refuses the
        inputs or the trigger at the branch (`422`: the branch moved to a copy without them; the next head is judged
        again). Any other failure is `GitHubUnavailable` (asked again on a later poll)."""

        async def post(client: GitHubClient) -> str:
            try:
                await client.request(
                    "POST",
                    f"/repos/{repository.repo}/actions/workflows/{workflow}/dispatches",
                    body={"ref": ref, "inputs": dict(inputs)},
                )
            except GitHubError as error:
                if error.kind == "not_found":
                    return "absent"
                if error.kind == "unprocessable":
                    return "refused"
                raise
            return "dispatched"

        found: str = await self._call(repository, post)
        return found

    async def open_release(self, repository: Repository, head: str, base: str, *, title: str, body: str) -> int:
        """Open the pull request `head` -> `base` from the repository's own branch; its number (module docstring). The
        GitHub client refuses every new pull request that is no draft, except this one under its release permit, which
        `ready_shapes.release_permit` gives only for a release rule of `repository` from its own branch (ADR-1298:
        release pull requests keep their own rules); any other pair is `GitHubUnavailable` `unprocessable`, nothing
        sent."""
        try:
            permit = ready_shapes.release_permit(repository, head, base)
        except ValueError:
            raise GitHubUnavailable("unprocessable") from None

        async def post(client: GitHubClient) -> int:
            payload = {"title": title, "head": head, "base": base, "body": body}
            with ready_shapes.release_create(permit):
                answer = await client.request("POST", f"/repos/{repository.repo}/pulls", body=payload)
            number = answer.data.get("number") if isinstance(answer.data, dict) else None
            if not isinstance(number, int) or isinstance(number, bool) or number < 1:
                raise GitHubError("invalid_response", status=answer.status)
            return number

        opened: int = await self._call(repository, post)
        return opened

    async def orders(self, repository: Repository) -> Commands:
        """The manual starts of checks among the newest comments of the repository (module docstring, `orders`)."""

        async def read(client: GitHubClient) -> Commands:
            answer = await client.request(
                "GET",
                f"/repos/{repository.repo}/issues/comments",
                params={"sort": "created", "direction": "desc", "per_page": ORDER_PAGE},
            )
            if not isinstance(answer.data, list):
                # no read: the controller forgets handled commands and ends seeding only on a successful, complete one
                raise GitHubError("invalid_response", status=answer.status)
            found: list[Order] = []
            unjudged: list[int | None] = []
            allowed: dict[str, bool] = {}
            for item in answer.data:
                try:
                    parsed = order_of(item)
                except ValueError:
                    ident = item.get("id") if isinstance(item, dict) else None
                    unjudged.append(ident if type(ident) is int else None)
                    continue
                if parsed is None:
                    continue
                order, login = parsed
                if login not in allowed:
                    try:
                        permission = await client.request(
                            "GET", f"/repos/{repository.repo}/collaborators/{login}/permission"
                        )
                    except GitHubError as error:
                        if error.kind != "not_found":
                            raise
                        allowed[login] = False  # not a collaborator
                    else:
                        data = permission.data
                        level = data.get("permission") if isinstance(data, dict) else None
                        if not isinstance(level, str):
                            raise GitHubError("invalid_response", status=permission.status)
                        allowed[login] = level in WRITE
                if allowed[login]:
                    found.append(order)
            return Commands(tuple(found), tuple(unjudged))

        commands: Commands = await self._call(repository, read)
        return commands

    async def released(self, repository: Repository, ref: str, directory: str) -> migration_numbers.Released:
        found: migration_numbers.Released = await self._call(
            repository, lambda client: migration_numbers.read_released(client, repository.repo, ref, directory)
        )
        return found
