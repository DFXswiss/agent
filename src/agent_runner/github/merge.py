"""Reviews, checks and the merge of a pull request (KOR-51, ADR-094 sections 4-6; 03-api.md section 9).

- `github.list_reviews`: the head and GitHub's reviews from the hub's mirror while it keeps them current (`mirror`,
  ADR-2032 S9c), else `GET /repos/{r}/pulls/{n}` (the head) and `GET …/pulls/{n}/reviews` (GitHub's reviews, the
  newest `REVIEWS_SHOWN`; bodies cut to the contract's length), and the platform verdicts this device knows for the
  pull request (the newest `VERDICTS_SHOWN`; `truncated` when either list had more) within the session's reach (its
  task for reach `task`, its workgroup otherwise; `reviews.store`), and every verdict of the session's task for the pull
  request that ran on another device of its workgroup (`results.task_verdicts`, from the hub's registration of the
  task's operations and their signed results: a review subagent placed on another device, an earlier session of the
  task elsewhere), each once; `truncated` also when such verdicts could not all be read (the hub did not answer, or a
  registered verdict did not open), so a missing verdict is never silent.
- `github.get_checks`: the hub's mirror while it keeps the checks current (`mirror.checks`, ADR-2032 S9d), else
  `GET …/commits/{ref}/check-runs` (every page, up to `CHECKS_SHOWN` runs; a commit with more is
  an `invalid_response`, so no run beyond the first page is ever missed, ADR-692) and `GET …/commits/{ref}/status` of
  the commit `ref` names: every check run `{name, status, conclusion}` and the newest status per context
  `{context, state}` (at most `CHECKS_SHOWN` each, `truncated`) and one `state`: `failure` when a finished run or a
  status failed (a conclusion other than `success`, `neutral` or `skipped`; a status `failure` or `error`), else
  `pending` while one is not finished, else `success`, and `none` without any. With `wait_seconds` (at most 1800,
  ADR-798 A1.5) it waits while the state is `pending` for an event of GitHub's webhooks on the commit's checks, and
  answers once they finished (`get_checks`).
- `github.merge` (the pre-check only; ADR-1905: the operation is the hub's merge request, whose executor merges, and
  the device's executor `merge_answer` returns the hub's answer and writes nothing): the pull request is open, no
  draft and its head is `head_sha`
  (`merge_outdated` otherwise), its base branch is not protected by the workgroup (`branch_protected`), and the
  workgroup's merge criteria and separation of duties hold (`reviews.criteria`, `rights_denied` with the sentence
  of the first criterion not met), and the pull request's current title and text keep the binding rule of its
  repository (`text_refusal`, `pull_text`, CONTRIBUTING.md "Pull request text": `rights_denied` with
  `comment_rules=<codes>` and the fix, also for a text edited on GitHub outside the platform; a rule or file list that
  does not read refuses). These are early answers to the session only: the hub's executor revalidates the merge at
  exactly the pinned head before its single write (ADR-1660 section 4). Which A38 reviews, which Review 2 model and
  which light checks a merge needs (ADR-1153, decision 10) the pre-check no longer judges (WP-29c, items RG-02 and RG-03
  of ADR-1932): the hub decides them alone - its merge executor assesses the kept facts of exactly the pinned head
  (`agent_hub.mergepolicy.assess`: `release_reviews`, Review 1 and Review 2 through the guard's facts with the model
  the hub decided, and the light checks folded into `checks`), and refuses with its reason. A
  repository named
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
  the pull request's migrations are checked against the current tip of the base in the pre-check (`migration_refusal`,
  ADR-855): a number the base took meanwhile, a number twice, a gap or a changed base migration is `merge_outdated` with
  the number to take, worded as the former branch keeper's note (`migration_note.merge_refusal`; a repair the review
  decides does not block) - also while no CI runs. `serialised` (one merge per repository and base of this store) was
  the lock of the device's auto-merge path (`automerge`), which WP-29a (RG-04) removed; only the parity copy of that
  path (`tests/platform/hub/automerge/rules/device_original.py`) still takes it.
  A release is refused by the hub, not here (`merge_release_base`, `agent_hub.operations.releases`, the pattern of
  ADR-983): the pre-check reads the pull request's branches (`merge_release.branches_of`, kept in its data as
  `BRANCHES`), and the registration names the facts against the release branches the hub sends
  (`merge_release.release_names`, `merge_release.release_facts`).
- `github.push` (`guarded_push`): with any merge rule of the workgroup a push onto the repository's default branch is
  refused (`branch_protected`): the default branch changes only through `github.merge`, so the rules cannot be bypassed.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import weakref
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner.github import (
    access,
    app,
    events,
    migration_note,
    migration_numbers,
    mirror,
    ops,
    pull_text,
    push,
    reach,
)
from agent_runner.github.client import PER_PAGE, GitHubClient, GitHubError
from agent_runner.github.merge_release import BRANCHES, branches_of
from agent_runner.operations import drain, results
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
NOT_OPEN = (
    "The pull request is not open, or it is a draft, which no session merges. A person merges a draft with their own"
    " GitHub account: on the pull request's page at agent.dfx.swiss, or with `agent-platform pr merge"
    " <owner/name#number> --own-account`."
)
REVIEW_STATE_RE = re.compile(r"^[A-Z_]{1,32}$")
WORD_RE = re.compile(r"^[a-z_]{1,32}$")


def _time(value: Any) -> str:
    return str(value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z")


async def _pull(github: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
    data = ops.obj(answer.data)
    head, base = ops.obj(data.get("head")), ops.obj(data.get("base"))
    base_ref = base.get("ref")
    if not isinstance(base_ref, str) or not base_ref:
        raise ops.invalid()  # a base that does not read fails closed: the merge's checks read the rules of its base
    return {
        "open": data.get("state") == "open" and data.get("merged") is not True and data.get("draft") is not True,
        "head_sha": ops.text(head.get("sha"), ops.SHA_RE),
        "base_ref": base_ref,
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


def _review_entries(items: list[Any]) -> list[tuple[dict[str, Any], Any]]:
    return [found for found in map(_review, items) if found is not None]


async def _reviews(github: GitHubClient, repo: str, number: int) -> list[tuple[dict[str, Any], Any]]:
    return _review_entries(await github.items(f"/repos/{repo}/pulls/{number}/reviews"))


def checks_state(runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The one state of a head's checks (module docstring); the hub's own statuses `HUB_STATUSES` are no checks of the
    head and are left out."""
    statuses = [status for status in statuses if status["context"] not in HUB_STATUSES]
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
    found_runs = [run for run in found_runs if not is_display(run)]  # the hub's shown runs are no checks (ADR-3794)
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


