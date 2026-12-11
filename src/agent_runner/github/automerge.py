"""Auto-merge on the watching device: the facts the hub decides on and the merge it orders (ADR-695 section 10 points 3
and 5, `contracts/changes/ADR-695.md`; 05-runner.md section 11.5).

The hub decides auto-merge (ADR-820, E-76); this module measures and carries out, and decides nothing. A link of the
central watch (`github.watch`, ADR-608) whose assignment item carries `auto_merge` is a candidate the hub chose; for it
the watch reports the facts of the pull request's current head (`item`) and carries out an `attempt` the hub ordered
(`carry_out`), each with the merge account the hub names (`identity_id`, an organization's company record, ADR-681) and
with no other identity.

**Order** (`order_of`): the item's `auto_merge` as the contract gives it - `identity_id`, `protected_paths`,
`release_bases`, `checks` and `attempt` (null or `{id, head_key, facts_key}`). An order that misses a field or holds
one out of form is no order: its facts are reported null (ADR-820 section 4, `decision_missing`), never filled with a
default of the device's own, and its attempt is not carried out.

**Facts** (`read_facts`), every one a flag, a state word, a count or a time - no name, path or text of the repository
reaches the hub; the head and the facts only as opaque keys (`crypto.prnotice.head_key`, `facts_key`). A fact that
cannot be read is its failing value (below), never a pass; a pull request, trusted configuration or head that cannot be
read at all, or a head that moved while the facts were read (`Moved`), is no facts at all (null):

- `open`, `draft`, `fork` (the head's repository is not the base's, also a deleted fork), `mergeable` (GitHub's
  `mergeable` true and `mergeable_state` `clean`) of `GET /pulls/{n}`;
- from the trusted `.github/pr-guard.json` on the default branch's tip (`trusted_config`; a missing file is the
  defaults, a file the guard's own schema refuses, `agent_cli.pr_guard_config`, is no facts): `base_listed` (the
  base in `auto_merge.bases`, default `["develop"]`), `base_excluded` (in `a38.exclude`), and the repository's
  `auto_merge.protected_paths`; `base_release` (one of the hub's `release_bases`), `base_default` (the default
  branch), `base_release_rule` (a base of the release rule of spec 16 section 18.2 in the shipped approval policy,
  `approval_policy`: a base that takes only named heads; true when the policy does not load);
- `draft_hold` as lifecycle reconciliation reads it (`agent_cli.a38_guard.load_draft_hold`, released by a first-run
  review comment on the head that is newer than the hold, as `agent_cli.pr_lifecycle._draft_hold_state` classifies it):
  `none`, `held`, `pending`, else `unavailable`;
- `guard`: the newest commit status `A38 / report (<base>)` on the head that one of the guard's accounts posted
  (`approval_policy` `a38.accounts`, `approval_gate.trusted_states`): `success`, `failure` (also `error`), `pending`,
  `missing`; unread `failure`;
- `review2`: the newest second-run review comment the guard counts on the head (`agent_cli.a38_review`, the selection
  of `evaluate_review_gate`): `clean` with defects 0, `defects` with any (also a blocking one), `waived` for an opener
  in `one_review_authors` of the trusted file with no second run (or only a stale one), else `missing` - also when it
  cannot be read;
- `checks`: the check runs and statuses of the head together with those of GitHub's merge commit (`merge_commit_sha`)
  as Ready reads them (`merge.checks_state` over both lists): `failure`, `pending`, `success`, `none`; a list read only
  in part, or not at all, `failure`. Stricter for what the trusted file's `lifecycle` requires (`required_lifecycle`:
  `required_workflows`, the `conditional_workflows` the base or a label of the pull request selects, and the
  `required_checks` of those workflows, matched as `agent_cli.pr_lifecycle.required_check_matches` does): every
  required workflow needs its deciding run on the head or the merge commit (`GET /actions/runs`, `workflows_state`) and
  every required check a run or status on them (`required_state`), each `success` only - a skipped, neutral, cancelled
  or other conclusion is `failure`, one that is missing or still runs `pending`;
- `migrations`: `undeclared` when the base declares no `.agent/migrations.json`, else the head's status
  `agent/migrations` (`success`, `failure` also for `error`, `pending`, `missing`); unread `failure`;
- `changes_requested`: a review `CHANGES_REQUESTED` that is the newest approving, requesting or dismissed review of its
  author; `approvals`: the accounts whose newest review of the head approved it (`criteria.approvals_of`, at most 100);
  unread true and 0;
- `criteria`: the merge account is none of the people of the head (decision D4, always, `duties_apart`: its own
  GitHub user, `FactsApi.resolve_own_user`, is not the pull request's author, not the author or committer of a commit
  of the pull request, and did not post the Review 1 or Review 2 comment the guard counts), and the workgroup's merge
  criteria and separate duties hold for it (`criteria.refusal` of ADR-094 sections 5-6 on the verdicts and committers
  this device knows; the merger is no session); unread false - also an own user or a list of comments that cannot be
  read;
- `protected`: a changed path (or the old path of a rename) matches the hub's `protected_paths` or the repository's
  (`gitignore`-like globs, `matches`); a list GitHub cuts (`MAX_FILES`, fewer files than `changed_files`) or one that
  cannot be read is protected;
- `named_checks`: `none` without named checks, else over each name the head's runs and statuses (both lists):
  `failure` when one failed, `missing` when one is absent, `pending` while one runs, else `success`; unread `failure`;
- `head_at`: when the head reached the pull request's branch - the newest of the head commit's committer time (which
  the author sets and may backdate) and the time GitHub's repository activity (`GET /activity` of the head branch)
  names for the push that set the branch to the head; without such a push time (none listed, a fork, a list that does
  not read) the time of the read, so a quiet time always waits a full period. `facts_key` leaves `head_at` out
  (`prnotice.UNKEYED`): a time of the read differs on every read and would turn every ordered merge `outdated`, an
  endless loop of orders; the head key pins the head and the hub checks the quiet time on the reported `head_at` - with
  the time of the read a quiet time never passes (fail closed), without a quiet time the merge goes on.

**Attempt** (`carry_out`): an attempt ID is carried out at most once on this device - its row in
`runner.auto_merge_attempt` is written before anything else (`begin`), and an ID with a row is never carried out again,
also after a restart. Right before the merge call the facts are read again; only when the head key and the facts key
are the ones the hub decided on does the device call `PUT /repos/{r}/pulls/{n}/merge` with `sha` = that head and
`merge_method` `merge`, with the merge account (`MERGE_TYPE` scope); GitHub's `405` is `refused` `rights_denied`, `409`
`refused` `merge_outdated`, any other failure `refused` `upstream_error` (`github_not_connected` when the account
cannot be opened); otherwise the attempt is `outdated` and nothing is called. The outcome is kept until the hub took the
report that carried it (`outcome_of`, `acknowledge`); a row the daemon stopped in during the merge call is settled by
the pull request itself: `merged` when GitHub reports it merged, else `outdated`.

Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_cli.pr_guard_config import load_pr_guard_config
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.github import app, approval_gate, approval_policy, keeper, merge, migration_numbers, ops
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.rules import branch_valid
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.orgs.db import session as store_session
from agent_runner.reviews import criteria, store
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv

CONFIG_PATH = ".github/pr-guard.json"
DEFAULT_BASES = ("develop",)
MIGRATIONS = "agent/migrations"
MERGE_TYPE = "github.merge"
"""The scope of the merge call's client (`app.WANTED`: `contents: write`)."""
READS = ("pull_requests", "issues", "checks", "statuses", "actions")
"""What the facts' client reads beyond `contents` (`app.reading`): the pull request, its files, reviews, comments,
commits and timeline, the head's check runs, statuses and workflow runs (the repository activity is `contents`)."""
WORKFLOW_PAGES = 10
"""At most this many pages of a commit's workflow runs; a longer list does not read (`failure`)."""
MAX_FILES = 3000
"""GitHub lists at most this many files of a pull request: a list that long may be cut (`protected`)."""
FILE_PAGES = MAX_FILES // 100
MAX_APPROVALS = 100
MAX_COMMITS = 250
"""GitHub lists at most this many commits of a pull request: a list that long may be cut (`criteria` false)."""
MERGED, REFUSED, OUTDATED = "merged", "refused", "outdated"
REFUSALS: Mapping[int | None, str] = {405: "rights_denied", 409: "merge_outdated"}
"""GitHub's refusals of the merge call as `github.merge` passes them on (`merge._put`); any other is
`upstream_error`."""
DECISIVE = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
"""The review states that replace an author's earlier one; `COMMENTED` and `PENDING` change nothing."""
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")
NAME_MAX = 1024


