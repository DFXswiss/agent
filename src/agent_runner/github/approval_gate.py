"""agent.dfx.swiss as the only approval authority (ADR-871; daemon task `github_approval_gate`).

The gate is no operation: no session, workflow or label can ask it to approve. It judges every open pull request of a
repository the rule applies to (`approval_policy`, inventory) and an organization's record reaches ("Identity") by
the same facts each time and publishes the verdict as the check run `agent/approval` (the policy's `check_name`) on
the pull request's head commit, created by the organization's GitHub App. The repositories' rulesets require that
check from that App alone (`integration_id`), so it is the merge gate next to the review rules a person's approval
keeps; the agent never submits an approving review (ADR-871 section 2). With `a38.inline` the gate also makes the
A38 guard's own assessment (`assess_sync`), so the guard workflows can go (ADR-871 section 7) - against the current
tip of the base branch (`current_pull`), where the guard workflow takes the base GitHub recorded when the head was
pushed, which stays behind when the base branch moves.

**Where it runs** (`run`): only on a platform device whose operator switched it on (`APPROVAL_GATE=on`, the one
central executor of an environment; refused on an organization's device), and only while the policy's switch is on
for the environment of the device's hub (`approval_policy.environment_of`).

**When it judges**: the webhook feed (`events.route` hands every `pull_request`, `pull_request_review`,
`issue_comment`, `check_suite`, `workflow_run` and `status` event to `wake`; `check_run` events are left out, the
suite's event follows them; a `check_suite` event of a commit the gate published on within `QUIET_S` - most likely
the suite of its own check run, but agent CI posts through the same App - is not dropped but judged when that window
ends (`Gate.deferred`); a `status` or `workflow_run` event always wakes it) names the pull request or the commit; a
slow sweep (`SWEEP_S`) reads the list of open pull requests of every repository an event named before and judges
those whose head it has not judged, or not within `REJUDGE_S`. Nothing polls while nothing changes.

**Attribution patterns** (`patterns_of`, ADR-871 addendum of 2026-12-19): the gate's own A38 assessment scans with the
trusted patterns derived from the vendor list (`attribution`), with the repository's or organization's Actions variable
`A38_ATTRIBUTION_PATTERNS` added where the App can read it; an invalid one fails every assessment. A 404 is a variable
verified absent; a 403 or 401 leaves it unverifiable, and the assessment fails closed (`UNVERIFIABLE`) unless the
policy's `a38.attribution` acknowledges the organization's variable for exactly the current trusted set. Every
judgment reads them anew; no version of them is kept with a verdict, so a change of them is noticed like a change of
any other fact: at the next judgment an event starts for the pull request, or by the sweep after `REJUDGE_S` (+
`SWEEP_S`).

**What it judges** (`evaluate`, a pure function of `Facts`): the pull request is open and no draft; its base is a base
of the policy and its head may target it (the release rule `develop` -> `staging` -> `main`, a listed head only from
the repository itself, never a fork's branch of that name); into a base that asks reviews, no change below
`.github/workflows/` or `.github/actions/` (`changes_ci`: a workflow could post any commit status, and such a change is
the A38 guard's policy migration, which a person decides; a list GitHub cuts refuses too); no other open pull request
has the same head commit (a
check run belongs to a commit, so a shared head would share the verdict); GitHub reports no conflict (`mergeable`
true); every check the base branch's rulesets require (as check run or status; GitHub matches its App at the merge)
and every `required_checks` of the policy (only as a commit status, which a workflow of the pull request cannot post
under another App's name the way it can name a check run) is present on the head,
and every check run and status of the head is green - none failed, cancelled, held or still running, at least one
exists, and the list was read whole - leaving out the gate's own check; and, where the base asks for `a38` reviews,
the A38 guard's own review rule (`agent_cli.a38_review.evaluate_review_gate`: Review 1 on the head, Review 2 unless the
repository's trusted `one_review_authors` waive it, no blocking second run, no open review thread), Review 2 also
waived by the owner's line (`review2_waiver`: a comment of a listed account whose first line starts with the prefix
and names the head commit, at least its first `SHA_MIN` digits). Any failure to read the guard's facts is a reason,
never a pass. The files and the reviews are read by pull request, not by commit, so the facts count only when the guard
read no other head and no other base (`GateApi.judged`) and the pull request still has both after every read
(`HeadMoved` otherwise: nothing is published or released, and the next round judges the pull request as it is then).

**Dismissal**: a check run belongs to one commit. A new head has no `agent/approval` until the gate judged it, so a
push takes the approval away at once, without any request. A verdict that changes on the same head (a check turned
red, a blocking Review 2) publishes a new run, which replaces the old one in GitHub's required checks. When a
judgment cannot be made (a read fails), a success the gate published on the last head it knows of that pull request is
withdrawn (`withdraw`: a `failure` naming the failed read), and for every pull request of a repository whose rule
cannot be read (`withdraw_repo`). Only where the App cannot write at all (no token) does a success stay until the
next round that can.

**Held CI runs** (`release`): with `release_held_runs` (on in the shipped policy since the hub-only merge of
2026-12-18, ADR-871 section 8) the gate approves the initial `pull_request` runs of the head that GitHub holds for a
fork (`action_required`, `run_attempt` 1) once the base needs no reviews or Review 1 of the head exists (ADR-692), never
a workflow `never` names, never a run of another commit - and only in a repository `a38.guard_removed` names (`judge`):
no guard workflow runs there, so the gate is the held runs' only approver, while a repository whose guard still runs
keeps its guard's `workflow_approval` and never gets a second approver. It never dispatches, re-runs or cancels a run.

**Identity** (`apps`): only an organization's GitHub App record whose installation names the repository's owner
(ADR-681) - never a person's token, so the gate spends the App installation's own quota and a person's never. Without
such a record the round does nothing for that owner (`no_app`). That record is the one access decision: the hub
releases it to the device by the organization's configuration, and its installation's repository scope narrows every
token (`app.AppTokens`). The policy's `repositories` only say which repositories the rule applies to (inventory,
read alike by the merge's review rule), so the gate judges a repository when the rule applies to it and a record
reaches it; a name in the inventory never grants access, and no name in code refuses one (`targets_of`).

**State** (`Gate`): what the daemon remembers is bounded (`MAX_KEPT` entries per map, the oldest dropped first).

**Review records** (docs/platform/pull-request-records.md, switch `records_decide`): for a base that asks `a38`
reviews the gate first reads the hub's review facts of the head (`review_records.read` with the runner's context,
`judge_repo`). While the hub answers that the review records decide for the repository, the review rule is the hub's
count of the records of exactly that head (`record_reasons`): a clean Review 1 record and a clean Review 2 record the
hub counts, and no open review thread (`threads_sync`, the guard's own read); no comment counts and the trusted
`one_review_authors` waive no Review 2 there, the owner's waiver (`waived`) still lifts a missing Review 2, and a read
of the hub that failed is a reason (fail closed). The gate's own A38 assessment (`assess_sync`) then leaves out the
reasons of its review evaluation of the comments (`_without_reviews`); the rest of it stands, and the order of the
local CI report to Review 1 takes the time of the clean, counting Review 1 record of the head instead of the first
defect-free Review 1 comment's (`Reviews.review1_at`, the guard's `review_at`): without such a record no report counts
(`a38_guard.REVIEW1_UNRECORDED`, fail closed). While the hub answers that the comments decide, everything is read as
above. Where Review 2 follows the hub's merge (`Reviews.follows`, the hub's answer for the read pull request and its
base, by an admin's release or the setting; from a hub that takes no such question `review_records.follows`, the
repositories and bases of the last device state; named by the hub from its setting only while its switch
`hub_self_merge` is on; ADR-1153, amendments of 2026-12-24, 2026-12-26, 2026-12-27 and 2026-12-30), a missing Review 2
holds no merge there; a Review 2 record of the head with a merge blocker holds it as everywhere.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import json
import os
import threading
import time
import urllib.parse
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from agent_cli import local_ci_gate
from agent_cli.a38_errors import GuardError
from agent_runner.github import (
    a38_local_ci,
    absent,
    app,
    approval_policy,
    attribution,
    ops,
    review_once,
    review_records,
)
from agent_runner.github.a38 import GuardApi, Transient
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.merge import GOOD_CONCLUSIONS, HUB_STATUSES, checks_of, checks_state, statuses_of

TYPE = "github.approval_gate"
"""The background reader's type (`app.WANTED`): its App token's permissions."""
SWEEP_S = 600.0
"""The fallback round over the open pull requests of the repositories an event named."""
REJUDGE_S = 3600.0
"""A sweep judges a pull request whose head it judged before only after this long."""
EVENT_MIN_S = 10.0
"""A burst of events is judged together: the round waits this long after the first one."""
QUIET_S = 60.0
"""Events that name only a commit the gate just published on are its own check run's: left out this long."""
MAX_KEPT = 10_000
MAX_REASONS = 20
SUMMARY_LIMIT = 4000
SHA_MIN = 7
SECOND_REVIEW_MISSING = "second review comment missing"
WAKING = frozenset({"pull_request", "pull_request_review", "issue_comment", "check_suite", "workflow_run", "status"})
CLOSED = "the pull request is not open"
DRAFT = "the pull request is a draft"
SHARED = "another open pull request has the same head commit"
CONFLICT = "GitHub reports a merge conflict"
UNSETTLED = "GitHub has not computed whether the pull request merges yet"
NO_CHECKS = "no CI check ran on the head"
RUNNING = "CI on the head is still running"
TRUNCATED = "the checks of the head could not be read whole"
CI_PATHS = (".github/workflows/", ".github/actions/")
MAX_FILES = 3000
CI_CHANGED = "the pull request changes CI workflows; a person decides (the A38 guard's policy migration)"
FILES_UNREAD = "the files of the pull request could not be read whole"
UNREADABLE = "the facts of the head could not be read"
RECORD1_MISSING = "no clean Review 1 record of the head"
RECORD2_NOT_CLEAN = "the Review 2 record of the head is not clean or not of the model the rules name"
RECORDS_UNREAD = "review records unreadable"
ReviewFacts = Callable[[str, str, int, str], Awaitable[review_records.Reviews]]
"""Reads the hub's review facts of `(repository, head, number, base)` (`review_records.read` with the runner's
context)."""