async def session_checks(ctx: OperationContext, github: GitHubClient, repo: str, ref: str) -> dict[str, Any]:
    """The checks of `ref` as `checks_of` answers them, from the hub's mirror while it keeps them current (`mirror`,
    ADR-2032 S9d), else from GitHub."""
    kept = await mirror.checks(mirror.Asker(ctx, github), repo, ref)
    if kept is None:
        return await checks_of(github, repo, ref)
    sha = ops.text(kept.get("head_sha"), ops.SHA_RE)
    github.saw_commit(repo, sha)
    runs = [{**ops.obj(run), "name": str(ops.obj(run).get("name"))[:NAME_LENGTH]} for run in kept["check_runs"]]
    statuses = [
        {**ops.obj(status), "context": str(ops.obj(status).get("context"))[:NAME_LENGTH] or "default"}
        for status in kept["statuses"]
    ]
    state = checks_state(runs, statuses)
    return {"sha": sha, "state": state, "check_runs": runs, "statuses": statuses, "truncated": False}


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
    kept = await mirror.pull(mirror.Asker(ctx, github), repo, number)
    head = ops.text(kept["head"]["sha"], ops.SHA_RE) if kept else (await _pull(github, repo, number))["head_sha"]
    listed = None if kept is None else await mirror.reviews(mirror.Asker(ctx, github), repo, number)
    items = await github.items(f"/repos/{repo}/pulls/{number}/reviews") if listed is None else listed
    found = [entry for entry, _key in _review_entries(items)]
    reach = await profile_check.reach(ctx.context.pool, ctx.session.id, ctx.session.parent_id)
    async with store_session(ctx.context.pool) as conn:
        verdicts = await store.verdicts(
            conn, ctx.session.wg_id, repo, number, ctx.session.task_id if reach == "task" else None
        )
    verdicts, complete = await _with_task_verdicts(ctx, verdicts, repo, number)
    return {
        "number": number,
        "head_sha": head,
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
    """The checks of `ref` (`session_checks`); with `wait_seconds` (ADR-798 A1.5) the operation waits while they are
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
        return await session_checks(ctx, github, repo, ref)
    context, meter = ctx.context, github.meter
    start = github.wall()
    found, sha, since = await _read_checks(ctx, github, repo, ref)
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
        found, sha, since = await _read_checks(ctx, github, repo, ref)
        last_read = github.wall()
    if ended == "finished" and found["state"] == "none":
        ended = "no_checks"
    return {**found, "waited_seconds": int(github.wall() - start), "wait_ended": ended}


async def _read_checks(
    ctx: OperationContext, github: GitHubClient, repo: str, ref: str
) -> tuple[dict[str, Any], str, events.Since]:
    """One read of the checks of `ref` for a wait: the answer, the commit it names - a branch's may move between two
    reads, and the wait follows it - and what the next wait compares (`events.Since`)."""
    context = ctx.context
    before = events.generation(context, repo)
    found = await session_checks(ctx, github, repo, ref)
    sha = str(found["sha"])
    return found, sha, events.Since(before, events.sha_generation(context, repo, sha))


async def _exact(
    github: GitHubClient, repo: str, number: int, head: str, failure: Callable[..., Exception]
) -> dict[str, Any]:
    """The pull request (`_pull`) when it is open and no draft (`merge_unsupported`) and its head is exactly `head`
    (`merge_outdated`)."""
    pull = await _pull(github, repo, number)
    if not pull["open"]:
        raise failure("merge_unsupported", message=NOT_OPEN)
    if pull["head_sha"] != head:
        raise failure("merge_outdated", message=OUTDATED)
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
    read: dict[str, Any] | None = None,
) -> str:
    """Every check of the merge's pre-check (module docstring); the base branch. `failure` is the exception class to
    raise; `read` takes the branches this read found."""
    repo, number, head = str(params["repo"]), int(params["number"]), str(params["head_sha"]).lower()
    pull = await _exact(github, repo, number, head, failure)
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
            [s for s in checks["statuses"] if s["context"] not in earlier | own | HUB_STATUSES]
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
LIGHT_STATUS = "agent/light-checks"
"""The status in which the hub shows the state of the light checks on the page of the pull request (PR-2915, the hub's
`agent_hub.pulls.derive.LIGHT_STATUS`): it says what the light checks themselves say, so it is no check of the head
either."""
HUB_STATUSES = frozenset({HUB_STATUS, LIGHT_STATUS})
"""The hub's own statuses, left out wherever the checks of a head are judged."""
APP_ID = 6080269
APP_SLUG = "dfx-agent"
"""The one App of DFX Agent (the hub's `agent_hub/dfx_app/dfx_app.json`, ADR-1759)."""


def shown(app_id: object, name: object, slug: object = None) -> bool:
    """Whether a check run is one of the hub's App that only shows a dispatched run or the state of the light checks on
    the page of the pull request (ADR-3794; the hub's `agent_hub.dfx_app.display.shown`): no check of the head and never
    a verdict. The App's own verdicts are named `agent/<name>`. `slug` names the App where its ID is missing (None); an
    ID or a slug that is there and not the App's own, an ID 0 or an empty slug too, makes the run none."""
    text = str(name).strip().lower()
    return _hub_app(app_id, slug) is True and (text == LIGHT_STATUS or not text.startswith("agent/"))


def _hub_app(app_id: object, slug: object) -> bool | None:
    """Whether every part that is there names the hub's App; None where none is there."""
    pairs = ((app_id, APP_ID), (slug, APP_SLUG))
    named = [type(part) is type(own) and part == own for part, own in pairs if part is not None]
    return all(named) if named else None


def is_display(run: object) -> bool:
    """`shown` of a check run as GitHub's REST API gives it; none whose check suite names another App, or whose App or
    suite is there and unreadable (the hub's `display.contested`)."""
    data = ops.obj(run)
    suite = data.get("check_suite")
    apps = [data.get("app"), suite.get("app") if isinstance(suite, dict) else suite]
    if not all(app is None or isinstance(app, dict) for app in apps):
        return False
    own, of = (app or {} for app in apps)
    return (
        shown(own.get("id"), data.get("name"), own.get("slug")) and _hub_app(of.get("id"), of.get("slug")) is not False
    )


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
    " app that posts them yet (the operator names it); try again shortly, and while it stays so finish everything else"
    " and say in your answer that you did not merge it, and why."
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
    and the status (`checks`, `statuses`) for green checks and agent CI's gate; for every `repo` the pull request's
    files of the migration check and the text check (`MIGRATION_READS`). Since WP-29c the pre-check reads no review
    comments and no workflow runs: the hub judges the reviews and the light checks (module docstring)."""
    wanted = settings.merge_criteria
    found: set[str] = set(MIGRATION_READS) if repo is not None else set()
    if settings.separate_duties or wanted.passed_verdicts > 0 or wanted.github_approvals > 0:
        found.add("pull_requests")
    if wanted.checks_green or gate is not None:
        found.update(("checks", "statuses"))
    return frozenset(found)


REVIEW_READS = frozenset({"pull_requests", "issues"})
"""What the review facts of a merged pull request read besides `contents` (`review_rule.read_sync`, for the hub's
merge obligations, `agent_runner.contexts.outcomes`): the pull request, its files and commits, and its comments."""


MIGRATION_READS = frozenset({"pull_requests"})
"""What the migration check reads besides `contents`: the pull request's files (`pulls/{n}/files`); the base's
declaration and directories are `contents`, which every merge token holds. The client of every caller of
`migration_refusal` reads it: the gates' reads of every merge hold it (`gate_reads`), auto-merge's facts client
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


async def _assessed(github: GitHubClient, repo: str, number: int, base_ref: str, series: Any) -> str | None:
    """The refusal of the migration check (`migration_note.merge_refusal`) for the series the base declares."""
    reader = migration_numbers.Reader(github, declared={(repo.lower(), base_ref): series})
    found = await reader.inputs(repo, number, base_ref)
    if not found:  # the pull request touches no migration directory
        return None
    assessment = migration_numbers.assess(
        found.series, found.base, found.changes, requires=found.requires, released=found.released
    )
    return migration_note.merge_refusal(found, assessment, base_ref)


async def migration_refusal(github: GitHubClient, *, repo: str, number: int, base_ref: str) -> str | None:
    """The migration check of the merge (ADR-855): the pull request's new and changed migrations against the file names
    of each series directory on the current tip of `base_ref` (`migration_numbers.assess`, the check of the status
    `agent/migrations`), read at the merge, so it holds whether or not any CI ran. A base that declares no series, or a
    declaration that does not fit (the static check of the base reports that one; refusing here would also refuse its
    fix), checks nothing. `github` reads the declaration and the pull request's files: every caller's client reads
    `MIGRATION_READS` (the gates' client of every merge through `gate_reads`, auto-merge's through its `READS`)."""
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
            except GitHubError as error:
                if error.kind == "not_found":
                    raise CheckFailed("not_found", message="The pull request does not exist.") from None
                denied = reach.forbidden(github, repo, error)  # the cause and next step of the repository check
                if denied is not None:
                    try:
                        raise denied from None
                    finally:  # no cycle with its traceback (`GitHubClient._ask`)
                        del denied
                raise CheckFailed("upstream_error", message="GitHub could not be read for the merge.") from None
    if refused is not None:
        raise CheckFailed("merge_outdated", message=refused)
    return PrecheckResult(data={BRANCHES: branches})


@contextlib.contextmanager
def _own_permissions() -> Iterator[None]:
    """Clients opened in the block read nothing of what the gates read (`app.READING` empty): the merge call runs while
    the gates' reading scope is open, and its widened token holds only the type's permissions and `workflows` (ADR-681
    section 2). The merge call ran under the lock of `serialised` on the device's auto-merge path, which WP-29a (RG-04)
    removed; since then only the parity copy of that path (`tests/platform/hub/automerge/rules/device_original.py`)
    uses it."""
    token = app.READING.set(frozenset())
    try:
        yield
    finally:
        app.READING.reset(token)