class Unread(Exception):
    """A source every fact needs (the trusted configuration) does not read in its form: no facts."""


class Moved(Exception):
    """The head moved while the facts were read: no facts (the next round reads the new head)."""


@dataclass(frozen=True)
class Attempt:
    id: str
    head_key: str
    facts_key: str


@dataclass(frozen=True)
class Order:
    """The hub's `auto_merge` of an assignment item (module docstring, "Order")."""

    identity_id: str
    protected_paths: tuple[str, ...]
    release_bases: frozenset[str]
    checks: tuple[str, ...]
    attempt: Attempt | None


@dataclass(frozen=True)
class Keys:
    """`k_head` and `k_facts` of the link's workgroup epoch (`crypto.prnotice`)."""

    head: bytes
    facts: bytes


@dataclass(frozen=True)
class Target:
    """One link the watch reads for auto-merge (`watch.Link`'s part of it)."""

    wg_id: str
    epoch: int
    tag: str
    task_id: str
    session_id: str
    repo: str
    number: int
    keys: Keys

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.wg_id, self.epoch, self.tag)


@dataclass(frozen=True)
class Read:
    """The facts of one head and that head."""

    facts: dict[str, Any]
    head_sha: str


def keys_of(workgroup_key: bytes) -> Keys:
    return Keys(prnotice.head_mac_key(workgroup_key), prnotice.facts_mac_key(workgroup_key))


def _names(value: object, low: int, high: int) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not low <= len(value) <= high:
        return None
    if not all(isinstance(item, str) and 0 < len(item) <= NAME_MAX for item in value):
        return None
    return tuple(value)


def attempt_of(value: object) -> Attempt | None:
    """An attempt `{id, head_key, facts_key}` in its form, else None."""
    if not isinstance(value, Mapping):
        return None
    ident, head, facts = value.get("id"), value.get("head_key"), value.get("facts_key")
    if not isinstance(ident, str) or not UUID_RE.fullmatch(ident):
        return None
    if not isinstance(head, str) or not KEY_RE.fullmatch(head) or not isinstance(facts, str):
        return None
    return Attempt(ident, head, facts) if KEY_RE.fullmatch(facts) else None


def order_of(value: object) -> Order | None:
    """The order of an item's `auto_merge` (module docstring), None when a field is missing or out of form."""
    if not isinstance(value, Mapping):
        return None
    identity, attempt = value.get("identity_id"), value.get("attempt", ...)
    paths = _names(value.get("protected_paths"), 1, 64)
    bases = _names(value.get("release_bases"), 1, 16)
    checks = _names(value.get("checks"), 0, 20)
    if not isinstance(identity, str) or not UUID_RE.fullmatch(identity) or attempt is ...:
        return None
    if paths is None or bases is None or checks is None:
        return None
    ordered = attempt_of(attempt)
    if attempt is not None and ordered is None:
        return None
    return Order(identity, paths, frozenset(bases), checks, ordered)


