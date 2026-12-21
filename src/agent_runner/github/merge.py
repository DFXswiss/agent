"""Reviews, checks and the merge of a pull request (KOR-51, ADR-094 sections 4-6; 03-api.md section 9).

- `github.list_reviews`: `GET /repos/{r}/pulls/{n}` (the head) and `GET …/pulls/{n}/reviews` (GitHub's reviews, the
  newest `REVIEWS_SHOWN`; bodies cut to the contract's length), and the platform verdicts this device knows for the
  pull request (the newest `VERDICTS_SHOWN`; `truncated` when either list had more) within the session's reach (its
  task for reach `task`, its workgroup otherwise; `reviews.store`), and every verdict of the session's task for the pull
  request that ran on another device of its workgroup (`results.task_verdicts`, from the hub's registration of the
  task's operations and their signed results: a review subagent placed on another device, an earlier session of the
  task elsewhere), each once; `truncated` also when such verdicts could not all be read (the hub did not answer, or a
  registered verdict did not open), so a missing verdict is never silent.
- `github.get_checks`: `GET …/commits/{ref}/check-runs` (every page, up to `CHECKS_SHOWN` runs; a commit with more is
  an `invalid_response`, so no run beyond the first page is ever missed, ADR-692) and `GET …/commits/{ref}/status` of
  the commit `ref` names: every check run `{name, status, conclusion}` and the newest status per context
  `{context, state}` (at most `CHECKS_SHOWN` each, `truncated`) and one `state`: `failure` when a finished run or a
  status failed (a conclusion other than `success`, `neutral` or `skipped`; a status `failure` or `error`), else
  `pending` while one is not finished, else `success`, and `none` without any. With `wait_seconds` (at most 1800,
  ADR-798 A1.5) it waits while the state is `pending` for an event of GitHub's webhooks on the commit's checks, and
  answers once they finished (`get_checks`).
- `github.merge` (pre-check and executor): the pull request is open, no draft and its head is `head_sha`
  (`merge_outdated` otherwise), its base branch is not protected by the workgroup (`branch_protected`), and the
  workgroup's merge criteria and separation of duties hold (`reviews.criteria`, `rights_denied` with the sentence
  of the first criterion not met), and the pull request's current title and text keep the binding rule of its
  repository (`text_refusal`, `pull_text`, CONTRIBUTING.md "Pull request text": `rights_denied` with
  `comment_rules=<codes>` and the fix, also for a text edited on GitHub outside the platform; a rule or file list that
  does not read refuses), and the A38 review comments of exactly `head_sha` let it merge (`review_rule`, ADR-1153: on
  a base of a repository the approval policy serves that asks for `a38` reviews, Review 1 and Review 2 of that head,
  Review 2 without any defect and, where the base names one, of its model, for every opener - `one_review_authors`
  waives nothing; `rights_denied` with `review_rule=<code>` otherwise - a merge never waives them), and the light
  checks of exactly `head_sha` passed (`checks_rule`, ADR-1153 decision 10: whatever the workgroup's criteria say, for
  a repository whose trusted `.github/pr-guard.json` names light checks, the newest run of each `success` -
  `rights_denied` with `checks_rule=<code>` otherwise). The executor
  reads and checks everything again right before the merge call (a verdict
  `rejected` or a failed check that arrived while the operation waited is not missed), then `PUT …/pulls/{n}/merge`
  with `sha` = `head_sha` and the caller's method (default `merge`; a squash with `squash_text` as title and message,
  without skip markers): GitHub merges only exactly that head. The device chooses no method (KONZEPT E-76): a method
  the base does not allow is refused by GitHub, and that refusal names what the base allows. A repository named
  in the merge gate of agent CI on this device (`ci.tasks.gated`, off by default, spec 16 section 18.5) also needs
  the checks of `head_sha` `success` - leaving out what the app posted under an earlier definition of the base
  (`earlier_of`); the workgroup's criterion `checks_green` then reads the same state - and, for every light check
  that `.agent/ci.json` on the base branch defines and every heavy one that ran for the head (`required_checks`,
  `ran_of`, ADR-889: a heavy check without any status of the app under the base's digest did not run and is not
  missing, one that ran and failed blocks, also when it failed under an earlier definition of the base
  (`failed_earlier`); none defined is a refusal), the newest status on
  `agent/<name>` that the app "DFX Agent" created `success` under the digest of that file (`green_of`; statuses of any
  other account or of an earlier definition do not count, and a device that names no app refuses; the aggregate
  `agent/ci` of the app `success` under that digest stands for all of them, `AGGREGATE`), `rights_denied`
  otherwise, whatever the workgroup's criteria say. On a base that declares migration series (`.agent/migrations.json`)
  the pull request's migrations are checked against the current tip of the base, in the pre-check and again right
  before the merge call (`migration_refusal`, ADR-855): a number the base took meanwhile, a number twice, a gap or a
  changed base migration is `merge_outdated` with the number to take, worded as the branch keeper's note
  (`keeper_migrations.merge_refusal`; a repair the review decides does not block) - also while no CI runs. On such a
  base the executor merges one pull request at a time per repository and base (`serialised`, a bounded wait, then a
  retryable `timeout`) and reads the gates and the migrations only once it holds that lock, so two merges of this
  executor's store never pass the check against the same tip (executors with separate stores are not serialised,
  ADR-855 section 1); a base that changed since the executor's first read is `merge_outdated` (`RETARGETED`).
  GitHub's refusals are passed on: `405` (not
  mergeable by GitHub's own rules - protection, required reviews or checks, conflicts) is `rights_denied` with GitHub's
  own message, the method asked for and, read after the refusal to report them (`base_rules`), the methods and
  approvals the base's rules require (`refusal_text`), `409` (the head moved) `merge_outdated`. A company account's
  GitHub App merges a pull request whose changes reach below `.github/workflows/` with a token that holds
  `workflows: write` (`_app_widens`, `ops.widened_client`, ADR-681 section 2).
  A release is refused by the hub, not here (`merge_release_base`, `agent_hub.operations.releases`, the pattern of
  ADR-983): the pre-check reads the pull request's branches (`merge_release.branches_of`, kept in its data as
  `BRANCHES`), the registration names the facts against the release branches the hub sends
  (`merge_release.release_names`, `merge_release.release_facts`), and the
  executor merges only while the branches right before the merge call are the ones the hub checked (`MOVED`,
  `merge_outdated` otherwise, also without them).
- `github.push` (`guarded_push`): with any merge rule of the workgroup a push onto the repository's default branch is
  refused (`branch_protected`): the default branch changes only through `github.merge`, so the rules cannot be bypassed.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import weakref
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.github import (
    access,
    app,
    approval_policy,
    checks_rule,
    events,
    keeper_migrations,
    migration_numbers,
    ops,
    pull_text,
    push,
    reach,
    review_rule,
)
from agent_runner.github.client import PER_PAGE, GitHubClient, GitHubError
from agent_runner.github.merge_release import BRANCHES, branches_of
from agent_runner.operations import drain, results
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.rules import protected
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.orgs.db import session as store_session
from agent_runner.profiles import check as profile_check
from agent_runner.reviews import criteria, store
from agent_runner.sessions.records import LocalSession

REVIEWS_SHOWN = 100
CHECKS_SHOWN = 1000
VERDICTS_SHOWN = 1000
"""The newest items one answer carries (the contract's bounds); `truncated` says that there were more."""
BODY_LENGTH = 65536
NAME_LENGTH = 1024
GOOD_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
BAD_STATUSES = frozenset({"failure", "error"})
OUTDATED = "The head of the pull request is no longer head_sha; read it again and decide on the new head."
RETARGETED = "The base branch of the pull request changed while the merge waited; read it again and merge again."
NOT_OPEN = "The pull request is not open, or it is a draft."
MOVED = (
    "The base or head branch of the pull request changed since the hub checked it; read it again and request the merge"
    " again."
)
REFUSED = (
    "GitHub refused the merge ({method}) by its own rules: {message}. Read the pull request, its checks and the rules"
    " of its base branch."
)
"""A `405` of the merge call: GitHub's own message (`client._message`, cut to `MESSAGE_LENGTH`, one line) and the
merge method that was asked for, so the task sees which rule or status refused; what the base's rules allow follows
(`ALLOWED`, `APPROVAL`), as measured after the refusal (`base_rules`)."""
MESSAGE_LENGTH = 1000
ALLOWED = (
    " The rules of the base branch allow the merge methods {allowed} ({rules}); request github.merge again with"
    ' "method" set to one of them.'
)
NONE_ALLOWED = (
    " The rules of the base branch allow no merge method ({rules}); a person with admin rights must allow one."
)
APPROVAL = (
    " The base branch's rules require {count} approving review(s) ({rules}); an approval is given only by a person with"
    " write access at GitHub, not by the account that opened the pull request."
)
METHODS = ("merge", "squash", "rebase")
"""GitHub's merge methods, in the order a refusal names the allowed ones (`ALLOWED`)."""
SETTING_OF = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}
SKIP_MARKER_RE = re.compile(r"\[(?:skip ci|ci skip|no ci|skip actions|actions skip)\]", re.IGNORECASE)
SKIP_TRAILER_RE = re.compile(r"^[ \t]*skip-checks[ \t]*:[ \t]*true[ \t]*$\n?", re.IGNORECASE | re.MULTILINE)
"""What would make GitHub start no workflow for the squash commit on the base (`[skip ci]` and the like, the trailer
`skip-checks: true`): `squash_text` leaves them out, so the base's push runs still start."""
REVIEW_STATE_RE = re.compile(r"^[A-Z_]{1,32}$")
WORD_RE = re.compile(r"^[a-z_]{1,32}$")


