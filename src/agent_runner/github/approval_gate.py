"""agent.dfx.swiss as the only approval authority (ADR-871; daemon task `github_approval_gate`).

The gate is no operation: no session, workflow or label can ask it to approve. It judges every open pull request of a
repository the policy serves (`approval_policy`) by the same facts each time and publishes the verdict as the check
run `agent/approval` (the policy's `check_name`) on the pull request's head commit, created by the organization's
GitHub App. The repositories' rulesets require that check from that App alone (`integration_id`), so it is the merge
gate; a GitHub review approval counts for nothing there (ADR-871 section 4).

**When it judges** (`run`): the webhook feed (`events.route` hands every `pull_request`, `pull_request_review`,
`issue_comment`, `check_run`, `check_suite`, `workflow_run` and `status` event to `wake`) names the pull request or
the commit; a slow sweep (`SWEEP_S`) judges the open pull requests of every repository an event named before, so a
lost delivery costs at most `SWEEP_S`. Nothing polls while nothing changes.

**What it judges** (`evaluate`, a pure function of `Facts`): the pull request is open and no draft; its base is a base
of the policy and its head may target it (the release rule `develop` -> `staging` -> `main`); GitHub reports no
conflict (`mergeable` true); every check run and status of the head is green - none failed, cancelled, held or still
running, and at least one exists - leaving out the gate's own check; and, where the base asks for `a38` reviews, the
A38 guard's own review rule (`agent_cli.a38_review.evaluate_review_gate`: Review 1 on the head, Review 2 unless the
repository's trusted `one_review_authors` waive it, no blocking second run, no open review thread), with the owner's
Review 2 waiver line (`review2_waiver`: a comment of a listed account on the pull request, newer than the head commit,
whose first line starts with the prefix). The verdict names every reason that failed.

**Dismissal**: a check run belongs to one commit. A new head has no `agent/approval` until the gate judged it, so a
push takes the approval away at once, without any request. A verdict that changes on the same head (a check turned
red, a blocking Review 2) publishes a new run, which replaces the old one in GitHub's required checks.

**Held CI runs** (`release`): with `release_held_runs` the gate approves the initial `pull_request` runs of the head
that GitHub holds for a fork (`action_required`, `run_attempt` 1) once the base needs no reviews or Review 1 of the
head exists (ADR-692: CI after Review 1), never a workflow `never` names (the heavy suites), never a run of another
commit. It never dispatches, re-runs or cancels a run.

**Identity** (`_app`): only the organization's GitHub App record whose installation names the repository's owner
(ADR-681) - never a person's token, so the gate spends the App installation's own quota and a person's quota never.
Without such a record the round does nothing for that owner (`no_app`).

**Requests**: the pull request, the head's check runs and status (`merge.checks_of`), and for `a38` bases the guard's
reads (comments, files, the trusted `pr-guard.json`, commits, review threads); conditional reads of unchanged things
are free (ADR-370), and a verdict that did not change is not published again (`Gate.published`).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_runner.github import app, approval_policy, ops
from agent_runner.github.a38 import GuardApi, Transient
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.github.merge import GOOD_CONCLUSIONS, checks_of, checks_state

TYPE = "github.approval_gate"
"""The background reader's type (`app.WANTED`): its App token's permissions."""
SWEEP_S = 600.0
"""The fallback round over the open pull requests of the repositories an event named."""
EVENT_MIN_S = 10.0
"""A burst of events is judged together: the round waits this long after the first one."""
MAX_REASONS = 20
SUMMARY_LIMIT = 4000
SECOND_REVIEW_MISSING = "second review comment missing"
WAKING = frozenset(
    {"pull_request", "pull_request_review", "issue_comment", "check_run", "check_suite", "workflow_run", "status"}
)
CLOSED = "the pull request is not open"
DRAFT = "the pull request is a draft"
CONFLICT = "GitHub reports a merge conflict"
UNSETTLED = "GitHub has not computed whether the pull request merges yet"
NO_CHECKS = "no CI check ran on the head"
RUNNING = "CI on the head is still running"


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
    review_reasons: tuple[str, ...] = ()
    waiver: bool = False


@dataclass(frozen=True)
class Decision:
    approve: bool
    reasons: tuple[str, ...]
    release_runs: bool
    merge: str | None

    @property
    def conclusion(self) -> str:
        return "success" if self.approve else "failure"


def evaluate(rule: approval_policy.Rule, facts: Facts) -> Decision:
    """The verdict on `facts` under `rule` (module docstring)."""
    reasons: list[str] = []
    if not facts.open:
        reasons.append(CLOSED)
    if facts.draft:
        reasons.append(DRAFT)
    base = rule.base(facts.base_ref)
    if base is None:
        reasons.append(f"the base {facts.base_ref} is no base of the approval policy")
    elif not rule.head_allowed(facts.base_ref, facts.head_ref):
        reasons.append(f"the release rule does not allow {facts.head_ref} -> {facts.base_ref}")
    if facts.mergeable is False:
        reasons.append(CONFLICT)
    elif facts.mergeable is None:
        reasons.append(UNSETTLED)
    if facts.checks == "none":
        reasons.append(NO_CHECKS)
    elif facts.checks == "pending":
        reasons.append(RUNNING)
    elif facts.checks != "success":
        named = ", ".join(facts.failing[:MAX_REASONS]) or "a check"
        reasons.append(f"CI on the head is not green: {named}")
    review1 = True
    if base is not None and base.reviews == "a38":
        left = [reason for reason in facts.review_reasons if not (facts.waiver and reason == SECOND_REVIEW_MISSING)]
        reasons.extend(f"review: {reason}" for reason in left)
        review1 = set(facts.review_reasons) <= {SECOND_REVIEW_MISSING}
    allowed = base is not None and rule.head_allowed(facts.base_ref, facts.head_ref)
    release = rule.release_held_runs and facts.open and allowed and review1
    return Decision(not reasons, tuple(reasons[:MAX_REASONS]), release, None if base is None else base.merge)


def summary(decision: Decision, facts: Facts) -> tuple[str, str]:
    """The title and text of the check run (English; no names beyond the facts)."""
    short = facts.head_sha[:12]
    if decision.approve:
        title = f"Approved by agent.dfx.swiss for {short}"
        lines = ["Every condition of the approval policy holds for this head."]
        if decision.merge == "human":
            lines.append("A person merges into this base.")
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
        return super().request(method, relative)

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

    def resolve_own_user(self) -> tuple[int, str]:
        bot, slug = self.client.bot_id, self.client.company_app
        if bot is None or not slug:
            raise GuardError("guard identity unavailable")
        return bot, f"{slug}[bot]"


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def waived(rule: approval_policy.Rule, comments: Iterable[Mapping[str, Any]], committed_at: object) -> bool:
    """The owner's Review 2 waiver: a comment of an account `review2_waiver.accounts` names, created after the head
    commit (`committed_at`), whose first non-empty line starts with the prefix (case-insensitive)."""
    since = _time(committed_at)
    if since is None or not rule.waiver_accounts:
        return False
    for comment in comments:
        user = comment.get("user")
        account = user.get("id") if isinstance(user, Mapping) else None
        created = _time(comment.get("created_at"))
        body = comment.get("body")
        if type(account) is not int or account not in rule.waiver_accounts or created is None or created <= since:
            continue
        lines = [line.strip() for line in body.splitlines() if line.strip()] if isinstance(body, str) else []
        if lines and lines[0].lower().startswith(rule.waiver_prefix):
            return True
    return False


def reviews_sync(api: GateApi, rule: approval_policy.Rule, repo: str, number: int) -> tuple[tuple[str, ...], bool]:
    """The A38 guard's review rule on the pull request's head and the owner's waiver, as the guard reads them
    (synchronous: in a worker thread). A failure of the guard's reads is a reason, never a pass."""
    from agent_cli.a38_guard import collect_comments, fetch_pull, resolve_trusted_guard_config  # noqa: PLC0415
    from agent_cli.a38_review import evaluate_review_gate  # noqa: PLC0415
    from agent_cli.pr_guard_config import one_review_for  # noqa: PLC0415
    from agent_cli.readme_only import pull_markdown_and_guard_docs  # noqa: PLC0415

    guard: Any = api  # the guard's helpers name their own client class; `GateApi` answers the same calls
    try:
        snap = fetch_pull(guard, repo, number)
        trusted = resolve_trusted_guard_config(guard, snap)
        comments = collect_comments(guard, repo, number)
        markdown_only = pull_markdown_and_guard_docs(api, repo, number)[0]
        _ok, reasons = evaluate_review_gate(
            api,
            repo=repo,
            number=number,
            head=snap.head_sha,
            base_sha=snap.base_sha,
            author_id=snap.author_id,
            comments=comments,
            markdown_only=markdown_only,
            one_review_author=one_review_for(trusted.config, snap.author_login),
        )
        commit = api.get_json(f"/repos/{repo}/commits/{snap.head_sha}")
    except GuardError as error:
        return (f"review rule unreadable: {str(error)[:200]}",), False
    inner = commit.get("commit") if isinstance(commit, Mapping) else None
    committer = inner.get("committer") if isinstance(inner, Mapping) else None
    committed_at = committer.get("date") if isinstance(committer, Mapping) else None
    return tuple(str(reason) for reason in reasons), waived(rule, comments, committed_at)