# -- the facts -------------------------------------------------------------------------------------------------------


def _glob(pattern: str) -> re.Pattern[str]:
    """A `gitignore`-like pattern: `**/` any directories, `**` anything, `*` and `?` within one path segment; a pattern
    without a slash matches in every directory, a directory's pattern also what lies below it."""
    text = pattern.strip("/") if pattern.strip("/") else pattern
    found = [] if "/" in text else ["(?:.*/)?"]
    index = 0
    while index < len(text):
        if text.startswith("**/", index):
            found.append("(?:.*/)?")
            index += 3
        elif text.startswith("**", index):
            found.append(".*")
            index += 2
        elif text[index] == "*":
            found.append("[^/]*")
            index += 1
        elif text[index] == "?":
            found.append("[^/]")
            index += 1
        else:
            found.append(re.escape(text[index]))
            index += 1
    return re.compile("".join(found) + "(?:/.*)?")


def matches(paths: Iterable[str], patterns: Iterable[str]) -> bool:
    """Whether a path matches one of the patterns (`_glob`)."""
    compiled = [_glob(pattern) for pattern in patterns]
    return any(found.fullmatch(path) for path in paths for found in compiled)


async def trusted_config(client: GitHubClient, repo: str, default_branch: str) -> dict[str, Any]:
    """The `.github/pr-guard.json` of the default branch's tip, `{}` when there is none; `Unread` for one that is no
    file of a JSON object."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{CONFIG_PATH}", params={"ref": default_branch})
    except GitHubError as error:
        if error.kind == "not_found":
            return {}
        raise
    content = answer.data.get("content") if isinstance(answer.data, dict) else None
    if not isinstance(content, str):
        raise Unread("no file")
    try:
        # the guard's own schema (`pr_guard_config.load_pr_guard_config`): a file the guard refuses is no facts
        return load_pr_guard_config(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):  # `PrGuardConfigError` is a `ValueError`
        raise Unread("out of form") from None


def _listed(section: object, key: str, absent: tuple[str, ...]) -> tuple[str, ...]:
    """A list of names of a section of the normalized trusted file (`load_pr_guard_config` checked its form), `absent`
    without it."""
    value = section.get(key) if isinstance(section, dict) else None
    return absent if value is None else tuple(value)


def release_rule_bases() -> frozenset[str] | None:
    """The bases of the release rule (spec 16 section 18.2) in the shipped approval policy: the bases that take only
    named heads; None when the policy does not load."""
    try:
        policy = approval_policy.load()
    except approval_policy.PolicyInvalid:
        return None
    return frozenset(name for name, base in policy.rule.bases.items() if base.heads is not None)


async def guard_state(client: GitHubClient, repo: str, head: str, base_ref: str) -> str:
    """The guard's status on the head (module docstring)."""
    name = approval_policy.GUARD_CHECK.replace(approval_policy.BASE_TOKEN, base_ref)
    try:
        policy = approval_policy.load()
        found = await approval_gate.trusted_states(client, repo, head, (name,), policy.a38_accounts)
    except (GitHubError, approval_policy.PolicyInvalid):
        return "failure"
    state = found.get(name)
    if state is None:
        return "missing"
    return {"success": "success", "pending": "pending"}.get(state, "failure")


Lists = tuple[list[dict[str, Any]], list[dict[str, Any]]]


async def _lists(client: GitHubClient, repo: str, sha: str) -> Lists | None:
    """The check runs and statuses of a commit (`merge.checks_of`), None when they were read only in part or not at
    all."""
    try:
        found = await merge.checks_of(client, repo, sha)
    except GitHubError:
        return None
    if found["truncated"] is True:
        return None
    return list(found["check_runs"]), list(found["statuses"])


def named_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The state of the named checks over the runs and statuses (module docstring)."""
    if not names:
        return "none"
    states = []
    for name in names:
        own_runs = [run for run in runs if run["name"] == name]
        own_statuses = [status for status in statuses if status["context"] == name]
        states.append("missing" if not own_runs and not own_statuses else merge.checks_state(own_runs, own_statuses))
    for word in ("failure", "missing", "pending"):
        if word in states:
            return word
    return "success"


def required_lifecycle(
    config: Mapping[str, Any], base_ref: str, labels: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The workflows and the checks the trusted file's `lifecycle` requires of the pull request (module docstring,
    `checks`), as `agent_cli.pr_lifecycle` selects them: `required_workflows`, each of `conditional_workflows` whose
    `base_branches` name the base or whose `labels_any` name a label of the pull request, and the `required_checks` of
    those workflows; nothing without a `lifecycle`. Whether it is `enabled` does not matter: what the repository
    requires holds for an automatic merge (`load_pr_guard_config` checked the form)."""
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, Mapping):
        return (), ()
    paths = set(lifecycle["required_workflows"])
    for condition in lifecycle.get("conditional_workflows", []):
        if base_ref in condition["base_branches"] or labels & set(condition["labels_any"]):
            paths.add(condition["workflow"])
    checks = lifecycle.get("required_checks", {})
    ordered = tuple(sorted(paths))
    return ordered, tuple(name for path in ordered for name in checks.get(path, []))


def check_matches(name: object, required: str) -> bool:
    """`agent_cli.pr_lifecycle.required_check_matches` (that module is not the runner's to import): the exact name, or
    the job of a reusable workflow, `<required> / <called>`; another prefix (`Testing` for `Test`) does not match."""
    return isinstance(name, str) and (name == required or name.startswith(required + " / "))