def record_reasons(found: review_records.Reviews, *, after: bool = False) -> tuple[str, ...]:
    """The reasons of the review rule while the review records decide (module docstring, "Review records"); a missing
    Review 2 is `SECOND_REVIEW_MISSING`, which the owner's waiver lifts. With `after` Review 2 follows the hub's merge
    of the pull request (`review_records.follows`, `Reviews.follows`): a missing one or one that does not count holds
    nothing, one that names a merge blocker holds as everywhere, whether it counts or not."""
    if found.unread is not None:
        return (f"{RECORDS_UNREAD}: {found.unread}",)
    reasons = [] if found.clean(1) else [RECORD1_MISSING]
    second = found.review2
    if second is None:
        reasons += [] if after else [SECOND_REVIEW_MISSING]
    elif second.defects > 0 or (not after and not found.clean(2)):
        reasons.append(RECORD2_NOT_CLEAN)
    return tuple(reasons)


@dataclass(frozen=True)
class Facts:
    """What the gate read about one pull request (`read_facts`)."""

    repo: str
    number: int
    open: bool
    draft: bool
    head_sha: str
    head_ref: str
    base_ref: str
    mergeable: bool | None
    checks: str
    """`success`, `failure`, `pending` or `none` (`merge.checks_state`), the gate's own check left out."""
    failing: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    """Required checks (rulesets and policy) not present on the head."""
    truncated: bool = False
    same_repo: bool = True
    shared: bool = False
    ci_changed: bool | None = False
    """Whether the pull request changes CI workflows (`changes_ci`, read for reviewed bases only); None: unread."""
    review_reasons: tuple[str, ...] = ()
    waiver: bool = False
    a38_reasons: tuple[str, ...] = ()
    """Why the A38 guard's own assessment, made by the gate (`assess_sync`, `a38.inline`), does not pass."""
    report_ok: bool = False
    """The A38 report gate holds: the gate's own assessment passed (`a38.inline`), else the guard's status from one of
    its accounts is `success` (`a38.accounts`)."""
    head_repo: str = ""
    """`owner/name` of the head's repository (a fork's for a fork's pull request)."""


class HeadMoved(Exception):
    """The head or the base of the pull request moved while its facts were read: nothing is judged on mixed facts, the
    pull request is judged again in the next round."""


@dataclass(frozen=True)
class Decision:
    approve: bool
    reasons: tuple[str, ...]
    release_runs: bool
    merge: str | None

    @property
    def conclusion(self) -> str:
        return "success" if self.approve else "failure"


def _checks_reasons(facts: Facts) -> list[str]:
    reasons = [f"required check missing on the head: {name}" for name in facts.missing[:MAX_REASONS]]
    if facts.truncated:
        reasons.append(TRUNCATED)
    if facts.checks == "none":
        reasons.append(NO_CHECKS)
    elif facts.checks == "pending":
        reasons.append(RUNNING)
    elif facts.checks != "success":
        named = ", ".join(facts.failing[:MAX_REASONS]) or "a check"
        reasons.append(f"CI on the head is not green: {named}")
    return reasons


def evaluate(rule: approval_policy.Rule, facts: Facts) -> Decision:
    """The verdict on `facts` under `rule` (module docstring)."""
    reasons: list[str] = []
    if not facts.open:
        reasons.append(CLOSED)
    if facts.draft:
        reasons.append(DRAFT)
    base = rule.base(facts.base_ref)
    allowed = rule.head_allowed(facts.base_ref, facts.head_ref, same_repo=facts.same_repo)
    if base is None:
        reasons.append(f"the base {facts.base_ref} is no base of the approval policy")
    elif not allowed:
        source = "" if facts.same_repo else " from a fork"
        reasons.append(f"the release rule does not allow {facts.head_ref}{source} -> {facts.base_ref}")
    if facts.shared:
        reasons.append(SHARED)
    if facts.ci_changed is None:
        reasons.append(FILES_UNREAD)
    elif facts.ci_changed:
        reasons.append(CI_CHANGED)
    if facts.mergeable is False:
        reasons.append(CONFLICT)
    elif facts.mergeable is None:
        reasons.append(UNSETTLED)
    reasons.extend(_checks_reasons(facts))
    # the owner's waiver lifts Review 2 in the gate's own A38 assessment as well, which names the same reason
    reasons.extend(
        f"A38: {reason}" for reason in facts.a38_reasons if not (facts.waiver and reason == SECOND_REVIEW_MISSING)
    )
    reviewed = True
    if base is not None and base.reviews == "a38":
        left = [reason for reason in facts.review_reasons if not (facts.waiver and reason == SECOND_REVIEW_MISSING)]
        reasons.extend(f"review: {reason}" for reason in left)
        reviewed = not left
    # the guard's own rule for releasing held runs (docs/a38-guard.md, "How fork GitHub Actions are meant to work",
    # step 5): the report gate and the full review rule, on an allowed head of this pull request
    unchanged_ci = facts.ci_changed is False
    release = (
        rule.release_held_runs
        and facts.open
        and allowed
        and not facts.shared
        and unchanged_ci
        and reviewed
        and facts.report_ok
    )
    return Decision(not reasons, tuple(reasons[:MAX_REASONS]), release, None if base is None else base.merge)


def summary(decision: Decision, head_sha: str) -> tuple[str, str]:
    """The title and text of the check run (English; no names beyond the facts)."""
    short = head_sha[:12]
    if decision.approve:
        title = f"Approved by agent.dfx.swiss for {short}"
        lines = ["Every condition of the approval policy holds for this head."]
    else:
        title = f"Not approved for {short}: {len(decision.reasons)} condition(s) open"
        lines = [f"- {reason}" for reason in decision.reasons]
    lines.append("A new head needs a new verdict; this one belongs to this commit only.")
    text = "\n".join(lines)
    return title, text if len(text) <= SUMMARY_LIMIT else text[: SUMMARY_LIMIT - 3] + "..."