async def read_facts(
    client: GitHubClient, rule: approval_policy.Rule, repo: str, number: int, check_name: str
) -> Facts:
    """The facts of pull request `number` (module docstring, "Requests")."""
    data = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    head, base = ops.obj(data.get("head")), ops.obj(data.get("base"))
    head_sha = ops.text(head.get("sha"), ops.SHA_RE)
    found = await checks_of(client, repo, head_sha)
    runs = [run for run in found["check_runs"] if run["name"] != check_name]
    statuses = [status for status in found["statuses"] if status["context"] != check_name]
    failing = tuple(
        [run["name"] for run in runs if run["status"] == "completed" and run["conclusion"] not in GOOD_CONCLUSIONS]
        + [status["context"] for status in statuses if status["state"] in ("failure", "error")]
    )
    base_ref = str(base.get("ref"))
    reasons: tuple[str, ...] = ()
    waiver = False
    base_rule = rule.base(base_ref)
    if base_rule is not None and base_rule.reviews == "a38":
        api = GateApi(client, asyncio.get_running_loop())
        try:
            reasons, waiver = await asyncio.to_thread(reviews_sync, api, rule, repo, number)
        except Transient as transient:
            raise transient.error from None
    mergeable = data.get("mergeable")
    return Facts(
        repo=repo,
        number=number,
        open=data.get("state") == "open" and data.get("merged") is not True,
        draft=data.get("draft") is True,
        head_sha=head_sha,
        head_ref=str(head.get("ref")),
        base_ref=base_ref,
        mergeable=mergeable if isinstance(mergeable, bool) else None,
        checks=checks_state(runs, statuses),
        failing=failing,
        review_reasons=reasons,
        waiver=waiver,
    )