def _worst(states: Iterable[str]) -> str:
    """`failure` when a state is neither `success` nor `pending`, else `pending` when one is, else `success`."""
    found = set(states)
    if found - {"success", "pending"}:
        return "failure"
    return "pending" if "pending" in found else "success"


def required_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The required checks over the runs and statuses of the head and the merge commit: each needs one, and every one
    of them `success` - a run that ended otherwise (skipped, neutral and cancelled too) or a status that is not
    `success` or `pending` is `failure`; a name without any, or one still running, `pending`. A skipped or neutral
    placeholder of a matrix job that never expanded (`${{` in its name) is no result (as Ready reads it)."""
    states: list[str] = []
    for required in names:
        found = [
            str(run["conclusion"]) if run["status"] == "completed" else "pending"
            for run in runs
            if check_matches(run["name"], required)
            and not (run["conclusion"] in {"skipped", "neutral"} and "${{" in run["name"])
        ]
        found += [str(status["state"]) for status in statuses if check_matches(status["context"], required)]
        states += found or ["pending"]
    return _worst(states)


def workflows_state(paths: tuple[str, ...], runs: list[dict[str, Any]]) -> str:
    """The required workflows over the workflow runs of the head and the merge commit (`_workflow_runs`): the newest run
    of each (`created_at`, then ID) decides, except a skipped one while an older run of it did work; only `success`
    passes, another conclusion is `failure`, a workflow without a run or whose run still goes `pending`."""
    states: list[str] = []
    for path in paths:
        own = sorted((run for run in runs if run["path"] == path), key=lambda run: run["order"], reverse=True)
        deciding = next(
            (
                run
                for index, run in enumerate(own)
                if not (_skipped(run) and any(not _skipped(older) for older in own[index + 1 :]))
            ),
            None,
        )
        if deciding is None or deciding["status"] != "completed":
            states.append("pending")
        else:
            states.append(str(deciding["conclusion"]))
    return _worst(states)


def _skipped(run: Mapping[str, Any]) -> bool:
    """A completed run GitHub concluded `skipped`: no job of it ran."""
    return bool(run["status"] == "completed" and run["conclusion"] == "skipped")


async def _workflow_runs(client: GitHubClient, repo: str, sha: str, number: int) -> list[dict[str, Any]]:
    """The workflow runs of a commit (`GET /actions/runs?head_sha=`); a run linked only to other pull requests is left
    out (no evidence for this one). `GitHubError` when the list does not read in its form or is longer than
    `WORKFLOW_PAGES` pages."""
    found = await client.items(
        f"/repos/{repo}/actions/runs", key="workflow_runs", max_pages=WORKFLOW_PAGES, query={"head_sha": sha}
    )
    runs: list[dict[str, Any]] = []
    for raw in found:
        item = ops.obj(raw)
        links = item.get("pull_requests")
        if isinstance(links, list) and links and not any(ops.obj(link).get("number") == number for link in links):
            continue
        ident = item.get("id")
        runs.append(
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "order": (str(item.get("created_at") or ""), ident if type(ident) is int else 0),
            }
        )
    return runs


async def migrations_state(client: GitHubClient, repo: str, base_ref: str, statuses: list[dict[str, Any]]) -> str:
    """`undeclared`, or the head's status `agent/migrations` (module docstring)."""
    try:
        declared = bool(await migration_numbers.read_series(client, repo, base_ref))
    except migration_numbers.SeriesError:
        declared = True  # a declaration that does not fit is a declaration: its status decides
    if not declared:
        return "undeclared"
    found = [status["state"] for status in statuses if status["context"] == MIGRATIONS]
    if not found:
        return "missing"
    return {"success": "success", "pending": "pending"}.get(found[0], "failure")


def changes_requested(reviews: Iterable[tuple[str | None, str, str | None]]) -> bool:
    """A `CHANGES_REQUESTED` that is still its author's newest decisive review (oldest first); an author GitHub does not
    name counts on its own."""
    newest: dict[str, str] = {}
    for author, state, _commit in reviews:
        if state in DECISIVE:
            newest[author or ""] = state
    return "CHANGES_REQUESTED" in newest.values()