class GateApi(GuardApi):
    """The A38 guard's synchronous GitHub interface (`agent_cli.a38_guard.GitHubApi`) on the gate's App client, called
    from a worker thread: `request` (GraphQL queries go to `graphql_read`), `get_json`, `get_optional`, `paginate`
    and `resolve_own_user` (the App's bot user, ADR-681 section 5)."""

    judged: tuple[int, str, str] | None = None
    """The number, the head and the base of the pull request the gate judges (`for_pull`): an answer of that pull
    request with another head or base raises `HeadMoved`, so nothing the guard read of another one counts - neither
    its judgment nor a failure after it - also when both are back before the gate's last read. None: any of them."""

    @classmethod
    def for_pull(cls, client: GitHubClient, number: int, head: str, base: str) -> GateApi:
        """The interface of the running loop for the judgment of pull request `number` at `head` into `base`."""
        api = cls(client, asyncio.get_running_loop())
        api.judged = (number, head, base)
        return api

    def _read(self, method: str, path: str) -> tuple[int, Any, dict[str, str]]:
        answer = super().request(method, path)
        if self.judged is not None and method.upper() == "GET" and path.endswith(f"/pulls/{self.judged[0]}"):
            data = answer[1] if isinstance(answer[1], Mapping) else {}
            for side, key, wanted in (("head", "sha", self.judged[1]), ("base", "ref", self.judged[2])):
                found = data.get(side)
                value = found.get(key) if isinstance(found, Mapping) else None
                if isinstance(value, str) and value != wanted:  # an answer without one is the guard's to refuse
                    raise HeadMoved
        return answer

    def request(self, method: str, path: str, **kwargs: object) -> tuple[int, Any, dict[str, str]]:
        body = kwargs.get("body")
        relative = path.removeprefix(self.client.api_url) if path.startswith("https://") else path
        if method.upper() == "POST" and relative == "/graphql" and isinstance(body, Mapping):
            query, variables = body.get("query"), body.get("variables")
            if not isinstance(query, str) or not isinstance(variables, Mapping):
                return 422, None, {}
            try:
                data, errors = self._call(lambda: self.client.graphql_read(query, variables))
            except GitHubError as error:
                if error.status is None:
                    raise GuardError(f"GitHub request failed: {error.kind}") from None
                return error.status, None, {}
            answer: dict[str, Any] = {"data": data}
            if errors:
                answer["errors"] = errors
            return 200, answer, {}
        return self._read(method, relative)

    def get_json(self, path: str) -> Any:
        status, data, _ = self.request("GET", path)
        if not 200 <= status < 300:
            raise GuardError(f"GitHub API HTTP {status} for {path}")
        return data

    def get_optional(self, path: str) -> tuple[int, Any]:
        status, data, _ = self.request("GET", path)
        if status in {401, 403}:
            raise GuardError(f"GitHub API denied ({status}) for {path}")
        return status, data

    def paginate(self, path: str, *, hard_limit: int = 3000) -> list[Any]:
        return super().paginate(path, hard_limit=hard_limit)

    def iter_pages_newest_first(self, path: str, *, hard_limit: int = 3000) -> Iterator[Any]:
        """The items of `path`, newest (last) first: every page is read, then walked backwards."""
        return iter(reversed(self.paginate(path, hard_limit=hard_limit)))

    def resolve_own_user(self) -> tuple[int, str]:
        bot, slug = self.client.bot_id, self.client.company_app
        if bot is None or not slug:
            raise GuardError("guard identity unavailable")
        return bot, f"{slug}[bot]"


def waived(rule: approval_policy.Rule, comments: Iterable[Mapping[str, Any]], head_sha: str) -> bool:
    """The owner's Review 2 waiver: a comment of an account `review2_waiver.accounts` names whose first non-empty line
    starts with the prefix (case-insensitive) and then names the head commit (`SHA_MIN` or more of its first hex
    digits). Bound to the commit, not to a time: a commit's dates are set by whoever made it."""
    if not rule.waiver_accounts:
        return False
    for comment in comments:
        user = comment.get("user")
        account = user.get("id") if isinstance(user, Mapping) else None
        body = comment.get("body")
        if type(account) is not int or account not in rule.waiver_accounts or not isinstance(body, str):
            continue
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if not lines or not lines[0].lower().startswith(rule.waiver_prefix):
            continue
        words = lines[0][len(rule.waiver_prefix) :].split()
        named = words[0].lower() if words else ""
        if len(named) >= SHA_MIN and head_sha.lower().startswith(named):
            return True
    return False


BASE_TIP_UNREADABLE = "the tip of the base branch could not be read"
NO_MERGE_BASE = "the head and the tip of the base branch have no merge base"
REPORT_GATE_UNNAMED = "the report gate did not pass"


def current_pull(api: GateApi, repo: str, number: int) -> Any:
    """The pull request as the guard reads it (`agent_cli.a38_guard.fetch_pull`), set to be judged against the current
    base (ADR-871 section 7): `base_sha` the tip of the base branch now (`GET /git/ref/heads/{base}`), not the base
    GitHub recorded when the head was pushed, which it does not move when the base branch moves - so the A38 policy,
    the workflow and configuration migrations and the review rules are the base's of today; `report_bases` that
    recorded base, so a local CI report made on it still counts; `review_base_sha` the merge base of the head and the
    tip, which every commit of the pull request is after. Raises `GuardError` when the tip or the merge base cannot be
    read (the callers fail closed), `Transient` on a transient GitHub failure."""
    from agent_cli.a38_guard import fetch_merge_base, fetch_pull  # noqa: PLC0415

    guard: Any = api
    snap = fetch_pull(guard, repo, number)
    ref = api.get_json(f"/repos/{repo}/git/ref/heads/{urllib.parse.quote(snap.base_ref, safe='/')}")
    target = ref.get("object") if isinstance(ref, Mapping) else None
    tip = target.get("sha") if isinstance(target, Mapping) else None
    if not isinstance(tip, str) or not ops.SHA_RE.fullmatch(tip):
        raise GuardError(BASE_TIP_UNREADABLE)
    merge_base = fetch_merge_base(guard, repo, tip, snap.head_sha)
    if merge_base is None:
        raise GuardError(NO_MERGE_BASE)
    recorded = () if snap.base_sha == tip else (snap.base_sha,)
    return replace(snap, base_sha=tip, report_bases=recorded, review_base_sha=merge_base)


def reviews_sync(
    api: GateApi,
    rule: approval_policy.Rule,
    repo: str,
    number: int,
    current: bool = False,
    *,
    classes: bool = False,
) -> tuple[tuple[str, ...], bool, str | None]:
    """The A38 guard's review rule on the pull request's head and the owner's waiver, as the guard reads them
    (synchronous: in a worker thread), and the head the guard judged (None when it could not read one). With `current`
    (`a38.inline`) against the current base (`current_pull`), as the gate's own assessment reads it; `classes` the
    hub's switch `finding_classes` (`review_once.held`, ADR-2294). Any failure of the guard's code is a reason, never
    a pass; only a transient GitHub failure and another head or base than the judged one (`GateApi.judged`) are raised,
    so the round tries again."""
    from agent_cli.a38_guard import collect_comments, fetch_pull, resolve_trusted_guard_config  # noqa: PLC0415
    from agent_cli.a38_review import evaluate_review_gate  # noqa: PLC0415
    from agent_cli.pr_guard_config import one_review_for  # noqa: PLC0415
    from agent_cli.readme_only import pull_markdown_and_guard_docs  # noqa: PLC0415

    guard: Any = api  # the guard's helpers name their own client class; `GateApi` answers the same calls
    named: dict[str, Any] = {"classes": True} if classes else {}  # only named while the switch is on
    try:
        snap = current_pull(api, repo, number) if current else fetch_pull(guard, repo, number)
        trusted = resolve_trusted_guard_config(guard, snap)
        comments = collect_comments(guard, repo, number)
        markdown_only = pull_markdown_and_guard_docs(api, repo, number)[0]
        _ok, reasons = evaluate_review_gate(
            api,
            repo=repo,
            number=number,
            head=snap.head_sha,
            base_sha=snap.review_base_sha or snap.base_sha,
            author_id=snap.author_id,
            comments=comments,
            markdown_only=markdown_only,
            one_review_author=one_review_for(trusted.config, snap.author_login),
            rules_base_sha=snap.base_sha,  # REVIEW.md binds as the judged base holds it, never the older merge base
            **named,
        )
    except (Transient, HeadMoved):
        raise
    except Exception as error:  # fail closed: the guard's code may raise anything on an answer it does not expect
        return (f"review rule unreadable: {type(error).__name__}: {str(error)[:200]}",), False, None
    return tuple(str(reason) for reason in reasons), waived(rule, comments, snap.head_sha), snap.head_sha