@dataclass
class Gate:
    """The daemon's state of the gate."""

    published: dict[tuple[str, str], str] = field(default_factory=dict)
    """(repository, head) -> digest of the verdict published last, so an unchanged verdict is not posted again."""
    released: set[tuple[str, int]] = field(default_factory=set)
    """(repository, run ID) of held runs this daemon approved."""
    wanted: set[tuple[str, int | None, str | None]] = field(default_factory=set)
    """(repository, number, head) the events named since the last round."""
    known: dict[str, set[int]] = field(default_factory=dict)
    """Repository -> open pull requests seen, for the sweep."""
    heads: dict[tuple[str, str], int] = field(default_factory=dict)
    """(repository, head) -> pull request, so a check event that names only its commit finds its pull request."""
    wake: asyncio.Event = field(default_factory=asyncio.Event)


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
    gate.wanted.add(found)
    gate.wake.set()
    return True


def digest(decision: Decision, facts: Facts) -> str:
    return hashlib.sha256(repr((decision.conclusion, decision.reasons, facts.head_sha)).encode()).hexdigest()


async def publish(client: GitHubClient, gate: Gate, check_name: str, decision: Decision, facts: Facts) -> bool:
    """Create the check run of the verdict on the head (module docstring); False when the same verdict was published
    on this head before."""
    key, value = (facts.repo.lower(), facts.head_sha), digest(decision, facts)
    if gate.published.get(key) == value:
        return False
    title, text = summary(decision, facts)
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
    gate.published[key] = value
    return True


async def release(client: GitHubClient, gate: Gate, rule: approval_policy.Rule, facts: Facts) -> list[int]:
    """Approve the held initial `pull_request` runs of the head (module docstring); the run IDs approved."""
    runs = await client.items(
        f"/repos/{facts.repo}/actions/runs?head_sha={facts.head_sha}&status=action_required&event=pull_request",
        key="workflow_runs",
        max_pages=3,
    )
    approved: list[int] = []
    for raw in runs:
        run = ops.obj(raw)
        run_id, path = run.get("id"), run.get("path")
        if type(run_id) is not int or (facts.repo.lower(), run_id) in gate.released:
            continue
        if run.get("head_sha") != facts.head_sha or run.get("run_attempt") != 1 or run.get("event") != "pull_request":
            continue
        if not isinstance(path, str) or path.split("@", 1)[0] in rule.never_release:
            continue
        await client.request("POST", f"/repos/{facts.repo}/actions/runs/{run_id}/approve")
        gate.released.add((facts.repo.lower(), run_id))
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
) -> Decision:
    """Read, judge, release held runs and publish for one pull request."""
    facts = await read_facts(client, rule, repo, number, policy.check_name)
    gate.heads[(repo.lower(), facts.head_sha)] = number
    known = gate.known.setdefault(repo.lower(), set())
    if facts.open:
        known.add(number)
    else:
        known.discard(number)
    decision = evaluate(rule, facts)
    if decision.release_runs:
        await release(client, gate, rule, facts)
    if facts.open:
        await publish(client, gate, policy.check_name, decision, facts)
    return decision


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.github approval_gate {text}\n")
    context.log.flush()