def duties_apart(merger: int, commits: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the merge account's GitHub user is neither the author nor the committer of any commit of the pull
    request (GitHub's `author` and `committer` users; a commit whose e-mail GitHub maps to no user names none)."""
    for commit in commits:
        for role in ("author", "committer"):
            user = commit.get(role)
            if isinstance(user, dict) and user.get("id") == merger:
                return False
    return True


async def criteria_hold(
    client: GitHubClient,
    pool: Any,
    settings: WorkgroupSettings,
    *,
    wg_id: str,
    repo: str,
    number: int,
    head: str,
    checks_state: str,
    approvals: frozenset[str],
    merger: int | None,
    people: frozenset[int] | None,
) -> bool:
    """Decision D4 for the merge account, always (`duties_apart`), then ADR-094 sections 5-6 for it
    (`criteria.refusal`; the merger is no session, so no verdict is its own and it made no commit of a session)."""
    if merger is None or people is None or merger in people:
        return False
    listed = [ops.obj(item) for item in await client.items(f"/repos/{repo}/pulls/{number}/commits")]
    if len(listed) >= MAX_COMMITS or not duties_apart(merger, listed):
        return False
    wanted, separate = settings.merge_criteria, settings.separate_duties
    committers: frozenset[str] = frozenset()
    verdicts: tuple[store.Verdict, ...] = ()
    if separate or wanted.passed_verdicts > 0:
        shas = {str(item.get("sha")).lower() for item in listed}
        async with store_session(pool) as conn:
            committers = frozenset(await store.committers(conn, wg_id, shas))
            verdicts = tuple(await store.verdicts(conn, wg_id, repo, number, kept=True))
    facts = criteria.Facts(
        head_sha=head,
        session_id="",
        verdicts=verdicts,
        committers=committers,
        checks_state=checks_state,
        approvals=approvals,
    )
    return criteria.refusal(wanted, separate, facts) is None


async def changed_paths(client: GitHubClient, repo: str, number: int, changed: object) -> list[str] | None:
    """Every path the pull request changes (and the old path of a rename); None when GitHub's list may be cut."""
    files = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    if len(files) >= MAX_FILES or not isinstance(changed, int) or len(files) < changed:
        return None
    found: list[str] = []
    for raw in files:
        item = ops.obj(raw)
        found += [name for name in (item.get("filename"), item.get("previous_filename")) if isinstance(name, str)]
    return found


def _ms(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _time(value: object) -> datetime | None:
    """A time of GitHub's answer with its zone, else None."""
    try:
        found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


async def push_time(client: GitHubClient, repo: str, branch: object, head: str) -> datetime | None:
    """The newest time GitHub's repository activity of `branch` (newest first, one page) names for a change that set
    the branch to `head` - GitHub's own clock, unlike a commit's dates; None when there is none or it does not read."""
    if not branch_valid(branch):
        return None
    params: dict[str, str | int] = {"ref": f"refs/heads/{branch}", "per_page": 100}
    try:
        found = (await client.request("GET", f"/repos/{repo}/activity", params=params)).data
    except GitHubError:
        return None
    times = [
        _time(item.get("timestamp"))
        for item in (found if isinstance(found, list) else [])
        if isinstance(item, dict) and item.get("after") == head
    ]
    known = [stamp for stamp in times if stamp is not None]
    return max(known) if known else None


async def head_time(client: GitHubClient, repo: str, head: str, branch: object) -> str:
    """`head_at` (module docstring): the newest of the head commit's committer time and its push time; the time of the
    read without a push time."""
    pushed = await push_time(client, repo, branch, head)
    if pushed is None:
        return _ms(datetime.now(UTC))
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}/commits/{head}")).data)
        committed = _time(ops.obj(ops.obj(data.get("commit")).get("committer")).get("date"))
    except GitHubError:
        committed = None
    return _ms(pushed if committed is None else max(pushed, committed))


class FactsApi(approval_gate.GateApi):
    """The guard's synchronous interface on the merge account's client (`approval_gate.GateApi`): its own user is the
    App's bot for a company App, else the account `GET /user` names."""

    def resolve_own_user(self) -> tuple[int, str]:
        if self.client.company_app:
            return super().resolve_own_user()
        status, data, _headers = self.request("GET", "/user")
        found = data if isinstance(data, dict) else {}
        user, login = found.get("id"), found.get("login")
        if status != 200 or type(user) is not int or not isinstance(login, str):
            raise GuardError("guard identity unavailable")
        return user, login


def hold_state(status: str, hold: Any, *, head: str, first_head: str, first_created_at: str) -> str:
    """The draft hold as `agent_cli.pr_lifecycle._draft_hold_state` classifies it (that module is not the runner's to
    import): a hold is released by a first-run review comment that names the current head and is newer than it."""
    from agent_cli.a38_review import _utc  # noqa: PLC0415 - the guard's own time reader

    if status != "ok":
        return "unavailable" if status != "pending" else "pending"
    if hold is None:
        return "none"
    named, held = _utc(first_created_at) if first_created_at else None, _utc(hold.created_at)
    released = bool(first_head) and first_head == head and named is not None and held is not None and named > held
    return "none" if released else "held"


def review2_of(status: str, comment: Mapping[str, Any] | None, one_review: bool) -> str:
    """`review2` of the guard's selection of the newest second run (module docstring)."""
    from agent_cli.a38_review import ReviewError, is_stale_review_reason, parse_review_block  # noqa: PLC0415

    if status == "blocking":
        return "defects"
    if status == "clear" and comment is not None:
        try:
            defects = parse_review_block(str(comment.get("body") or "")).get("defects")
        except ReviewError:
            return "missing"
        return "clean" if defects == 0 else "defects"
    if status == "absent" or is_stale_review_reason(status):
        return "waived" if one_review else "missing"
    return "missing"


@dataclass(frozen=True)
class Guarded:
    """What the guard's readers give (`guard_sync`): `draft_hold` and `review2`, the merge account's own GitHub user
    (`merger`, None when it cannot be resolved) and the people of the head it must not be (`people`: the pull request's
    author and the posters of the Review 1 and Review 2 comments the guard counts; None when they cannot be read)."""

    draft_hold: str
    review2: str
    merger: int | None = None
    people: frozenset[int] | None = None


def poster(comment: Mapping[str, Any]) -> int | None:
    """The GitHub user ID of a comment's poster; None when it names none in its form."""
    user = comment.get("user")
    ident = user.get("id") if isinstance(user, dict) else None
    return ident if type(ident) is int else None


def people_of(author_id: object, comments: Iterable[Mapping[str, Any] | None]) -> frozenset[int] | None:
    """The author and the posters of the counted review comments (`comments`, None for a run without one); None when one
    of them names no user."""
    if type(author_id) is not int:
        return None
    found = {author_id}
    for comment in comments:
        if comment is None:
            continue
        ident = poster(comment)
        if ident is None:
            return None
        found.add(ident)
    return frozenset(found)


def guard_sync(api: FactsApi, repo: str, number: int, head: str, config: Mapping[str, Any]) -> Guarded:
    """The guard's facts as it reads them (`Guarded`; synchronous: in a worker thread); any failure of the guard's code
    is the failing value, only a transient GitHub failure is raised."""
    from agent_cli import a38_guard, a38_review, pr_guard_config, readme_only  # noqa: PLC0415

    guard: Any = api
    try:
        snap = a38_guard.fetch_pull(guard, repo, number)
        guard_id, _login = api.resolve_own_user()
    except Transient:
        raise
    except Exception:  # fail closed: the guard's code may raise anything on an answer it does not expect
        return Guarded("unavailable", "missing")
    review2, first_head, first_created_at = "missing", "", ""
    people: frozenset[int] | None = None
    try:
        comments = a38_guard.collect_comments(guard, repo, number)
        markdown_only = readme_only.pull_markdown_and_guard_docs(api, repo, number)[0]
        rules_bound = a38_review.review_rules_bound(api, repo, snap.base_sha)
        committed_at = a38_review._head_committed_at(api, repo, head)
        if rules_bound is not None and committed_at is not None and snap.head_sha == head:
            covered, unread, stale = a38_review._covering_review_heads(
                api, repo, head, comments, base_sha=snap.base_sha, author_id=snap.author_id, guard_user_id=guard_id
            )
            covered[head] = committed_at
            args: dict[str, Any] = {
                "author_id": snap.author_id,
                "guard_user_id": guard_id,
                "committed_at": committed_at,
                "head": head,
                "markdown_only": markdown_only,
                "rules_bound": rules_bound,
                "covered_at": covered,
                "ancestry_unavailable": unread,
                "stale_heads": stale,
            }
            first, _reasons = a38_review.select_review_comment(comments, **args)
            status, second = a38_review._second_run_selection(comments, **args)
            review2 = review2_of(status, second, pr_guard_config.one_review_for(config, snap.author_login))
            people = people_of(snap.author_id, (first, second))
            if first is not None:
                record: dict[str, Any] = {}
                a38_review._record_review_comment(record, "first", first)
                first_head, first_created_at = record.get("first_head", ""), record.get("first_created_at", "")
    except Transient:
        raise
    except Exception:  # the review's facts fail closed; the hold is still read
        review2, people = "missing", None
    try:
        status, hold = a38_guard.load_draft_hold(guard, repo, number, guard_user_id=guard_id)
    except Transient:
        raise
    except Exception:
        return Guarded("unavailable", review2, guard_id, people)
    found = hold_state(status, hold, head=head, first_head=first_head, first_created_at=first_created_at)
    return Guarded(found, review2, guard_id, people)


async def _branches(client: GitHubClient, repo: str, pull: Mapping[str, Any]) -> tuple[str, str]:
    """The base branch and the repository's default branch (the pull request names it, else `GET /repos/{r}`)."""
    base = ops.obj(pull.get("base"))
    base_ref, default = base.get("ref"), ops.obj(base.get("repo")).get("default_branch")
    if not branch_valid(default):
        default = ops.obj((await client.request("GET", f"/repos/{repo}")).data).get("default_branch")
    if not branch_valid(base_ref) or not branch_valid(default):
        raise ops.invalid()
    return str(base_ref), str(default)


def _fork(pull: Mapping[str, Any], repo: str) -> bool:
    """The head's repository is not the base's (a deleted fork names none)."""
    head_repo = ops.obj(pull.get("head")).get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    return not isinstance(name, str) or name.lower() != repo.lower()


def _labels(pull: Mapping[str, Any]) -> frozenset[str]:
    """The names of the pull request's labels (none when GitHub lists none in its form)."""
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (ops.obj(label).get("name") for label in found) if isinstance(name, str))


async def lifecycle_state(
    client: GitHubClient,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    shas: tuple[str, ...],
    base_ref: str,
    lists: Lists,
) -> str:
    """What the trusted `lifecycle` requires (`required_lifecycle`) over the head and the merge commit: `success` also
    when it requires nothing; the workflow runs are read only when it names a workflow (`failure` when they or the
    labels do not read)."""
    try:
        paths, names = required_lifecycle(config, base_ref, _labels(pull))
        if not paths:
            return "success"
        runs = [run for sha in shas for run in await _workflow_runs(client, repo, sha, number)]
    except GitHubError:
        return "failure"
    return _worst((workflows_state(paths, runs), required_state(names, *lists)))


def checks_with(state: str, required: str) -> str:
    """The `checks` fact of Ready's state of every check and the state of what the lifecycle requires."""
    if state == "none" and required == "success":
        return "none"
    return _worst(("success" if state == "none" else state, required))


async def _check_facts(
    client: GitHubClient,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    head: str,
    base_ref: str,
    order: Order,
) -> dict[str, Any]:
    """`checks`, `migrations` and `named_checks` (module docstring)."""
    merge_sha = pull.get("merge_commit_sha")
    other = merge_sha if isinstance(merge_sha, str) and ops.SHA_RE.fullmatch(merge_sha) else head
    head_lists = await _lists(client, repo, head)
    merge_lists: Lists | None = ([], []) if other == head else await _lists(client, repo, other)
    both = None
    if head_lists is not None and merge_lists is not None:
        both = (head_lists[0] + merge_lists[0], head_lists[1] + merge_lists[1])
    try:
        migrations = "failure" if head_lists is None else await migrations_state(client, repo, base_ref, head_lists[1])
    except GitHubError:
        migrations = "failure"
    checks = "failure"
    if both is not None:
        shas = (head,) if other == head else (head, other)
        required = await lifecycle_state(client, repo, number, pull, config, shas=shas, base_ref=base_ref, lists=both)
        checks = checks_with(merge.checks_state(*both), required)
    return {
        "checks": checks,
        "migrations": migrations,
        "named_checks": "none"
        if not order.checks
        else ("failure" if both is None else named_state(order.checks, *both)),
    }


async def _review_facts(
    client: GitHubClient,
    pool: Any,
    settings: WorkgroupSettings,
    *,
    target: Target,
    head: str,
    checks: str,
    guarded: Guarded,
) -> dict[str, Any]:
    """`changes_requested`, `approvals` and `criteria` (module docstring)."""
    try:
        reviews = [key for _entry, key in await merge._reviews(client, target.repo, target.number)]
        requested, approvers = changes_requested(reviews), criteria.approvals_of(reviews, head)
    except GitHubError:
        requested, approvers = True, frozenset()
    try:
        holds = await criteria_hold(
            client,
            pool,
            settings,
            wg_id=target.wg_id,
            repo=target.repo,
            number=target.number,
            head=head,
            checks_state=checks,
            approvals=approvers,
            merger=guarded.merger,
            people=guarded.people,
        )
    except GitHubError:
        holds = False
    count = len(approvers)
    return {
        "changes_requested": requested,
        "approvals": count if count < MAX_APPROVALS else MAX_APPROVALS,
        "criteria": holds,
    }


async def read_facts(
    client: GitHubClient,
    *,
    pool: Any,
    settings: WorkgroupSettings,
    target: Target,
    order: Order,
) -> Read:
    """The facts of the pull request's current head (module docstring); `GitHubError`, `Unread` or `Moved` when there
    are none."""
    repo, number = target.repo, target.number
    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
    base_ref, default = await _branches(client, repo, pull)
    config = await trusted_config(client, repo, default)
    section = config.get("auto_merge")
    bases = _listed(section, "bases", DEFAULT_BASES)
    own_protected = _listed(section, "protected_paths", ())
    excluded = _listed(config.get("a38"), "exclude", ())
    rule_bases = release_rule_bases()
    facts: dict[str, Any] = {
        "open": pull.get("state") == "open" and pull.get("merged") is not True,
        "draft": pull.get("draft") is True,
        "fork": _fork(pull, repo),
        "base_listed": base_ref in bases,
        "base_release": base_ref in order.release_bases,
        "base_default": base_ref == default,
        "base_excluded": base_ref in excluded,
        "base_release_rule": rule_bases is None or base_ref in rule_bases,
        "guard": await guard_state(client, repo, head, base_ref),
        "mergeable": pull.get("mergeable") is True and pull.get("mergeable_state") == "clean",
    }
    facts.update(await _check_facts(client, repo, number, pull, config, head=head, base_ref=base_ref, order=order))
    api = FactsApi(client, asyncio.get_running_loop())
    try:
        guarded = await asyncio.to_thread(guard_sync, api, repo, number, head, config)
    except Transient as transient:
        raise transient.error from None
    facts["draft_hold"], facts["review2"] = guarded.draft_hold, guarded.review2
    facts.update(
        await _review_facts(client, pool, settings, target=target, head=head, checks=facts["checks"], guarded=guarded)
    )
    try:
        paths = await changed_paths(client, repo, number, pull.get("changed_files"))
    except GitHubError:
        paths = None
    facts["protected"] = paths is None or matches(paths, (*order.protected_paths, *own_protected))
    facts["head_at"] = await head_time(client, repo, head, ops.obj(pull.get("head")).get("ref"))
    again = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    if ops.obj(again.get("head")).get("sha") != head:
        raise Moved
    keys = {
        "head_key": prnotice.head_key(target.keys.head, head_sha=head, tag=target.tag),
        "facts_key": prnotice.facts_key(target.keys.facts, facts=facts, head_sha=head, tag=target.tag),
    }
    return Read({**keys, **facts}, head)


# -- the device's records ----------------------------------------------------------------------------------------------

BEGIN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag) VALUES (%s, %s, %s, %s, %s)"
    " ON CONFLICT (id) DO NOTHING RETURNING id"
)
FINISH = "UPDATE runner.auto_merge_attempt SET outcome = %s, code = %s, done_at = now() WHERE id = %s"
UNREPORTED = (
    "SELECT id::text, outcome, code FROM runner.auto_merge_attempt WHERE wg_id = %s AND epoch = %s AND tag = %s"
    " AND reported_at IS NULL ORDER BY created_at, id LIMIT 1"
)
ACKNOWLEDGE = (
    "UPDATE runner.auto_merge_attempt SET reported_at = now() WHERE id = ANY(%s::uuid[]) AND outcome IS NOT NULL"
    " AND reported_at IS NULL"
)