def threads_sync(api: GateApi, repo: str, number: int) -> tuple[str, ...]:
    """The guard's own reasons of the open review threads of the pull request (`a38_review._load_threads`,
    synchronous), read while the review records decide (module docstring, "Review records"); any failure of the
    guard's code is a reason, only a transient GitHub failure is raised."""
    from agent_cli.a38_review import _load_threads  # noqa: PLC0415

    try:
        return tuple(str(reason) for reason in _load_threads(api, repo, number))
    except Transient:
        raise
    except Exception as error:  # fail closed, as `reviews_sync`
        return (f"review threads unreadable: {type(error).__name__}",)


async def _record_review(
    client: GitHubClient,
    rule: approval_policy.Rule,
    pull: tuple[str, int, str],
    found: review_records.Reviews,
    *,
    after: bool = False,
) -> tuple[tuple[str, ...], bool]:
    """The reasons of the review rule and the owner's waiver while the review records decide for the repository of
    `pull` (`(repo, number, head)`; module docstring, "Review records"); `after`: Review 2 follows the hub's merge
    (`record_reasons`)."""
    repo, number, head_sha = pull
    api = GateApi(client, asyncio.get_running_loop())
    try:
        threads = await asyncio.to_thread(threads_sync, api, repo, number)
    except Transient as transient:
        raise transient.taken() from None
    waiver = False
    if rule.waiver_accounts:
        comments = await client.items(f"/repos/{repo}/issues/{number}/comments", max_pages=10)
        waiver = waived(rule, [ops.obj(comment) for comment in comments], head_sha)
    return (*record_reasons(found, after=after), *threads), waiver


async def _review_facts(
    client: GitHubClient,
    rule: approval_policy.Rule,
    pull: tuple[str, int, str],
    *,
    inline: bool,
    named: Mapping[str, Any],
    reviews: ReviewFacts | None,
    base: str,
) -> tuple[tuple[str, ...], bool, str | None]:
    """The reasons of the review rule, the owner's waiver and, while the review records decided (module docstring,
    "What it judges" and "Review records"), the time of the clean, counting Review 1 record of the head
    (`Reviews.review1_at`, '' without one; None while the comments decide) of `pull` (`(repo, number, head)`);
    `HeadMoved` when the guard read another head or base. Whether Review 2 follows the hub's merge
    into `base` (`record_reasons`) is the hub's answer just read; the last device state says it only where that answer
    does not."""
    repo, number, head_sha = pull
    found = review_records.COMMENTS if reviews is None else await reviews(repo, head_sha, number, base)
    if found.records:
        after = review_records.follows(repo, base) if found.follows is None else found.follows
        reasons, waiver = await _record_review(client, rule, pull, found, after=after)
        return reasons, waiver, found.review1_at()
    api = GateApi.for_pull(client, number, head_sha, base)
    try:
        reasons, waiver, judged = await asyncio.to_thread(reviews_sync, api, rule, repo, number, inline, **named)
    except Transient as transient:
        raise transient.taken() from None
    if judged is not None and judged != head_sha:
        raise HeadMoved
    return reasons, waiver, None


PATTERNS_VARIABLE = "A38_ATTRIBUTION_PATTERNS"
"""The Actions variable the guard workflows hand the guard its attribution patterns in; the gate adds it to its
trusted patterns where it can read it (`patterns_of`)."""
_PATTERNS_LOCK = threading.Lock()
"""The guard reads its patterns from the process environment only (legacy code, unchanged): one assessment at a time
sets them there."""


UNVERIFIABLE = "the prior attribution policy is unverifiable"
"""The start of the reason the gate's own A38 assessment fails with when a variable may exist but cannot be read."""
REFUSED_READS = frozenset({"forbidden", "unauthorized"})
"""Failures of a variable's read that leave it unverifiable (a 404 is verified absent; anything else is raised)."""


def _unverifiable(scope: str, answer: str, why: str = "") -> attribution.Patterns:
    return attribution.unverified(f"{UNVERIFIABLE}: the {scope} variable {PATTERNS_VARIABLE} answered {answer}{why}")


async def patterns_of(client: GitHubClient, repo: str, covered: str | None = None) -> attribution.Patterns:
    """The attribution patterns of the gate's own assessment (ADR-871, addendum of 2026-12-19): the trusted patterns
    derived from the vendor list (`attribution.TRUSTED`), with the repository's Actions variable `PATTERNS_VARIABLE`,
    else the organization's (`GET …/actions/variables/{name}`), as the guard workflows took it. A readable variable is
    added (`attribution.merged`: an invalid one or a union over the guard's limits fails every assessment with the
    guard's reason); a 404 is a variable verified absent. A 403 or 401 (`REFUSED_READS`) or an answer without a value
    leaves the variable unverifiable: the patterns carry the reason (`Patterns.unverifiable`) the assessment fails
    with - except a 403 of the organization's variable while the policy's acknowledgement `covered`
    (`a38.attribution`) names the current trusted set (`attribution.TRUSTED_PATTERNS.version`). Any other failure is
    raised."""
    owner = repo.split("/", 1)[0]
    for scope, path in (
        ("repository", f"/repos/{repo}/actions/variables/{PATTERNS_VARIABLE}"),
        ("organization", f"/orgs/{owner}/actions/variables/{PATTERNS_VARIABLE}"),
    ):
        try:
            answer = await client.request("GET", path)
        except GitHubError as error:
            if error.kind == "not_found":
                continue  # verified absent: the next source, else the trusted patterns alone
            if error.kind not in REFUSED_READS:
                raise
            code = str(error.status) if error.status else error.kind
            if scope == "repository":
                return _unverifiable(scope, code)
            if error.kind == "forbidden" and covered == attribution.TRUSTED_PATTERNS.version:
                # a person with access verified that the variable the App may not read adds nothing to this set
                return attribution.acknowledged(covered)
            if not covered:
                why = "; no a38.attribution covers it"
            elif error.kind == "forbidden":
                why = "; a38.attribution names another trusted set"
            else:
                why = "; a38.attribution covers a 403 only"
            return _unverifiable(scope, code, why)
        value = answer.data.get("value") if isinstance(answer.data, dict) else None
        if not isinstance(value, str):
            return _unverifiable(scope, "without a value")
        return attribution.merged(value)
    return attribution.merged(None)


def _without_reviews(found: Any) -> tuple[str, ...]:
    """The reasons of the guard's assessment `found` without those of its review evaluation of the comments, while the
    review records decide (module docstring, "Review records"): none when it passed or its report gate passed
    (`report_gate_ok`, taken before the review evaluation), else its other reasons or its status."""
    if found.ok or getattr(found, "report_gate_ok", False) is True:
        return ()
    left = set(getattr(found, "review_reasons", None) or ())
    reasons = tuple(str(reason)[:300] for reason in found.reasons if reason not in left)
    return reasons or (f"{REPORT_GATE_UNNAMED}: status {found.status}",)