def _time(value: Any) -> str:
    return str(value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z")


async def _pull(github: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
    data = ops.obj(answer.data)
    head, base = ops.obj(data.get("head")), ops.obj(data.get("base"))
    return {
        "open": data.get("state") == "open" and data.get("merged") is not True and data.get("draft") is not True,
        "head_sha": ops.text(head.get("sha"), ops.SHA_RE),
        "base_ref": str(base.get("ref")),
        "title": str(data.get("title") or ""),
        "branches": branches_of(data, repo),
    }


def _review(item: object) -> tuple[dict[str, Any], tuple[str | None, str, str | None]] | None:
    try:
        data = ops.obj(item)
        user = data.get("user")
        login = ops.obj(user).get("login") if user is not None else None
        author = None if login is None else ops.text(login, ops.LOGIN_RE)
        state = ops.text(data.get("state"), REVIEW_STATE_RE)
        commit = None if data.get("commit_id") is None else ops.text(data.get("commit_id"), ops.SHA_RE)
        submitted = None if data.get("submitted_at") is None else ops.text(data.get("submitted_at"), ops.TIME_RE)
        number = ops.integer(data.get("id"))
    except GitHubError:
        return None
    body = str(data.get("body") or "")[:BODY_LENGTH]
    entry = {
        "id": number,
        "author": author,
        "state": state,
        "commit_id": commit,
        "submitted_at": submitted,
        "body": body,
    }
    return entry, (author, state, commit)


async def _reviews(github: GitHubClient, repo: str, number: int) -> list[tuple[dict[str, Any], Any]]:
    items = await github.items(f"/repos/{repo}/pulls/{number}/reviews")
    return [found for found in map(_review, items) if found is not None]


def checks_state(runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The one state of a head's checks (module docstring); the hub's own status `HUB_STATUS` is no check of the head
    and is left out."""
    statuses = [status for status in statuses if status["context"] != HUB_STATUS]
    if not runs and not statuses:
        return "none"
    failed = any(run["status"] == "completed" and run["conclusion"] not in GOOD_CONCLUSIONS for run in runs) or any(
        status["state"] in BAD_STATUSES for status in statuses
    )
    if failed:
        return "failure"
    waiting = any(run["status"] != "completed" for run in runs) or any(s["state"] == "pending" for s in statuses)
    return "pending" if waiting else "success"


async def checks_of(github: GitHubClient, repo: str, ref: str, *, suites: bool = False) -> dict[str, Any]:
    """The check runs and statuses of `ref` and their state, as `github.get_checks` answers them (a request per hundred
    check runs and one for the statuses; also the gate of `github.merge` and the `checks` of a brief
    `github.get_pull_request`). A commit can carry far more than a hundred check runs (every run of a workflow on
    `issue_comment` or `schedule` adds one to the default branch's tip, the head of its release pull request), so every
    page is read: a failed run on a later page must not leave the state `success`. The combined status is read with
    `per_page` 100; a commit with more status contexts than it lists (`total_count`) is `truncated` (ADR-871).
    `suites`: each run also names the ID of its check suite (`suite`, None when GitHub names none), for auto-merge's
    reading of the runs of the trusted lifecycle's `ignored_workflows` (`automerge.ran_state`); the answer of
    `github.get_checks` never carries it."""
    found_runs = await github.items(
        f"/repos/{repo}/commits/{ref}/check-runs", key="check_runs", max_pages=CHECKS_SHOWN // PER_PAGE
    )
    # the combined status lists 30 contexts unless asked for more (at most 100); `total_count` names them all
    status_answer = await github.request("GET", f"/repos/{repo}/commits/{ref}/status", params={"per_page": PER_PAGE})
    combined = ops.obj(status_answer.data)
    found_statuses = combined.get("statuses")
    if not isinstance(found_statuses, list):
        raise ops.invalid()
    total = combined.get("total_count")
    unseen = isinstance(total, int) and not isinstance(total, bool) and total > len(found_statuses)
    runs: list[dict[str, Any]] = [
        {
            "name": str(ops.obj(run).get("name"))[:NAME_LENGTH] or "check",
            "status": ops.text(ops.obj(run).get("status"), WORD_RE),
            "conclusion": None
            if ops.obj(run).get("conclusion") is None
            else ops.text(ops.obj(run).get("conclusion"), WORD_RE),
        }
        for run in found_runs
    ]
    if suites:
        for entry, raw in zip(runs, found_runs, strict=True):
            found = ops.obj(raw).get("check_suite")
            suite = found.get("id") if isinstance(found, dict) else None
            entry["suite"] = suite if type(suite) is int else None
    statuses = [
        {
            "context": str(ops.obj(item).get("context"))[:NAME_LENGTH] or "default",
            "state": ops.text(ops.obj(item).get("state"), WORD_RE),
        }
        for item in found_statuses
    ]
    truncated = len(runs) > CHECKS_SHOWN or len(statuses) > CHECKS_SHOWN or unseen
    return {
        "sha": ops.text(combined.get("sha"), ops.SHA_RE),
        "state": checks_state(runs, statuses),
        "check_runs": runs[:CHECKS_SHOWN],
        "statuses": statuses[:CHECKS_SHOWN],
        "truncated": truncated,
    }


async def _with_task_verdicts(
    ctx: OperationContext, local: list[store.Verdict], repo: str, number: int
) -> tuple[list[store.Verdict], bool]:
    """`local` with the verdicts of the session's task for the pull request that ran on another device of its workgroup
    (`results.task_verdicts`: a review subagent placed elsewhere, an earlier session of the task on another device),
    each once (by its operation), oldest first, and whether every verdict could be read: False when the hub could not be
    read, a registered verdict did not open, or one names no time in its signed header - the answer says so
    (`truncated`) instead of leaving out a verdict silently."""
    session = ctx.session
    known = {verdict.verdict_id for verdict in local}
    found = list(local)
    remote = await results.task_verdicts(
        ctx.context, ctx.context.pool, session.task_id, wg_id=session.wg_id, storage_key=ctx.env.storage_key
    )
    complete = remote.complete
    for item in remote.found:
        result = item.result
        if item.operation_id in known or str(result["repo"]).lower() != repo.lower() or result["number"] != number:
            continue
        try:
            at = datetime.fromisoformat(item.at.replace("Z", "+00:00"))
        except ValueError:
            complete = False  # a signed header always names its time (`crypto.event`): one without is not listed
            continue
        profile = result["profile"]
        found.append(
            store.Verdict(
                verdict_id=item.operation_id,
                session_id=item.session_id,
                task_id=session.task_id,
                head_sha=str(result["head_sha"]).lower(),
                outcome=str(result["outcome"]),
                profile=profile if isinstance(profile, str) else None,
                created_at=at,
            )
        )
        known.add(item.operation_id)
    return sorted(found, key=lambda verdict: (verdict.created_at, verdict.verdict_id)), complete


async def list_reviews(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo, number = str(ctx.params["repo"]), int(ctx.params["number"])
    pull = await _pull(github, repo, number)
    found = [entry for entry, _key in await _reviews(github, repo, number)]
    reach = await profile_check.reach(ctx.context.pool, ctx.session.id, ctx.session.parent_id)
    async with store_session(ctx.context.pool) as conn:
        verdicts = await store.verdicts(
            conn, ctx.session.wg_id, repo, number, ctx.session.task_id if reach == "task" else None
        )
    verdicts, complete = await _with_task_verdicts(ctx, verdicts, repo, number)
    return {
        "number": number,
        "head_sha": pull["head_sha"],
        "reviews": found[-REVIEWS_SHOWN:],
        "verdicts": [verdict.as_json(_time(verdict.created_at)) for verdict in verdicts[-VERDICTS_SHOWN:]],
        "truncated": len(found) > REVIEWS_SHOWN or len(verdicts) > VERDICTS_SHOWN or not complete,
    }


async def _draining(pool: Any, now: datetime) -> bool:
    """Whether a planned restart's drain holds operations now (`operations.drain`): a wait for checks ends then."""
    async with store_session(pool) as conn:
        found = await conn.execute("SELECT value FROM runner.sync_state WHERE key = %s", (drain.DRAIN_KEY,))
        row = await found.fetchone()
    return drain.holding(None if row is None else str(row[0]), now)


async def get_checks(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    """The checks of `ref` (`checks_of`); with `wait_seconds` (ADR-798 A1.5) the operation waits while they are
    `pending` for GitHub to tell the hub of a change of the commit's checks (`events.wait`; of the commit the last read
    named - a branch's head may move, and the wait follows it), reads them again after such an event or after the
    fallback time without one (`events.fallback_s`), and answers once they are no longer `pending`, the
    wait ran out (`wait_ended: timed_out`) or a planned restart began (`restart`; ask again) - with `waited_seconds`
    and `wait_ended` (`finished` for checks that finished). A commit without any check yet (`none`: right after a push
    GitHub has not created its suites) is waited for too, until a read after the fallback time still finds none
    (`no_checks`: the commit runs no CI). Its session learns of the answer with `operation.finished` as of every
    operation that ran longer than its call: waiting for checks costs no request while nothing changes."""
    repo, ref = str(ctx.params["repo"]), str(ctx.params["ref"])
    wait = float(ctx.params.get("wait_seconds", 0))
    if wait <= 0:
        return await checks_of(github, repo, ref)
    context, meter = ctx.context, github.meter
    start = github.wall()
    found, sha, since = await _read_checks(context, github, repo, ref)
    last_read = github.wall()
    ended, polled = "finished", False
    while found["state"] == "pending" or (found["state"] == "none" and not polled):
        now = github.wall()
        if now - start >= wait:
            ended = "timed_out"
            break
        if await _draining(context.pool, datetime.now(UTC)):
            ended = "restart"
            break
        due = last_read + events.fallback_s(context, repo) - now
        step = max(min(wait - (now - start), due, events.DRAIN_CHECK_S), 0.0)  # 0: the fallback time is due
        came = await events.wait(context, repo, sha, step, since)
        since = events.Since(None, since.sha)  # the read's window is checked: only this commit's events count
        if not came and github.wall() - last_read < events.fallback_s(context, repo):
            continue
        meter.webhook("woken_event" if came else "woken_poll")
        polled = not came  # a read after the fallback time: `none` now means the commit runs no CI
        found, sha, since = await _read_checks(context, github, repo, ref)
        last_read = github.wall()
    if ended == "finished" and found["state"] == "none":
        ended = "no_checks"
    return {**found, "waited_seconds": int(github.wall() - start), "wait_ended": ended}


async def _read_checks(
    context: Any, github: GitHubClient, repo: str, ref: str
) -> tuple[dict[str, Any], str, events.Since]:
    """One read of the checks of `ref` for a wait: the answer, the commit it names - a branch's may move between two
    reads, and the wait follows it - and what the next wait compares (`events.Since`)."""
    before = events.generation(context, repo)
    found = await checks_of(github, repo, ref)
    sha = str(found["sha"])
    return found, sha, events.Since(before, events.sha_generation(context, repo, sha))


async def _exact(
    github: GitHubClient,
    repo: str,
    number: int,
    head: str,
    failure: Callable[..., Exception],
    *,
    expected: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """The pull request (`_pull`) when it is open and no draft (`merge_unsupported`) and its head is exactly `head`
    (`merge_outdated`); with `expected` (the executor) also only while its branches are the ones the pre-check read and
    the hub checked (`branches_of`; `merge_outdated` with `MOVED` otherwise, also without them)."""
    pull = await _pull(github, repo, number)
    if not pull["open"]:
        raise failure("merge_unsupported", message=NOT_OPEN)
    if pull["head_sha"] != head:
        raise failure("merge_outdated", message=OUTDATED)
    if expected is not None and dict(expected) != pull["branches"]:
        raise failure("merge_outdated", message=MOVED)
    return pull


async def _decide(
    github: GitHubClient,
    *,
    pool: Any,
    session: LocalSession,
    settings: WorkgroupSettings,
    params: Any,
    failure: Callable[..., Exception],
    gate: Gate | None = None,
    expected: Mapping[str, Any] | None = None,
    read: dict[str, Any] | None = None,
) -> str:
    """Every check of the merge (module docstring); the base branch. `failure` is the exception class to raise;
    `expected`: the branches the hub checked (`_exact`); `read` takes the branches this read found."""
    repo, number, head = str(params["repo"]), int(params["number"]), str(params["head_sha"]).lower()
    pull = await _exact(github, repo, number, head, failure, expected=expected)
    if read is not None:
        read.update(pull["branches"])
    if protected(pull["base_ref"], settings.protected_branches):
        raise failure("branch_protected", message="The base branch of the pull request is protected.")
    wanted, separate = settings.merge_criteria, settings.separate_duties
    committers: frozenset[str] = frozenset()
    verdicts: tuple[store.Verdict, ...] = ()
    if separate or wanted.passed_verdicts > 0:
        shas = {
            str(ops.obj(item).get("sha")).lower()
            for item in await github.items(f"/repos/{repo}/pulls/{number}/commits")
        }
        async with store_session(pool) as conn:
            committers = frozenset(await store.committers(conn, session.wg_id, shas))
            verdicts = tuple(await store.verdicts(conn, session.wg_id, repo, number, kept=True))
    checks = await checks_of(github, repo, head) if wanted.checks_green or gate is not None else None
    state = None if checks is None else checks["state"]
    defined: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()
    version = ""
    found: tuple[Status, ...] = ()
    if checks is not None and gate is not None and gate.login is not None:
        defined, heavy, version = await required_checks(github, repo, pull["base_ref"])
        found = await statuses_of(github, repo, head) + await app_runs_of(github, repo, head)
        # ADR-889: a heavy check that did not run for the head is no missing check; one that ran counts, also red - and
        # one that failed under an earlier definition of the base keeps blocking until it passes under the current one
        failed = heavy & failed_earlier(found, gate.login, version)
        required = (defined - heavy) | (heavy & ran_of(found, gate.login, version)) | failed
        earlier = earlier_of(found, gate.login, version) - failed
        # the contexts of agent CI count only with the statuses of the controller's own app: a newer `success` of
        # another account on `agent/<name>` never hides a red status of the app (`own_states`)
        own = defined | {AGGREGATE}
        state = checks_state(
            [r for r in checks["check_runs"] if r["name"] not in earlier],
            [
                s
                for s in checks["statuses"]
                if s["context"] not in earlier and s["context"] not in own and s["context"] != HUB_STATUS
            ]
            + own_states(found, gate.login, own - earlier),
        )
    approvals: frozenset[str] = frozenset()
    if wanted.github_approvals > 0:
        approvals = criteria.approvals_of((key for _entry, key in await _reviews(github, repo, number)), head)
    facts = criteria.Facts(
        head_sha=head,
        session_id=session.id,
        verdicts=verdicts,
        committers=committers,
        checks_state=state,
        approvals=approvals,
    )
    refused = criteria.refusal(wanted, separate, facts)
    if refused is not None:
        raise failure("rights_denied", message=refused)
    if checks is not None and gate is not None:
        if gate.login is None:
            raise failure("rights_denied", message=GATE_NO_APP)
        if not defined:
            raise failure("rights_denied", message=GATE_UNDEFINED)
        # nothing required (every check heavy, none ran) and no check at all on the head: nothing to wait for
        if state != "success" and not (state == "none" and not required):
            raise failure("rights_denied", message=GATE.format(state=state))
        green = green_of(found, gate.login, version)
        missing = [] if AGGREGATE in green else sorted(required - green)
        if missing:
            raise failure("rights_denied", message=GATE.format(state=f"missing {', '.join(missing)}"))
    return str(pull["base_ref"])


async def required_checks(github: GitHubClient, repo: str, base_ref: str) -> tuple[frozenset[str], frozenset[str], str]:
    """`(defined, heavy, digest)`: the status contexts `agent/<name>` of every check that `.agent/ci.json` on the base
    branch defines (`ci.definition`), empty when the base has no such file or one that does not fit; those of its
    heavy checks (ADR-889: the gate requires one only when it ran for the head, `ran_of`); and the digest of that file
    (`definition.version_of`)."""
    from agent_runner.ci.definition import DefinitionError, parse, version_of  # noqa: PLC0415 - see gate_of
    from agent_runner.ci.github import read_definition  # noqa: PLC0415

    raw = await read_definition(github, repo, base_ref)
    version = version_of(raw)
    if raw is None:
        return frozenset(), frozenset(), version
    try:
        checks = parse(raw)
    except DefinitionError:
        return frozenset(), frozenset(), version
    return (
        frozenset(check.context for check in checks),
        frozenset(check.context for check in checks if check.heavy),
        version,
    )


def ran_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts that `login` posted any status for under the definition `version`: the checks that ran - or were
    started - for the head (ADR-889). A heavy check without one did not run and is not required."""
    from agent_runner.ci.definition import version_in  # noqa: PLC0415 - see gate_of

    return frozenset(
        status.context for status in statuses if status.creator == login and version_in(status.description) == version
    )


@dataclass(frozen=True)
class Status:
    """One commit status with its creator (None: GitHub named none)."""

    context: str
    state: str
    description: str
    creator: str | None


async def statuses_of(github: GitHubClient, repo: str, sha: str) -> tuple[Status, ...]:
    """Every status of `sha`, newest first, with its creator: `GET …/commits/{sha}/statuses` (the combined status of
    `checks_of` names no creator)."""
    found: list[Status] = []
    for item in await github.items(f"/repos/{repo}/commits/{sha}/statuses"):
        data = ops.obj(item)
        creator = data.get("creator")
        login = creator.get("login") if isinstance(creator, dict) else None
        found.append(
            Status(
                str(data.get("context")),
                str(data.get("state")),
                str(data.get("description") or ""),
                login if isinstance(login, str) else None,
            )
        )
    return tuple(found)


def _newest_first(run: dict[str, Any]) -> int:
    """The sort key of a check run, newest first: its ID negated (a run without a numeric ID, which GitHub never
    sends, sorts after every run with one, as the oldest)."""
    ident = run.get("id")
    return -ident if isinstance(ident, int) and not isinstance(ident, bool) else 0


async def app_runs_of(github: GitHubClient, repo: str, sha: str) -> tuple[Status, ...]:
    """Every check run on `sha` as a `Status`, newest first (ADR-871 section 10: agent CI reports as check runs):
    `success` only for a completed run that succeeded, `pending` while it runs, `failure` for a run that failed or
    timed out, `error` for one cancelled or ended otherwise (as the controller posts statuses); the definition's
    digest from the run's `external_id` in front of the description (`definition.stamped`), the creator the App's bot
    (`<slug>[bot]`). Read with `filter=all`: GitHub's default (`latest`) lists only the newest run per name, so a
    `failure` of an earlier definition would vanish once the check is judged again and ends cancelled; with every run
    the newest result per name decides, exactly as for statuses (`failed_earlier`, Review 2 of #900). A run's ID
    grows with its creation, so the runs are ordered by it, newest first, as GitHub lists statuses."""
    items = await github.items(
        f"/repos/{repo}/commits/{sha}/check-runs",
        key="check_runs",
        max_pages=CHECKS_SHOWN // PER_PAGE,
        query={"filter": "all"},
    )
    found: list[Status] = []
    for item in sorted((ops.obj(item) for item in items), key=_newest_first):
        data = item
        app_data = data.get("app")
        slug = app_data.get("slug") if isinstance(app_data, dict) else None
        external = data.get("external_id")
        conclusion = data.get("conclusion")
        # the conclusion carried as a status does: `failure` only for a result that failed, `error` for a run that was
        # cancelled or ended otherwise (no result, `failed_earlier`)
        if data.get("status") != "completed":
            state = "pending"
        else:
            state = {"success": "success", "failure": "failure", "timed_out": "failure"}.get(str(conclusion), "error")
        found.append(
            Status(
                str(data.get("name")),
                state,
                f"[{external}] " if isinstance(external, str) and external else "",
                f"{slug}[bot]" if isinstance(slug, str) else None,
            )
        )
    return tuple(found)


def green_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest status that `login` created is `success` under the definition `version`
    (`definition.stamped` in front of its description). A status of another account never counts, also when it is
    newer; a `success` of an earlier definition does not count either."""
    from agent_runner.ci.definition import version_in  # noqa: PLC0415 - see gate_of

    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login:
            newest.setdefault(status.context, status)
    return frozenset(
        context
        for context, status in newest.items()
        if status.state == "success" and version_in(status.description) == version
    )


def earlier_of(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest status that `login` created - of `login` alone, as in `own_states`, `green_of` and
    `failed_earlier` - is stamped with another definition than `version`: what a check or `agent/ci` of an earlier
    definition of the base left on the head (spec 16 section 18.1 step 3). The gate leaves them out of the state of the
    head's checks. A later status of another account on such a context changes nothing (Review 1 of #900: it made the
    app's earlier cancel count as a failure); a status of the app without a digest (`agent/migrations`) stays in."""
    from agent_runner.ci.definition import version_in  # noqa: PLC0415 - see gate_of

    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login:
            newest.setdefault(status.context, status)
    return frozenset(
        context for context, status in newest.items() if version_in(status.description) not in (None, version)
    )


def own_states(statuses: tuple[Status, ...], login: str, contexts: frozenset[str]) -> list[dict[str, Any]]:
    """The newest status `login` created on each of `contexts`, as `checks_state` reads a status: the state of agent
    CI's contexts (`agent/<name>`, `agent/ci`) by the controller's own app alone - a status of another account on them
    neither turns them green nor red (Review 2 of #895)."""
    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login and status.context in contexts:
            newest.setdefault(status.context, status)
    return [{"context": context, "state": status.state} for context, status in sorted(newest.items())]


def failed_earlier(statuses: tuple[Status, ...], login: str, version: str) -> frozenset[str]:
    """The contexts whose newest result that `login` created - its newest `success` or `failure` - is `failure` under
    another definition than `version`: a check that ran on the head and failed (`failed`, `timed_out`) before the base
    changed its `.agent/ci.json` (ADR-889). A changed definition does not make the head's code pass: for a heavy check
    of the current definition the gate keeps such a status in the state of the head's checks and requires the check
    until it runs again and passes under the current digest. A later `pending` or `error` (queued, superseded,
    stopped, cancelled) is no result, so it neither hides nor is the failure (Review 2 of #895); a check run that was
    cancelled is `error`, not `failure` (`app_runs_of`)."""
    from agent_runner.ci.definition import version_in  # noqa: PLC0415 - see gate_of

    newest: dict[str, Status] = {}
    for status in statuses:
        if status.creator == login and status.state in ("success", "failure"):
            newest.setdefault(status.context, status)
    return frozenset(
        context
        for context, status in newest.items()
        if status.state == "failure" and version_in(status.description) not in (None, version)
    )


AGGREGATE = "agent/ci"
"""The aggregate status of all checks of a head (`ci.aggregate.CONTEXT`): `success` only when every check that
ran passed and every light check of the definition it is stamped with has a run that passed
(`controller.Head.summary`), so under the base's current digest it stands for every required check (a repository whose
setting `statuses` is `aggregate` posts no `agent/<name>`)."""
HUB_STATUS = "agent/hub"
"""The status the hub's pull request orchestration writes with its explanation of a head (ADR-1661 step 5): no check
of the head, so the gate never counts it."""
GATE = (
    "This repository's merges need green checks of agent CI on head_sha, and they are {state}; wait for the checks or"
    " fix them."
)
GATE_UNDEFINED = (
    "This repository's merges need green checks of agent CI, and its base branch defines none in a valid"
    " .agent/ci.json; define them there first."
)
GATE_NO_APP = (
    "This repository's merges need green checks of agent CI, and the CI controller of this device has not named the"
    " app that posts them yet; try again shortly or ask the operator."
)


@dataclass(frozen=True)
class Gate:
    """The merge gate of agent CI for one repository: `login` is the account whose statuses count (`<slug>[bot]` of
    the app "DFX Agent" the controller named, `ci.tasks.checks_login`), None while it has named none."""

    login: str | None


def gate_of(context: Any, repo: str) -> Gate | None:
    """The merge gate of agent CI for `repo` on this device (`ci.tasks.gated`, spec 16 section 18.1 step 7); off (None)
    without a home (tests) and by default."""
    from agent_runner.ci.tasks import checks_login, gated  # noqa: PLC0415 - the CI area imports the work VMs

    home = getattr(getattr(context, "config", None), "home", None)
    if not isinstance(home, Path) or not gated(home, repo):
        return None
    return Gate(checks_login(context))


DIRECT_PUSH = (
    "This workgroup has merge rules: its default branch changes only through github.merge of a pull request. Push to"
    " another branch and open a pull request."
)


async def guarded_push(request: PrecheckRequest) -> PrecheckResult:
    """`github.push`: the push pre-check, and with merge rules of the workgroup no push onto the repository's default
    branch (it would bypass the rules, ADR-094 section 6)."""
    found = await push.check(request)
    settings = request.settings
    if criteria.active(settings.merge_criteria, settings.separate_duties):
        repo = str(request.params["repo"])
        async with access.client(request) as github:
            data = await access.repository(github, repo)
        if request.params["branch"] == data.get("default_branch"):
            raise CheckFailed("branch_protected", message=DIRECT_PUSH)
    return found


def gate_reads(settings: WorkgroupSettings, gate: Gate | None, repo: str | None = None) -> frozenset[str]:
    """What `_decide` reads beyond the pull request for a company account's App (ADR-681 section 2): the commits and
    reviews of the pull request (`pull_requests`) for separate duties, verdicts and GitHub approvals; the check runs
    and the status (`checks`, `statuses`) for green checks and agent CI's gate; for a `repo` the review rule may apply
    to (`review_serves`) its files and comments (`REVIEW_READS`); for every `repo` the head's check runs and workflow
    runs of the light-check rule (`LIGHT_READS`)."""
    wanted = settings.merge_criteria
    found: set[str] = set(LIGHT_READS) if repo is not None else set()
    if settings.separate_duties or wanted.passed_verdicts > 0 or wanted.github_approvals > 0:
        found.add("pull_requests")
    if wanted.checks_green or gate is not None:
        found.update(("checks", "statuses"))
    if repo is not None and review_serves(repo):
        found.update(REVIEW_READS)
    return frozenset(found)


LIGHT_READS = frozenset({"pull_requests", "checks", "actions"})
"""What the light-check rule reads besides `contents` (`checks_rule.refusal`): the pull request, the head's check runs
and its workflow runs."""
REVIEW_READS = frozenset({"pull_requests", "issues"})
"""What the review rule reads besides `contents` (`review_rule.read_sync`): the pull request, its files and commits,
and its comments."""


def review_serves(repo: str) -> bool:
    """Whether the review rule may apply to `repo`: the approval policy serves it, or the policy does not load (the
    rule then refuses, and its reads are asked for)."""
    try:
        return approval_policy.load().serves(repo)
    except approval_policy.PolicyInvalid:
        return True


MIGRATION_READS = frozenset({"pull_requests"})
"""What the migration check reads besides `contents`: the pull request's files (`pulls/{n}/files`); the base's
declaration and directories are `contents`, which every merge token holds. The client of every caller of
`migration_refusal` reads it: the gates' reads of every merge hold it through `LIGHT_READS`, auto-merge's facts client
through `automerge.READS`."""


TRY_LOCK = "SELECT pg_try_advisory_lock(hashtext('runner.github.merge'), hashtext(%s))"
UNLOCK = "SELECT pg_advisory_unlock(hashtext('runner.github.merge'), hashtext(%s))"
LOCK_WAIT_S = 120.0
"""How long a merge waits for the merge before it on the same base (`serialised`) before it gives up, retryable."""
LOCK_POLL_S = 0.5
BUSY = (
    "Another merge onto {base} is still running after two minutes; the platform tries again, and you may request the"
    " merge again later."
)
_HERE: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()
"""The in-process lock per key and event loop, in front of the store's lock: a merge waiting for another one holds no
store connection."""


def lock_key(repo: str, base_ref: str) -> str:
    return f"{repo.lower()}\n{base_ref}"


def here(key: str) -> asyncio.Lock:
    """The in-process lock of `key` in the running event loop."""
    return _HERE.setdefault(asyncio.get_running_loop(), {}).setdefault(key, asyncio.Lock())


async def _try(conn: Any, key: str) -> bool:
    found = await (await conn.execute(TRY_LOCK, (key,))).fetchone()
    return bool(found and found[0])


def _busy(base_ref: str) -> OperationFailed:
    # `timeout`, not `merge_outdated`: nothing about the pull request is wrong, and auto-merge counts no refusal for it
    return OperationFailed("timeout", retryable=True, retry_after=LOCK_POLL_S, message=BUSY.format(base=base_ref))


@contextlib.asynccontextmanager
async def serialised(pool: Any, key: str, base_ref: str) -> AsyncIterator[None]:
    """One merge of this executor at a time per repository and base (`lock_key`; ADR-855 section 1): the in-process
    lock (`here`), then the store's session advisory lock (`TRY_LOCK`), polled - each wait bounded by `LOCK_WAIT_S`,
    then a retryable `timeout` (`BUSY`). Only the merge that holds both uses a store connection (autocommit), and no
    store transaction stays open across GitHub's calls. Letting go never raises (`_let_go`): the block's own outcome -
    a refusal, GitHub's answer or the merge - is what the operation answers; when the unlock fails, the connection is
    closed, which releases the lock. Merges of executors with separate stores are not serialised against each other."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOCK_WAIT_S
    lock = here(key)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=LOCK_WAIT_S)
    except TimeoutError:
        raise _busy(base_ref) from None
    try:
        async with pool.connection() as conn:
            await conn.set_autocommit(True)
            held = False
            try:
                while not await _try(conn, key):
                    if loop.time() >= deadline:
                        raise _busy(base_ref)
                    await asyncio.sleep(LOCK_POLL_S)
                held = True
                yield
            finally:
                await _let_go(conn, key, held)
    finally:
        lock.release()


async def _let_go(conn: Any, key: str, held: bool) -> None:
    """Unlock `key` (when `held`) and give the connection back as the store hands it out (autocommit off); on any
    failure close it instead - a closed connection holds no lock and the pool drops it. Never raises."""
    try:
        if held:
            await conn.execute(UNLOCK, (key,))
        await conn.set_autocommit(False)
    except Exception:
        with contextlib.suppress(Exception):
            await conn.close()


async def _declares(github: GitHubClient, repo: str, base_ref: str) -> bool:
    """The base declares migration series that fit (`migration_refusal` checks nothing otherwise)."""
    try:
        return bool(await migration_numbers.read_series(github, repo, base_ref))
    except migration_numbers.SeriesError:
        return False


async def _assessed(github: GitHubClient, repo: str, number: int, base_ref: str, series: Any) -> str | None:
    """The refusal of the migration check (`keeper_migrations.merge_refusal`) for the series the base declares."""
    reader = migration_numbers.Reader(github, declared={(repo.lower(), base_ref): series})
    found = await reader.inputs(repo, number, base_ref)
    if not found:  # the pull request touches no migration directory
        return None
    assessment = migration_numbers.assess(
        found.series, found.base, found.changes, requires=found.requires, released=found.released
    )
    return keeper_migrations.merge_refusal(found, assessment, base_ref)


async def migration_refusal(github: GitHubClient, *, repo: str, number: int, base_ref: str) -> str | None:
    """The migration check of the merge (ADR-855): the pull request's new and changed migrations against the file names
    of each series directory on the current tip of `base_ref` (`migration_numbers.assess`, the check of the status
    `agent/migrations`), read at the merge, so it holds whether or not any CI ran. A base that declares no series, or a
    declaration that does not fit (the static check of the base reports that one; refusing here would also refuse its
    fix), checks nothing. `github` reads the declaration and the pull request's files: every caller's client reads
    `MIGRATION_READS` (the gates' client of every merge through `LIGHT_READS`, auto-merge's through its `READS`)."""
    try:
        series = await migration_numbers.read_series(github, repo, base_ref)
    except migration_numbers.SeriesError:
        return None
    if not series:
        return None
    return await _assessed(github, repo, number, base_ref, series)


async def text_refusal(github: GitHubClient, repo: str, number: int, failure: Callable[..., Exception]) -> None:
    """The text check of the merge (module docstring): the pull request's current title and text under the binding
    rule of its repository (`pull_text.broken_of`, CONTRIBUTING.md "Pull request text"); `rights_denied` with
    `comment_rules=<codes>` and the fix when they break it, also for a text edited on GitHub outside the platform. A
    rule or file list that does not read raises its `GitHubError` (no merge without the check)."""
    broken = await pull_text.broken_of(github, repo, number)
    if broken:
        raise failure("rights_denied", message=pull_text.merge_message(broken))


async def merge_check(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check (module docstring); its data carries the pull request's branches (`BRANCHES`, `branches_of`): the
    registration names the release facts from them (`release_facts`) and the executor compares them again right before
    the merge call (`_exact`)."""
    repo, number = str(request.params["repo"]), int(request.params["number"])
    gate = gate_of(request.context, repo)
    reads = gate_reads(request.settings, gate, repo)
    branches: dict[str, Any] = {}
    with app.reading(*reads):
        async with access.client(request) as github:
            try:
                base_ref = await _decide(
                    github,
                    pool=request.context.pool,
                    session=request.session,
                    settings=request.settings,
                    params=request.params,
                    failure=CheckFailed,
                    gate=gate,
                    read=branches,
                )
                refused = await migration_refusal(github, repo=repo, number=number, base_ref=base_ref)
                await text_refusal(github, repo, number, CheckFailed)
                head = str(request.params["head_sha"]).lower()
                await review_rule.refusal(github, repo, number, head=head, base_ref=base_ref, failure=CheckFailed)
                await checks_rule.refusal(github, repo, number, head=head, failure=CheckFailed)
            except GitHubError as error:
                if error.kind == "not_found":
                    raise CheckFailed("not_found", message="The pull request does not exist.") from None
                denied = reach.forbidden(github, repo, error)  # the cause and next step of the repository check
                if denied is not None:
                    raise denied from None
                raise CheckFailed("upstream_error", message="GitHub could not be read for the merge.") from None
    if refused is not None:
        raise CheckFailed("merge_outdated", message=refused)
    return PrecheckResult(data={BRANCHES: branches})


async def _app_widens(github: GitHubClient, repo: str, number: int, head_sha: str) -> bool:
    """Whether a company account's App merges a pull request whose changes reach below `.github/workflows/` (GitHub
    refuses that merge without `workflows: write`, ADR-681 section 2): its base ref (`GET /repos/{r}/pulls/{n}`) to
    the head (`push.workflows_between`). No request for any other client."""
    if github.company_app is None:
        return False
    base = ops.obj(ops.obj((await github.request("GET", f"/repos/{repo}/pulls/{number}")).data).get("base")).get("ref")
    return await push.workflows_between(github, repo, base if isinstance(base, str) and base else None, head_sha)


async def merge(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    """The executor: the gates (`_decide`), the rules and the migration check read with a client that also reads what
    they need (`gate_reads`, never empty: every merge reads its light checks), the merge itself goes with the
    operation's client (`contents: write`)."""
    async with store_session(ctx.context.pool) as conn:
        current = await workgroup_settings.load(conn, ctx.env.storage_key, ctx.operation.wg_id)
    repo, number = str(ctx.params["repo"]), int(ctx.params["number"])
    gate = gate_of(ctx.context, repo)
    reads = gate_reads(current, gate, repo)
    async with contextlib.AsyncExitStack() as stack:
        stack.enter_context(app.reading(*reads))
        reader = await stack.enter_async_context(ops.data_client(ctx.context, ctx.operation, ctx.data))
        expected = ctx.data.get(BRANCHES) or {}  # without the pre-check's branches nothing matches: no merge

        async def decide() -> str:
            found = await _decide(
                reader,
                pool=ctx.context.pool,
                session=ctx.session,
                settings=current,
                params=ctx.params,
                failure=OperationFailed,
                gate=gate,
                expected=expected,
            )
            await text_refusal(reader, repo, number, OperationFailed)  # a text edited while the merge waited
            # the A38 reviews of exactly this head, read again right before the call (a Review 2 posted meanwhile)
            head = str(ctx.params["head_sha"]).lower()
            await review_rule.refusal(reader, repo, number, head=head, base_ref=found, failure=OperationFailed)
            # the light checks of exactly this head, read again right before the call (a run that failed meanwhile)
            await checks_rule.refusal(reader, repo, number, head=head, failure=OperationFailed)
            return found

        base_ref = str((await _pull(reader, repo, number))["base_ref"])
        if not await _declares(reader, repo, base_ref):
            if await decide() != base_ref:  # retargeted since the first read, maybe onto a base with series
                raise OperationFailed("merge_outdated", message=RETARGETED)
            return await _put(ctx, github, repo, number)
        done: dict[str, Any] | None = None
        try:
            # one merge onto this base at a time: the gates and the migration check are read once the lock is held,
            # so neither a verdict nor a number another merge brought while this one waited is missed
            async with serialised(ctx.context.pool, lock_key(repo, base_ref), base_ref):
                if await decide() != base_ref:
                    raise OperationFailed("merge_outdated", message=RETARGETED)
                refused = await migration_refusal(reader, repo=repo, number=number, base_ref=base_ref)
                if refused is not None:  # the base took a number since the pre-check (another merge)
                    raise OperationFailed("merge_outdated", message=refused)
                done = await _put(ctx, github, repo, number)
        except Exception:
            if done is None:
                raise
            # merged: a failure while the lock is let go (the pool) does not make a merge that happened a failure
        assert done is not None
        return done


@contextlib.contextmanager
def _own_permissions() -> Iterator[None]:
    """Clients opened in the block read nothing of what the gates read (`app.READING` empty): the merge call runs while
    the gates' reading scope is open (under the lock of `serialised`), and its widened token holds only the type's
    permissions and `workflows` (ADR-681 section 2)."""
    token = app.READING.set(frozenset())
    try:
        yield
    finally:
        app.READING.reset(token)


@dataclass(frozen=True)
class BaseRules:
    """What the base branch allows for a merge (`base_rules`): `methods` in the order of `METHODS`, `limits` the rules
    that take a method away (`ruleset <id>`, `repository settings`), `approvals` the highest number of approving reviews
    a ruleset requires and `approvers` the rulesets that require any."""

    methods: tuple[str, ...]
    limits: tuple[str, ...]
    approvals: int
    approvers: tuple[str, ...]


async def base_rules(github: GitHubClient, repo: str, base_ref: str) -> BaseRules:
    """The merge methods and approvals the rules of `base_ref` demand: every active rule of type `pull_request` of the
    branch (`GET /repos/{r}/rules/branches/{branch}`; a `404` - no rulesets - limits nothing) narrows the methods to its
    `allowed_merge_methods`, and the repository's settings (`allow_merge_commit`, `allow_squash_merge`,
    `allow_rebase_merge` of `GET /repos/{r}`; a setting GitHub does not show limits nothing) take away what they
    switch off. Only measured, for the text of a refusal (`refusal_text`): it ignores the bypass actors of a ruleset,
    so it never refuses or changes a merge itself."""
    allowed = set(METHODS)
    limits: list[str] = []
    approvals, approvers = 0, []
    try:
        items = await github.items(f"/repos/{repo}/rules/branches/{base_ref}")
    except GitHubError as error:
        if error.kind != "not_found":
            raise
        items = []
    for item in items:
        rule = ops.obj(item)
        found = rule.get("parameters")
        parameters = found if isinstance(found, dict) else {}
        if rule.get("type") != "pull_request":
            continue
        name = f"ruleset {rule.get('ruleset_id')}"
        methods = parameters.get("allowed_merge_methods")
        if isinstance(methods, list) and allowed - set(methods):
            allowed &= set(methods)
            limits.append(name)
        count = parameters.get("required_approving_review_count")
        if isinstance(count, int) and not isinstance(count, bool) and count > 0:
            approvals = max(approvals, count)
            approvers.append(name)
    data = ops.obj((await github.request("GET", f"/repos/{repo}")).data)
    off = {method for method, key in SETTING_OF.items() if data.get(key) is False}
    if allowed & off:
        allowed -= off
        limits.append("repository settings")
    return BaseRules(
        tuple(method for method in METHODS if method in allowed),
        tuple(dict.fromkeys(limits)),
        approvals,
        tuple(dict.fromkeys(approvers)),
    )


def _clean(text: str) -> str:
    """`text` without skip markers (`SKIP_MARKER_RE`, `SKIP_TRAILER_RE`), trailing spaces or blank ends."""
    stripped = SKIP_TRAILER_RE.sub("", SKIP_MARKER_RE.sub("", text))
    return "\n".join(line.rstrip() for line in stripped.strip().splitlines())


def squash_text(title: str, number: int, messages: list[str]) -> tuple[str, str]:
    """The squash commit's title and message as GitHub writes them for a squash of a pull request, the convention of
    the squash-only bases: the pull request's title with ` (#<n>)`, then `* ` and the message of each of its commits,
    oldest first, a blank line between them - without any skip marker, so the push of the base starts its workflows
    (`SKIP_MARKER_RE`, `SKIP_TRAILER_RE`)."""
    head = " ".join(_clean(title).split()) or f"Pull request {number}"
    body = "\n\n".join(f"* {message}" for message in map(_clean, messages) if message)
    return f"{head} (#{number})", body


def refusal_text(method: str, message: str, rules: BaseRules | None) -> str:
    """The refusal of a `405` (`REFUSED`): GitHub's own message on one line, at most `MESSAGE_LENGTH` characters, and
    what the base's rules allow as `base_rules` measured them after the refusal (None: they could not be read) - the
    allowed methods when `method` is not among them (`ALLOWED`, `NONE_ALLOWED`) and the approvals (`APPROVAL`)."""
    said = " ".join(message.split())[:MESSAGE_LENGTH].rstrip(". ") or "GitHub gave no reason"
    text = REFUSED.format(method=method, message=said)
    if rules is None:
        return text
    limits = ", ".join(rules.limits) or "no rule names one"
    if not rules.methods:
        text += NONE_ALLOWED.format(rules=limits)
    elif method not in rules.methods:
        text += ALLOWED.format(allowed=", ".join(rules.methods), rules=limits)
    if rules.approvals:
        text += APPROVAL.format(count=rules.approvals, rules=", ".join(rules.approvers))
    return text


async def _measured(github: GitHubClient, repo: str, number: int) -> BaseRules | None:
    """The rules of the pull request's base (`base_rules`) for the text of a refusal; None when GitHub does not answer
    them (the refusal then carries GitHub's message alone)."""
    try:
        return await base_rules(github, repo, (await _pull(github, repo, number))["base_ref"])
    except GitHubError:
        return None


async def _put(ctx: OperationContext, github: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    """The merge call: `PUT …/pulls/{n}/merge` at exactly `head_sha` with the caller's `method` (default `merge`; a
    squash with `squash_text`), GitHub's refusals passed on with GitHub's message and what the base allows
    (`refusal_text`, module docstring)."""
    method = str(ctx.params.get("method", "merge"))
    body = {"sha": str(ctx.params["head_sha"]).lower(), "merge_method": method}
    if method == "squash":
        title = (await _pull(github, repo, number))["title"]
        commits = await github.items(f"/repos/{repo}/pulls/{number}/commits")
        messages = [str(ops.obj(ops.obj(item).get("commit")).get("message") or "") for item in commits]
        body["commit_title"], body["commit_message"] = squash_text(title, number, messages)
    path = f"/repos/{repo}/pulls/{number}/merge"
    try:
        if await _app_widens(github, repo, number, body["sha"]):  # a company account's App: `workflows` (ADR-681)
            with _own_permissions():
                async with ops.widened_client(ctx.context, ctx.operation, ctx.data, "workflows") as wide:
                    answer = await wide.request("PUT", path, body=body)
        else:
            answer = await github.request("PUT", path, body=body)
    except GitHubError as error:
        if error.status == 405:
            rules = await _measured(github, repo, number)
            raise OperationFailed("rights_denied", message=refusal_text(method, error.message, rules)) from None
        if error.status == 409:
            raise OperationFailed("merge_outdated", message=OUTDATED) from None
        raise
    data = ops.obj(answer.data)
    if data.get("merged") is not True:
        raise ops.invalid()
    return {"merged": True, "sha": ops.text(data.get("sha"), ops.SHA_RE), "number": number}