async def begin(env: SessionEnv, target: Target, attempt: Attempt) -> bool:
    """Write the attempt's row; False when it has one already (carried out before: never again)."""
    async with env.transaction() as conn:
        cur = await conn.execute(BEGIN, (attempt.id, target.task_id, target.wg_id, target.epoch, target.tag))
        return await cur.fetchone() is not None


async def finish(env: SessionEnv, attempt_id: str, outcome: str, code: str | None) -> None:
    async with env.transaction() as conn:
        await conn.execute(FINISH, (outcome, code, attempt_id))


async def acknowledge(env: SessionEnv, ids: list[str]) -> None:
    """The hub took the reports that carried these outcomes: they are reported no more (the rows stay, so an ID is
    never carried out twice)."""
    if ids:
        async with env.transaction() as conn:
            await conn.execute(ACKNOWLEDGE, (ids,))


# -- the merge account -------------------------------------------------------------------------------------------------


async def identity_data(context: Any, identity_id: str) -> dict[str, Any] | None:
    """The data of the merge account's record for `ops.identity_client`; None when it is no company record of an
    organization this device can fetch."""
    found = await identities.meta(context, identity_id)
    if found is None or found.owner_kind != identities.ORG:
        return None
    return {"github_identity": found.id, "identity_owner": found.owner, "identity_kind": identities.ORG}