def assess_sync(
    api: GateApi,
    repo: str,
    number: int,
    patterns: str | None,
    *,
    classes: bool = False,
    local_ci: local_ci_gate.Records | None = None,
    records: bool = False,
    review_at: str | None = None,
) -> tuple[tuple[str, ...], str | None]:
    """The A38 guard's own assessment of the pull request (`agent_cli.a38_guard.assess_pull`, read only: `dry_run`,
    nothing written) as the guard would publish it - the author's report, the workflows and policy migrations, the
    attribution scan with `patterns`, the reviews - against the current base (`current_pull`: the guard workflow
    judges against the base GitHub recorded for the head, which stays behind when the base branch moves), and the head
    it judged (ADR-871 section 7: the gate takes over the guard's judgment before the guard workflows go); `classes`
    the hub's switch `finding_classes`, given to the guard as it is, so the guard reads none of its own; `local_ci`
    the hub's local CI records of the head while they decide (`a38_local_ci.read`, switch `records_decide`), which the
    guard judges instead of the author's report comment. Its reasons, none when it passes; any failure of the guard's
    code is a reason, never a pass; only a transient GitHub failure and another head or base than the
    judged one (`GateApi.judged`) are raised. `records`: the review records decide, so the reasons of its review
    evaluation of the comments are left out (`_without_reviews`); `review_at` the time of their clean, counting
    Review 1 record of the head ('' without one), after which the report's run must have started (`assess_pull`
    `review_at`), None while the comments decide."""
    from agent_cli.a38_guard import ATTRIBUTION_PATTERNS_ENV, assess_pull  # noqa: PLC0415

    guard: Any = api
    named: dict[str, Any] = {"classes": True} if classes else {}  # only named while the switch is on
    if local_ci is not None:  # only named while the records decide
        named["local_ci"] = local_ci
    if review_at is not None:  # only named while the review records decide
        named["review_at"] = review_at
    with _PATTERNS_LOCK:
        before = os.environ.get(ATTRIBUTION_PATTERNS_ENV)
        os.environ[ATTRIBUTION_PATTERNS_ENV] = patterns or ""
        try:
            current = current_pull(api, repo, number)
            # the runtime revision only fills the links of the guard's comment, which the gate never posts; without
            # one the guard refuses every assessment outside its own Git worktree (`resolve_runtime_revision`)
            found = assess_pull(
                guard,
                repo,
                number,
                dry_run=True,
                pull=current,
                runtime_revision=current.base_sha,
                **named,
            )
        except (Transient, HeadMoved):
            raise
        except Exception as error:  # fail closed, as `reviews_sync`
            return (f"assessment unreadable: {type(error).__name__}: {str(error)[:200]}",), None
        finally:
            if before is None:
                os.environ.pop(ATTRIBUTION_PATTERNS_ENV, None)
            else:
                os.environ[ATTRIBUTION_PATTERNS_ENV] = before
    head = found.head_sha or None
    if records:
        return _without_reviews(found), head
    if found.ok:
        return (), head
    reasons = tuple(str(reason)[:300] for reason in found.reasons) or (f"status {found.status}",)
    if set(reasons) == {SECOND_REVIEW_MISSING} and getattr(found, "report_gate_ok", False) is not True:
        # the owner's waiver lifts exactly that reason (`evaluate`): a report gate that failed without naming why must
        # keep a reason of its own, so the waiver never lifts it as well
        reasons = (*reasons, f"{REPORT_GATE_UNNAMED}: status {found.status}")
    return reasons, head


async def required_of(client: GitHubClient, repo: str, base_ref: str, check_name: str) -> tuple[str, ...]:
    """The status checks the rulesets of `base_ref` require (`GET /repos/{r}/rules/branches/{b}`), the gate's own
    left out."""
    found: list[str] = []
    for raw in await client.items(f"/repos/{repo}/rules/branches/{base_ref}", max_pages=3):
        rule = ops.obj(raw)
        if rule.get("type") != "required_status_checks":
            continue
        for check in ops.obj(rule.get("parameters")).get("required_status_checks") or []:
            context = ops.obj(check).get("context")
            if isinstance(context, str) and context != check_name and context not in found:
                found.append(context)
    return tuple(found)


async def changes_ci(client: GitHubClient, repo: str, number: int) -> bool | None:
    """Whether the pull request changes a path below `CI_PATHS` (its files, `GET /pulls/{n}/files`); None when the
    list cannot be read whole (GitHub lists at most `MAX_FILES`)."""
    files = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=MAX_FILES // 100)
    if len(files) >= MAX_FILES:
        return None
    for raw in files:
        item = ops.obj(raw)
        for key in ("filename", "previous_filename"):
            name = item.get(key)
            if isinstance(name, str) and name.startswith(CI_PATHS):
                return True
    return False


async def trusted_states(
    client: GitHubClient, repo: str, sha: str, names: tuple[str, ...], accounts: frozenset[str]
) -> dict[str, str]:
    """The state of the newest status of each of `names` on `sha` that one of `accounts` posted (`a38.accounts`); a
    name none of them posted is absent. No read when no name is asked."""
    found: dict[str, str] = {}
    if names:
        for status in await statuses_of(client, repo, sha):
            if status.creator in accounts and status.context in names:
                found.setdefault(status.context, status.state)
    return found


async def _open_numbers(client: GitHubClient, path: str) -> dict[int, str]:
    """Open pull requests of a list (`/pulls`, `/commits/{sha}/pulls`) with their head commits."""
    found: dict[int, str] = {}
    for raw in await client.items(path, max_pages=3):
        item = ops.obj(raw)
        number, head = item.get("number"), item.get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
        if type(number) is int and number > 0 and item.get("state") == "open" and isinstance(sha, str):
            found[number] = sha
    return found


async def _assessed(
    client: GitHubClient,
    repo: str,
    number: int,
    head_sha: str,
    covered: str | None,
    *,
    base: str,
    classes: bool = False,
    context: Any = None,
    records: bool = False,
    review_at: str | None = None,
) -> tuple[str, ...]:
    """The gate's own A38 assessment of the head (`assess_sync`) with its attribution patterns (`patterns_of`) and, on
    a device with a hub connection (`context`), the hub's local CI records of the head while they decide
    (`a38_local_ci.read`): its reasons, with the reason of an unverifiable pattern source added (the trusted patterns
    alone never pass then). `HeadMoved` when the guard read another head or base than these.
    `records`: the review records decide, and `review_at` is the time of their clean Review 1 record of the
    head (`assess_sync`)."""
    patterns = await patterns_of(client, repo, covered)
    local_ci = await a38_local_ci.read(context, repo, number, head_sha)
    api = GateApi.for_pull(client, number, head_sha, base)
    named: dict[str, Any] = {"classes": True} if classes else {}
    if local_ci is not None:  # only named while the records decide
        named["local_ci"] = local_ci
    if records:
        named["records"] = True
    if review_at is not None:
        named["review_at"] = review_at
    try:
        a38, assessed = await asyncio.to_thread(assess_sync, api, repo, number, patterns.value, **named)
    except Transient as transient:
        raise transient.taken() from None
    if assessed is not None and assessed != head_sha:
        raise HeadMoved
    if patterns.unverifiable:
        a38 = (*a38, patterns.unverifiable)
    return a38