async def rule_of(client: GitHubClient, policy: approval_policy.Policy, repo: str) -> approval_policy.Rule:
    """The repository's rule: the central one with the override of its trusted default branch
    (`approval_policy.OVERRIDE_PATH`; none there is the central rule)."""
    meta = ops.obj((await client.request("GET", f"/repos/{repo}")).data)
    branch = meta.get("default_branch")
    if not isinstance(branch, str) or not approval_policy.BRANCH_RE.fullmatch(branch):
        raise GitHubError("invalid_response")
    try:
        answer = await client.request(
            "GET",
            f"/repos/{repo}/contents/{approval_policy.OVERRIDE_PATH}",
            params={"ref": branch},
        )
    except GitHubError as error:
        if error.kind == "not_found":
            return policy.rule
        raise
    content = answer.data.get("content") if isinstance(answer.data, dict) else None  # a directory is no file
    if not isinstance(content, str):
        raise approval_policy.PolicyInvalid("override is no file")
    try:
        data = json.loads(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise approval_policy.PolicyInvalid("override is no JSON") from None
    return approval_policy.override(policy.rule, data)


async def _numbers(client: GitHubClient, path: str) -> set[int]:
    found: set[int] = set()
    for raw in await client.items(path, max_pages=3):
        item = ops.obj(raw)
        number = item.get("number")
        if type(number) is int and number > 0 and item.get("state") == "open":
            found.add(number)
    return found


async def apps(context: Any) -> list[app.App]:
    """The GitHub Apps of the organizations' company records this device holds (ADR-681); never a person's record."""
    from agent_runner.credentials import identities  # noqa: PLC0415
    from agent_runner.orgs.db import session  # noqa: PLC0415

    async with session(context.pool) as conn:
        ids = await identities.cached_ids(conn)
    found: list[app.App] = []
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
            found.append(made)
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
    """The pull requests (by number) and commits (by head) of the round, per repository the policy serves: what the
    events named since the last round, and for a sweep every repository an event named before."""
    wanted, gate.wanted = gate.wanted, set()
    numbers: dict[str, set[int]] = {}
    commits: dict[str, set[str]] = {}
    for repo, number, sha in wanted:
        if not policy.serves(repo):
            continue
        if number is not None:
            numbers.setdefault(repo, set()).add(number)
        elif sha is not None:
            commits.setdefault(repo, set()).add(sha)
    if sweep:
        for repo in list(gate.known):
            numbers.setdefault(repo, set())
    return numbers, commits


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
    """Judge the named pull requests of one repository, those of the named commits, and on a sweep its open ones; the
    number judged."""
    gate = gate_for(context)
    rule = await rule_of(client, policy, repo)
    targets = set(numbers)
    for sha in sorted(commits):
        known = gate.heads.get((repo.lower(), sha))
        targets |= {known} if known is not None else await _numbers(client, f"/repos/{repo}/commits/{sha}/pulls")
    if sweep:
        targets |= await _numbers(client, f"/repos/{repo}/pulls?state=open")
    judged = 0
    for number in sorted(targets):
        try:
            decision = await judge(client, gate, policy, rule, repo=repo, number=number)
        except GitHubError as error:
            _line(context, f"judge_failed repo={repo} number={number} error={error.kind}")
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


async def run(context: Any) -> None:
    """The daemon task: off unless the policy loads and its switch is on for this device's environment; then a round
    after every burst of events (`EVENT_MIN_S`) and a sweep every `SWEEP_S`."""
    from agent_runner.github import events  # noqa: PLC0415 - events hands its deliveries to `wake`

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
    while not context.stopping.is_set():
        woke = await events.until(context, gate.wake, SWEEP_S)
        if woke:
            await context.host.sleep(EVENT_MIN_S)
        gate.wake.clear()
        try:
            await run_once(context, policy, sweep=not woke)
        except Exception as exc:  # a failing round is logged and the loop goes on, as the keeper's
            _line(context, f"round_crashed error={type(exc).__name__}")