async def scope_of(env: SessionEnv, target: Target) -> tuple[Any, WorkgroupSettings] | None:
    """The stand-in operation of the link's task (acting for the task owner while the owner writes in the workgroup,
    ADR-636, as the watch reads) and the workgroup's settings; None for a session this device does not hold, an owner
    who left and a repository outside the workgroup's list."""
    async with env.transaction() as conn:
        session = await records.get(conn, target.session_id)
        owner = None if session is None else await acting.writing_owner(env.context, conn, session)
        settings = None if session is None else await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    if session is None or owner is None or settings is None or not settings.allows(target.repo):
        return None
    return keeper.Stand(owner, session.wg_id, task_id=session.task_id, session_id=session.id), settings


@contextlib.asynccontextmanager
async def merger_client(
    env: SessionEnv, target: Target, order: Order, op_type: str, reads: tuple[str, ...] = ()
) -> AsyncIterator[tuple[GitHubClient, WorkgroupSettings]]:
    """A client of the merge account scoped to the link's repository (`op_type`, with `reads` to read), and the
    workgroup's settings; `ops.NotConnected` when there is none."""
    scope = await scope_of(env, target)
    data = None if scope is None else await identity_data(env.context, order.identity_id)
    if scope is None or data is None:
        raise ops.NotConnected
    operation, settings = scope
    with app.reading(*reads):
        async with ops.identity_client(env.context, ops.on_repo(operation, target.repo, op_type), data) as client:
            yield client, settings