async def read_facts(
    client: GitHubClient,
    rule: approval_policy.Rule,
    repo: str,
    number: int,
    check_name: str,
    *,
    inline: bool = False,
    guard_removed: bool = False,
    accounts: frozenset[str] = frozenset(),
    covered: str | None = None,
    classes: bool = False,
    context: Any = None,
    reviews: ReviewFacts | None = None,
) -> Facts:
    """The facts of pull request `number` (module docstring, "What it judges"); `covered`: the policy's
    acknowledgement of an unreadable organization variable (`patterns_of`); `classes`: the hub's switch
    `finding_classes` the guard's code reads the review comments with (`review_once.held`, ADR-2294); `context`: the
    daemon's, whose hub connection reads the local CI records while they decide (`_assessed`); `reviews`: the hub's
    review facts of a head (module docstring, "Review records"), None: the comments."""
    named: dict[str, Any] = {"classes": True} if classes else {}
    data = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    head, base = ops.obj(data.get("head")), ops.obj(data.get("base"))
    head_sha = ops.text(head.get("sha"), ops.SHA_RE)
    head_repo, base_repo = ops.obj(head.get("repo") or {}).get("full_name"), ops.obj(base.get("repo")).get("full_name")
    base_ref = base.get("ref")
    if not isinstance(base_ref, str) or not base_ref:
        raise ops.invalid()
    found = await checks_of(client, repo, head_sha)
    runs = [run for run in found["check_runs"] if run["name"] != check_name]
    # the hub's own statuses (`HUB_STATUSES`: its explanation of the head, ADR-1661 step 5, and its entry of the light
    # checks, PR-2915) are no checks of it, like the gate's own
    statuses = [status for status in found["statuses"] if status["context"] not in HUB_STATUSES | {check_name}]
    failing = tuple(
        [run["name"] for run in runs if run["status"] == "completed" and run["conclusion"] not in GOOD_CONCLUSIONS]
        + [status["context"] for status in statuses if status["state"] in ("failure", "error")]
    )
    # a ruleset's check is also matched by GitHub with its App at the merge; the policy's (the A38 guard's report) only
    # here, and only as a commit status: a check run can be named anything. A status can be posted by any workflow
    # whose token may write statuses, so a reviewed base never takes a head that changes workflows (`ci_changed`), and
    # the repositories' default workflow token is read-only (ADR-871 section 2)
    present = {run["name"] for run in runs} | {status["context"] for status in statuses}
    ruleset = await required_of(client, repo, base_ref, check_name)
    kept = (
        rule
        if not guard_removed
        else replace(
            rule, required_checks=tuple(name for name in rule.required_checks if name != approval_policy.GUARD_CHECK)
        )
    )
    # the policy's checks count only as the newest status of one of the guard's accounts (`a38.accounts`): the combined
    # status names no poster, and anybody who may write statuses could post the name
    policy_checks = kept.checks_for(base_ref)
    trusted = await trusted_states(client, repo, head_sha, policy_checks, accounts)
    missing = tuple(
        dict.fromkeys(
            [name for name in ruleset if name not in present] + [name for name in policy_checks if name not in trusted]
        )
    )
    not_green = tuple(f"{name} ({state})" for name, state in trusted.items() if state != "success")
    guard_check = approval_policy.GUARD_CHECK.replace(approval_policy.BASE_TOKEN, base_ref)
    sharing = await _open_numbers(client, f"/repos/{repo}/commits/{head_sha}/pulls")
    reasons: tuple[str, ...] = ()
    waiver = False
    review_at: str | None = None
    ci_changed: bool | None = False
    base_rule = rule.base(base_ref)
    if base_rule is not None and base_rule.reviews == "a38":
        ci_changed = await changes_ci(client, repo, number)
        pull = (repo, number, head_sha)
        reasons, waiver, review_at = await _review_facts(
            client, rule, pull, inline=inline, named=named, reviews=reviews, base=base_ref
        )
    if review_at is not None:  # the review records decide: the guard orders the report after their Review 1
        named = {**named, "records": True, "review_at": review_at}
    a38: tuple[str, ...] = ()
    if inline:
        a38 = await _assessed(client, repo, number, head_sha, covered, base=base_ref, context=context, **named)
    # every later read (files, reviews) names the pull request, not the commit: the facts belong to `head_sha` only
    # while it is still the head after all of them, and to `base_ref` only while it is still the base: its rule, its
    # required checks and whether Review 2 follows the merge were read for that base
    again = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    if ops.obj(again.get("head")).get("sha") != head_sha or ops.obj(again.get("base")).get("ref") != base_ref:
        raise HeadMoved
    mergeable = data.get("mergeable")
    state = checks_state(runs, statuses)
    report_ok = not a38 if inline else trusted.get(guard_check) == "success"
    return Facts(
        repo=repo,
        number=number,
        open=data.get("state") == "open" and data.get("merged") is not True,
        draft=data.get("draft") is True,
        head_sha=head_sha,
        head_ref=str(head.get("ref")),
        base_ref=base_ref,
        mergeable=mergeable if isinstance(mergeable, bool) else None,
        checks="failure" if not_green and state == "success" else state,
        failing=failing + not_green,
        missing=missing,
        report_ok=report_ok,
        head_repo=head_repo if isinstance(head_repo, str) else "",
        truncated=found["truncated"] is True,
        same_repo=isinstance(head_repo, str) and isinstance(base_repo, str) and head_repo.lower() == base_repo.lower(),
        ci_changed=ci_changed,
        shared=any(other != number and sha == head_sha for other, sha in sharing.items()),
        review_reasons=reasons,
        waiver=waiver,
        a38_reasons=a38,
    )


def _keep[K, V](found: dict[K, V], key: K, value: V) -> None:
    """Set `key` in a bounded map: the oldest entries go first once it holds `MAX_KEPT`."""
    found.pop(key, None)
    found[key] = value
    while len(found) > MAX_KEPT:
        del found[next(iter(found))]


@dataclass
class Gate:
    """The daemon's state of the gate, each map bounded (`MAX_KEPT`)."""

    published: dict[tuple[str, str], str] = field(default_factory=dict)
    """(repository, head) -> the verdict published last on that commit (`digest`), so an unchanged one is not posted."""
    judged: dict[tuple[str, int], tuple[str, float]] = field(default_factory=dict)
    """(repository, number) -> the head judged last and when (the sweep's choice, `withdraw`'s head)."""
    released: dict[tuple[str, int], None] = field(default_factory=dict)
    """(repository, run ID) of held runs this daemon approved."""
    heads: dict[tuple[str, str], int] = field(default_factory=dict)
    """(repository, head) -> pull request, so an event that names only its commit finds its pull request."""
    quiet: dict[tuple[str, str], float] = field(default_factory=dict)
    """(repository, head) -> until when events that name only this commit are the gate's own (`QUIET_S`)."""
    known: dict[str, None] = field(default_factory=dict)
    """Repositories an event named, for the sweep."""
    wanted: set[tuple[str, int | None, str | None]] = field(default_factory=set)
    """(repository, number, head) the events named since the last round."""
    deferred: dict[tuple[str, int | None, str | None], float] = field(default_factory=dict)
    """Suite events inside a commit's quiet window (`wake`) -> when that window ends: judged then (`targets_of`)."""
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    active: bool = False
    """Set by `run` once the gate runs on this device: before, events are not queued."""
    clock: Callable[[], float] = time.monotonic


ATTRIBUTE = "github_approval_gate"


def gate_for(context: Any) -> Gate:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Gate):
        return found
    made = Gate()
    setattr(context, ATTRIBUTE, made)
    return made


def wake(context: Any, item: Mapping[str, Any]) -> bool:
    """Note an event of the feed for the next round (`events.route`); whether it named something the gate judges."""
    event, repo = item.get("event"), item.get("repo")
    if event not in WAKING or not isinstance(repo, str) or not approval_policy.PATTERN_RE.fullmatch(repo):
        return False
    number = item.get("number")
    sha = item.get("head_sha")
    found = (
        repo,
        number if type(number) is int and number > 0 else None,
        sha if isinstance(sha, str) and ops.SHA_RE.fullmatch(sha) else None,
    )
    if found[1] is None and found[2] is None:
        return False
    gate = gate_for(context)
    if not gate.active or len(gate.wanted) >= MAX_KEPT:
        return False  # the gate does not run here (nothing would ever take the queue), or the sweep covers the rest
    # GitHub names the pull requests of a same-repository head in a suite's event too, so the number says nothing about
    # whose suite it is; the commit the gate just published on does
    own = event == "check_suite" and found[2] is not None
    quiet = gate.quiet.get((repo.lower(), str(found[2])), 0.0)
    if own and quiet > gate.clock():
        # most likely the suite of the gate's own check run - but agent CI posts through the same App, so the suite may
        # also have finished agent CI's checks: never dropped, it is judged once the quiet window ended (`due`)
        _keep(gate.deferred, found, quiet)
        gate.wake.set()  # a wait that began before is ended, so the next one ends when this event is due (`pause`)
        return False
    gate.wanted.add(found)
    _keep(gate.known, repo.lower(), None)
    gate.wake.set()
    return True


def digest(conclusion: str, reasons: tuple[str, ...], head_sha: str) -> str:
    return hashlib.sha256(repr((conclusion, reasons, head_sha)).encode()).hexdigest()


async def publish(client: GitHubClient, gate: Gate, check_name: str, decision: Decision, facts: Facts) -> bool:
    """Create the check run of the verdict on the head (module docstring); False when the same verdict was published
    on this head before."""
    key, value = (facts.repo.lower(), facts.head_sha), digest(decision.conclusion, decision.reasons, facts.head_sha)
    if gate.published.get(key) == value:
        return False
    title, text = summary(decision, facts.head_sha)
    await client.request(
        "POST",
        f"/repos/{facts.repo}/check-runs",
        body={
            "name": check_name,
            "head_sha": facts.head_sha,
            "status": "completed",
            "conclusion": decision.conclusion,
            "output": {"title": title, "summary": text},
        },
    )
    _keep(gate.published, key, value)
    _keep(gate.quiet, key, gate.clock() + QUIET_S)
    return True


async def withdraw(client: GitHubClient, gate: Gate, check_name: str, *, repo: str, number: int, why: str) -> bool:
    """When a pull request cannot be judged: a success the gate published on the last head it knows of the pull
    request is replaced by a `failure` naming `why` (module docstring, "Dismissal"); False when there is none."""
    last = gate.judged.get((repo.lower(), number))
    if last is None:
        return False
    head = last[0]
    if gate.published.get((repo.lower(), head)) != digest("success", (), head):
        return False
    decision = Decision(False, (f"{UNREADABLE}: {why}",), False, None)
    facts = Facts(repo, number, True, False, head, "", "", None, "none")
    return await publish(client, gate, check_name, decision, facts)


async def withdraw_repo(client: GitHubClient, gate: Gate, check_name: str, *, repo: str, why: str) -> list[int]:
    """When a repository's rule cannot be read: `withdraw` for every pull request of it the gate judged; the numbers
    whose success was withdrawn. A failure to write one is logged by the caller's round, the others still go."""
    withdrawn: list[int] = []
    for owner, number in list(gate.judged):
        if owner != repo.lower():
            continue
        try:
            if await withdraw(client, gate, check_name, repo=repo, number=number, why=why):
                withdrawn.append(number)
        except GitHubError:
            continue
    return withdrawn


async def release(client: GitHubClient, gate: Gate, rule: approval_policy.Rule, facts: Facts) -> list[int]:
    """Approve the held initial `pull_request` runs of the head (module docstring); the run IDs approved."""
    # the filters go as parameters: a query inside the path is replaced by the client's own (`per_page`); one page of
    # 100 runs, more held runs of one head wait for the next judgment
    answer = await client.request(
        "GET",
        f"/repos/{facts.repo}/actions/runs",
        params={"head_sha": facts.head_sha, "status": "action_required", "event": "pull_request", "per_page": 100},
    )
    runs = ops.obj(answer.data).get("workflow_runs")
    if not isinstance(runs, list):
        raise ops.invalid()
    approved: list[int] = []
    for raw in runs:
        run = ops.obj(raw)
        run_id, path = run.get("id"), run.get("path")
        if type(run_id) is not int or (facts.repo.lower(), run_id) in gate.released:
            continue
        if run.get("head_sha") != facts.head_sha or run.get("run_attempt") != 1 or run.get("event") != "pull_request":
            continue
        if run.get("status") != "completed" or run.get("conclusion") != "action_required":
            continue  # only a run GitHub holds; the filter of the listing is checked again here
        source = run.get("head_repository")
        source_name = source.get("full_name") if isinstance(source, Mapping) else None
        if (
            not isinstance(source_name, str)
            or source_name.lower() != facts.head_repo.lower()
            or run.get("head_branch") != facts.head_ref
        ):
            continue  # a run of another fork or branch at the same commit is no run of this pull request
        if not isinstance(path, str) or path.split("@", 1)[0] in rule.never_release:
            continue
        await client.request("POST", f"/repos/{facts.repo}/actions/runs/{run_id}/approve")
        _keep(gate.released, (facts.repo.lower(), run_id), None)
        approved.append(run_id)
    return approved


async def judge(
    client: GitHubClient,
    gate: Gate,
    policy: approval_policy.Policy,
    rule: approval_policy.Rule,
    *,
    repo: str,
    number: int,
    classes: bool = False,
    context: Any = None,
    reviews: ReviewFacts | None = None,
) -> Decision:
    """Read, judge, release held runs and publish for one pull request; `classes` the hub's switch `finding_classes`
    (`review_once.held`); `context` the daemon's, for the local CI records (`read_facts`); `reviews` the hub's review
    facts of a head (module docstring, "Review records")."""
    inline, removed = policy.a38_for(repo)
    named: dict[str, Any] = {"classes": True} if classes else {}  # only named while the switch is on
    if reviews is not None:
        named["reviews"] = reviews
    facts = await read_facts(
        client,
        rule,
        repo,
        number,
        policy.check_name,
        inline=inline,
        guard_removed=removed,
        accounts=policy.a38_accounts,
        covered=policy.a38_org_covered,
        context=context,
        **named,
    )
    _keep(gate.heads, (repo.lower(), facts.head_sha), number)
    _keep(gate.judged, (repo.lower(), number), (facts.head_sha, gate.clock()))
    decision = evaluate(rule, facts)
    if decision.release_runs and removed:
        # held runs only where `a38.guard_removed` names the repository: no guard workflow runs there, so the gate is
        # their only approver; a repository whose guard still runs keeps its guard's `workflow_approval` (module
        # docstring, "Held CI runs")
        await release(client, gate, rule, facts)
    if facts.open:
        await publish(client, gate, policy.check_name, decision, facts)
    return decision


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.github approval_gate {text}\n")
    context.log.flush()