async def facts_of(env: SessionEnv, target: Target, order: Order) -> Read | None:
    """The facts of the link's head (`read_facts`) with the merge account, None when there are none (any failure: fail
    closed)."""
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, settings):
            return await read_facts(client, pool=env.context.pool, settings=settings, target=target, order=order)
    except Exception as exc:  # no facts: the hub's reason is `unread`, nothing merges
        env.log(f"runner.github auto_merge unread session_id={target.session_id} error={type(exc).__name__}")
        return None


async def merge_call(env: SessionEnv, target: Target, order: Order, head: str) -> tuple[str, str | None]:
    """`PUT …/pulls/{n}/merge` at exactly `head` with method `merge`, with the merge account (module docstring)."""
    path = f"/repos/{target.repo}/pulls/{target.number}/merge"
    try:
        async with merger_client(env, target, order, MERGE_TYPE) as (client, _settings):
            answer = await client.request("PUT", path, body={"sha": head, "merge_method": "merge"})
    except ops.NotConnected:
        return REFUSED, "github_not_connected"
    except GitHubError as error:
        return REFUSED, REFUSALS.get(error.status, "upstream_error")
    except Exception:  # any other failure of the call: refused, the hub counts it against the head
        return REFUSED, "upstream_error"
    data = answer.data if isinstance(answer.data, dict) else {}
    return (MERGED, None) if data.get("merged") is True else (REFUSED, "upstream_error")


async def carry_out(
    env: SessionEnv,
    target: Target,
    order: Order,
    attempt: Attempt,
    *,
    read: Callable[[], Awaitable[Read | None]] | None = None,
) -> str | None:
    """Carry out the attempt the hub ordered (module docstring, "Attempt"); its outcome, None when this device carried
    it out before. `read`: the facts' reader (`facts_of`)."""
    if not await begin(env, target, attempt):
        return None
    found = await (read or (lambda: facts_of(env, target, order)))()
    outcome: str = OUTDATED
    code: str | None = None
    if found is not None and (found.facts["head_key"], found.facts["facts_key"]) == (
        attempt.head_key,
        attempt.facts_key,
    ):
        outcome, code = await merge_call(env, target, order, found.head_sha)
    await finish(env, attempt.id, outcome, code)
    env.log(f"runner.github auto_merge session_id={target.session_id} outcome={outcome} code={code or '-'}")
    return outcome


async def merged_now(env: SessionEnv, target: Target, order: Order) -> bool | None:
    """Whether GitHub reports the pull request merged; None when it cannot be read."""
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
    except Exception:
        return None
    return pull.get("merged") is True


async def outcome_of(env: SessionEnv, target: Target, order: Order | None) -> dict[str, Any] | None:
    """The oldest outcome of the link the hub has not taken yet, as the report carries it; a row without an outcome (the
    daemon stopped during its merge call) is settled first by the pull request (`merged_now`) - None while that cannot
    be read."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNREPORTED, target.key)
        row = await cur.fetchone()
    if row is None:
        return None
    ident, outcome, code = str(row[0]), row[1], row[2]
    if outcome is None:
        merged = None if order is None else await merged_now(env, target, order)
        if merged is None:
            return None
        outcome, code = (MERGED, None) if merged else (OUTDATED, None)
        await finish(env, ident, outcome, code)
    return {"id": ident, "outcome": str(outcome), "code": code}


async def item(env: SessionEnv, target: Target, raw: object) -> dict[str, Any]:
    """The `auto_merge` of the link's report item: an ordered attempt carried out first, then the facts of the head as
    it is now, and the outcome the hub has not taken yet (module docstring)."""
    order = order_of(raw)
    found = None
    if order is not None:
        if order.attempt is not None:
            await carry_out(env, target, order, order.attempt)
        found = await facts_of(env, target, order)
    return {"facts": None if found is None else found.facts, "attempt": await outcome_of(env, target, order)}