async def rule_of(client: GitHubClient, policy: approval_policy.Policy, repo: str) -> approval_policy.Rule:
    """The repository's rule: the central one, narrowed by the override of its trusted default branch
    (`approval_policy.OVERRIDE_PATH`; none there is the central rule)."""
    meta = ops.obj((await client.request("GET", f"/repos/{repo}")).data)
    branch = meta.get("default_branch")
    if not isinstance(branch, str) or not approval_policy.BRANCH_RE.fullmatch(branch):
        raise GitHubError("invalid_response")
    answer = await absent.contents(client, repo, approval_policy.OVERRIDE_PATH, branch)
    if answer is None:
        return policy.rule
    content = answer.data.get("content") if isinstance(answer.data, dict) else None  # a directory is no file
    if not isinstance(content, str):
        raise approval_policy.PolicyInvalid("override is no file")
    try:
        data = json.loads(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise approval_policy.PolicyInvalid("override is no JSON") from None
    return approval_policy.override(policy.rule, data)


async def apps(context: Any) -> list[app.App]:
    """The GitHub Apps of the organizations' company records this device holds (ADR-681); never a person's record."""
    return [made for _record, made in await app_records(context)]


async def app_records(context: Any) -> list[tuple[Any, app.App]]:
    """`apps` with the record (`identities.Identity`) each App comes from, so a caller can judge who may act with it
    (`labeller.company_app`, `identity.usable_in`)."""
    from agent_runner.credentials import identities  # noqa: PLC0415
    from agent_runner.orgs.db import session  # noqa: PLC0415

    async with session(context.pool) as conn:
        ids = await identities.cached_ids(conn)
    found: list[tuple[Any, app.App]] = []
    for identity_id in ids:
        meta = await identities.meta(context, identity_id)
        if meta is None or meta.owner_kind != identities.ORG:
            continue
        try:
            async with identities.opened(context, meta) as body:
                made = app.app_of(body)
        except Exception as exc:  # a record that does not open is skipped, the others still serve
            _line(context, f"record_unusable error={type(exc).__name__}")
            continue
        if made is not None:
            found.append((meta, made))
    return found


def app_for(found: Iterable[app.App], owner: str) -> app.App | None:
    """The App whose installation names `owner` (the GitHub account of the repository)."""
    for candidate in found:
        if any(account.lower() == owner.lower() for _number, account in candidate.installations):
            return candidate
    return None


def targets_of(
    gate: Gate, policy: approval_policy.Policy, *, sweep: bool
) -> tuple[dict[str, set[int]], dict[str, set[str]]]:
    """The pull requests (by number) and commits (by head) of the round, per repository the rule applies to
    (`Policy.serves`, inventory): what the events named since the last round, and for a sweep every repository an
    event named before. Whether the gate reaches one of them is the organization's record's decision (`run_once`,
    `app_for`; module docstring, "Identity"); the inventory never grants access."""
    now = gate.clock()
    for found, until in list(gate.deferred.items()):
        if until <= now:
            del gate.deferred[found]
            gate.wanted.add(found)
    wanted, gate.wanted = gate.wanted, set()
    numbers: dict[str, set[int]] = {}
    commits: dict[str, set[str]] = {}
    for repo, number, sha in wanted:
        if not policy.serves(repo):
            continue
        if number is not None:
            numbers.setdefault(repo.lower(), set()).add(number)
        elif sha is not None:
            commits.setdefault(repo.lower(), set()).add(sha)
    if sweep:
        for repo in gate.known:
            if policy.serves(repo):
                numbers.setdefault(repo, set())
    return numbers, commits


async def _swept(client: GitHubClient, gate: Gate, repo: str) -> set[int]:
    """The open pull requests a sweep judges: a head not judged yet, or judged longer than `REJUDGE_S` ago."""
    now = gate.clock()
    chosen: set[int] = set()
    for number, head in (await _open_numbers(client, f"/repos/{repo}/pulls")).items():  # GitHub lists open ones
        last = gate.judged.get((repo.lower(), number))
        if last is None or last[0] != head or now - last[1] >= REJUDGE_S:
            chosen.add(number)
    return chosen


async def judge_repo(
    context: Any,
    client: GitHubClient,
    policy: approval_policy.Policy,
    repo: str,
    *,
    numbers: set[int],
    commits: set[str],
    sweep: bool,
) -> int:
    """Judge the named pull requests of one repository, those of the named commits, and on a sweep the open ones
    `_swept` chooses; the number judged. A pull request that cannot be judged loses a success of its last head
    (`withdraw`)."""
    gate = gate_for(context)
    try:
        rule = await rule_of(client, policy, repo)
    except (GitHubError, approval_policy.PolicyInvalid) as error:
        why = error.kind if isinstance(error, GitHubError) else "the repository's override is invalid"
        await withdraw_repo(client, gate, policy.check_name, repo=repo, why=why)
        raise
    targets = set(numbers)
    for sha in sorted(commits):
        known = gate.heads.get((repo.lower(), sha))
        targets |= (
            {known} if known is not None else set(await _open_numbers(client, f"/repos/{repo}/commits/{sha}/pulls"))
        )
    if sweep:
        targets |= await _swept(client, gate, repo)
    judged = 0
    # the hub's switch `finding_classes` of the newest device state (ADR-2294); off, the calls are those of before
    switch: dict[str, Any] = {"classes": True} if review_once.held() else {}
    if review_records.published() is not False:  # pull request records (module docstring, "Review records")
        switch["reviews"] = functools.partial(review_records.read, context)
    for number in sorted(targets):
        try:
            decision = await judge(client, gate, policy, rule, repo=repo, number=number, context=context, **switch)
        except HeadMoved:  # its head or its base
            _line(context, f"head_moved repo={repo} number={number}")
            gate.wanted.add((repo, number, None))  # the next round judges it as it is then, on consistent facts
            gate.wake.set()
            continue
        except GitHubError as error:
            _line(context, f"judge_failed repo={repo} number={number} error={error.kind}")
            try:
                await withdraw(client, gate, policy.check_name, repo=repo, number=number, why=error.kind)
            except GitHubError as again:
                _line(context, f"withdraw_failed repo={repo} number={number} error={again.kind}")
            continue
        judged += 1
        _line(context, f"judged repo={repo} number={number} approve={str(decision.approve).lower()}")
    return judged


async def run_once(context: Any, policy: approval_policy.Policy, *, sweep: bool) -> int:
    """One round (module docstring, "When it judges"): the number of pull requests judged."""
    numbers, commits = targets_of(gate_for(context), policy, sweep=sweep)
    if not numbers and not commits:
        return 0
    found = await apps(context)
    judged = 0
    for repo in sorted(set(numbers) | set(commits)):
        chosen = app_for(found, repo.split("/", 1)[0])
        if chosen is None:
            _line(context, f"no_app repo={repo}")
            continue
        try:
            async with ops.app_client(context, chosen, app.Scope(TYPE, repo)) as client:
                judged += await judge_repo(
                    context,
                    client,
                    policy,
                    repo,
                    numbers=numbers.get(repo, set()),
                    commits=commits.get(repo, set()),
                    sweep=sweep,
                )
        except app.NotInstalled:
            _line(context, f"not_installed repo={repo}")
        except approval_policy.PolicyInvalid as invalid:
            _line(context, f"override_invalid repo={repo} reason={str(invalid)[:200]}")
        except (GitHubError, ops.NotConnected) as error:
            _line(context, f"round_failed repo={repo} error={getattr(error, 'kind', type(error).__name__)}")
    return judged


def pause(gate: Gate, swept: float) -> float:
    """How long the daemon waits for an event: until the next sweep (`SWEEP_S` after the last one) or until a deferred
    event is due, whichever comes first."""
    now = gate.clock()
    wait = SWEEP_S - (now - swept)
    if gate.deferred:
        wait = min(wait, min(gate.deferred.values()) - now)
    return max(wait, 0.0)


def placed(context: Any) -> bool:
    """Whether this device runs the gate: switched on by its operator (`APPROVAL_GATE`) on a platform device."""
    identity = getattr(context, "identity", None)
    device = getattr(identity, "device", None)
    return getattr(context.config, "approval_gate", False) is True and getattr(device, "kind", None) == "platform"


async def run(context: Any) -> None:
    """The daemon task (module docstring, "Where it runs"): a round after every burst of events (`EVENT_MIN_S`) and a
    sweep every `SWEEP_S`."""
    from agent_runner.github import events  # noqa: PLC0415 - events hands its deliveries to `wake`

    if not placed(context):
        _line(context, "off device")
        return
    try:
        policy = approval_policy.load()
    except approval_policy.PolicyInvalid as invalid:
        _line(context, f"policy_invalid reason={str(invalid)[:200]}")
        return
    environment = approval_policy.environment_of(getattr(context.config, "hub_url", None))
    if not policy.enabled(environment):
        _line(context, f"off environment={environment}")
        return
    _line(context, f"on environment={environment}")
    gate = gate_for(context)
    gate.active = True
    swept = gate.clock()
    while not context.stopping.is_set():
        woke = await events.until(context, gate.wake, pause(gate, swept))
        if woke:
            await context.host.sleep(EVENT_MIN_S)
        gate.wake.clear()
        sweep = gate.clock() - swept >= SWEEP_S
        if sweep:
            swept = gate.clock()
        try:
            await run_once(context, policy, sweep=sweep)
        except Exception as exc:  # a failing round is logged and the loop goes on, as the watch's
            _line(context, f"round_crashed error={type(exc).__name__}")
