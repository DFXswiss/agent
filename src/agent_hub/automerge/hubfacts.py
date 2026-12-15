"""The facts of auto-merge, built by the hub from its own reader (ADR-1316 P5, decision A; ADR-695 section 10).

Before, the watching device read the facts of every candidate's head with the shared company installation on every
tick of its keeper (`agent_runner.github.automerge.read_facts`), which spent the budget every session operation needs
(incident of 2026-12-15). Now the hub reads them itself, with its own read-only App (ADR-1137) and the hub's copies of
the device's rules (`agent_hub.automerge.rules`, each with a parity test against its original):

- **Read** (`AppRead`, `rules.read.GitHubRead`): REST `GET`s of the reader's App client (`GitHubApp.rest`), each a
  conditional request with the ETag of its last answer - a `304` costs no budget -, a paged list read page by page
  (`per_page` 100), a file of a branch decoded from base64.
- **Build** (`build`): the facts of the pull request's current head in the words of the facts contract, step by step
  as `read_facts` read them, with the same failing value of each fact that does not read; a failure of the codes of
  `rules.read.HOLDING` is raised, never a failing value. Not built: `criteria`, which the device's attempt checks under
  the merge lock right before the merge call (`merge_checks`: the workgroup's protected branches, merge criteria and
  separate duties are sealed for the hub; ADR-1316 decision A), and the facts of a link (`named_checks`, the head and
  facts keys), which the decision takes from the kept lists (`facts_of`).
- **Kept** (`hub.core_pull_facts`, one row per pull request, `keep`): the head, the base, the facts, the lists of
  check runs and statuses of the head and the merge commit (for a link's named checks), the time of the build and
  the reader's read of the pull request it was built after (`pull_read_at`), or the failure that left no facts.
- **Due** (`due`): an open pull request of a listed core repository that a link of an open task names (an involvement
  row with a task link of `hub.core_pull_task`, ADR-1137 section 6) and that is not set `off`, when it has no row yet,
  its head moved, the reader wrote it again since the build (a webhook delivery or the reconciliation changed it:
  `core_pull.read_at` after `pull_read_at`), or the build is older than `MAX_AGE_S` (GitHub's merge commit and the
  workflow runs, which the reader does not follow; mostly `304`s) - never on every pass. The reader builds at most
  `PER_PASS` of them in each pass, after its own reads (`agent_hub.pulls.reader`), on its loop and budget.
- **Decided on** (`facts_of`): the `conditions.Facts` of a link of a core repository for the decision, from the row of
  its pull request's current head (`hub.core_pull.head_sha`); None without one - the decision then names why
  (`agent_hub.automerge.reads`). The head key is the hub's own (`head_key`: the repository, the number and the head
  SHA hashed), the facts key the hash of the facts it decided on (`facts_key`); orders carry the head SHA in the clear
  as well (ADR-1137 section 8: the hub sees the core repositories' pull requests in the clear).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import importlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge.conditions import Conditions, Facts
from agent_hub.automerge.rules import checks, methods, paths, pull_text, reviews
from agent_hub.automerge.rules.read import Params, is_holding
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.operations.releases import RELEASE_BASES, RELEASE_HEADS
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError

Connection = psycopg.Connection[Any]
PAGE = 100
MAX_AGE_S = 600
"""A kept build older than this is read again (module docstring, "Due"); mostly answered `304`."""
PER_PASS = 5
"""The pull requests the reader builds facts of in one pass at most."""
FILE_PAGES = 30
MAX_FILES = 3000
"""GitHub lists at most this many files of a pull request: a list that long may be cut (`protected`)."""
CHECK_PAGES = 10
"""At most this many pages of a commit's check runs (`merge.CHECKS_SHOWN` 1,000); more is a cut list."""
NAME_LENGTH = 1024
WORKFLOW_PAGES = 10
MAX_APPROVALS = 100
DEFAULT_BASES = ("develop",)
MIGRATIONS = "agent/migrations"
CLASSES_PATH = ".github/auto-merge.json"
PROTECTED_KEY = "protected_paths"
RULE_MODULES = ("gate", "guard", "guard_config", "migrations", "policy")
"""The rule modules that read through the backbone (`agent_hub.automerge.rules.__init__`, the interface)."""
SHA_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


class Moved(Exception):
    """The head moved while the facts were read: no facts (the next pass reads the new head)."""


class Unbuilt(Exception):
    """The facts cannot be built at all: `code` names why (`config_invalid`, `pull_invalid`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------------------------- the read


class AppRead:
    """`rules.read.GitHubRead` over the reader's App client (module docstring, "Read")."""

    def __init__(self, app: GitHubApp) -> None:
        self.app = app

    async def get(self, path: str, params: Params | None = None) -> Any:
        return (await self.app.rest(path, params)).data

    async def items(
        self, path: str, *, key: str | None = None, params: Params | None = None, max_pages: int = 10
    ) -> list[Any]:
        found: list[Any] = []
        for number in range(1, max_pages + 1):
            answer = await self.app.rest(path, {**(params or {}), "per_page": PAGE, "page": number})
            page = answer.data.get(key) if key is not None and isinstance(answer.data, dict) else answer.data
            if not isinstance(page, list):
                raise GitHubAppError("invalid_answer")
            found.extend(page)
            if not answer.has_next:
                return found
        raise GitHubAppError("invalid_answer")

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        try:
            data = await self.get(f"/repos/{repo}/contents/{path}", {"ref": ref})
        except GitHubAppError as error:
            if error.code == "not_found":
                return None
            raise
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, str):
            raise GitHubAppError("invalid_answer")
        try:
            return base64.b64decode(content).decode("utf-8")
        except (binascii.Error, ValueError):
            raise GitHubAppError("invalid_answer") from None


# ---------------------------------------------------------------------------------------------- the build


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _swallow(error: GitHubAppError) -> None:
    """A failure that becomes a failing value; one of `rules.read.HOLDING` is raised instead (module docstring)."""
    if is_holding(error):
        raise error


@dataclass(frozen=True)
class Built:
    """The facts of one head (module docstring, "Build")."""

    head_sha: str
    base_ref: str
    facts: dict[str, Any]
    lists: dict[str, Any]


def _rules() -> Any:
    """The rule modules other pieces of ADR-1316 P5 build (`agent_hub.automerge.rules.__init__`), imported when a build
    runs."""
    return {name: importlib.import_module(f"agent_hub.automerge.rules.{name}") for name in RULE_MODULES}


async def changed_paths(read: Any, repo: str, number: int, changed: object) -> list[str] | None:
    """Every path the pull request changes and the old path of a rename; None when GitHub's list may be cut or does
    not read (`automerge.changed_paths`, `_paths`)."""
    try:
        files = await read.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    except GitHubAppError as error:
        _swallow(error)
        return None
    if len(files) >= MAX_FILES or not isinstance(changed, int) or len(files) < changed:
        return None
    found: list[str] = []
    for raw in files:
        item = _obj(raw)
        found += [name for name in (item.get("filename"), item.get("previous_filename")) if isinstance(name, str)]
    return found


def _word(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 32 or not all(c.islower() or c == "_" for c in value):
        raise GitHubAppError("invalid_answer")
    return value


async def check_lists(read: Any, repo: str, sha: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The check runs (with their check suite) and statuses of a commit as `merge.checks_of(suites=True)` reads them;
    None when they read only in part or not at all (`automerge._lists`)."""
    try:
        found_runs = await read.items(
            f"/repos/{repo}/commits/{sha}/check-runs", key="check_runs", max_pages=CHECK_PAGES
        )
        combined = _obj(await read.get(f"/repos/{repo}/commits/{sha}/status", {"per_page": PAGE}))
        found_statuses = combined.get("statuses")
        if not isinstance(found_statuses, list):
            raise GitHubAppError("invalid_answer")
        runs: list[dict[str, Any]] = []
        for raw in found_runs:
            run = _obj(raw) if isinstance(raw, dict) else None
            if run is None:
                raise GitHubAppError("invalid_answer")
            suite = _obj(run.get("check_suite")).get("id") if isinstance(run.get("check_suite"), dict) else None
            runs.append(
                {
                    "name": str(run.get("name"))[:NAME_LENGTH] or "check",
                    "status": _word(run.get("status")),
                    "conclusion": None if run.get("conclusion") is None else _word(run.get("conclusion")),
                    "suite": suite if type(suite) is int else None,
                }
            )
        statuses = []
        for raw in found_statuses:
            if not isinstance(raw, dict):
                raise GitHubAppError("invalid_answer")
            statuses.append(
                {"context": str(raw.get("context"))[:NAME_LENGTH] or "default", "state": _word(raw.get("state"))}
            )
    except GitHubAppError as error:
        _swallow(error)
        return None
    total = combined.get("total_count")
    unseen = isinstance(total, int) and not isinstance(total, bool) and total > len(statuses)
    if len(runs) > CHECK_PAGES * PAGE or len(statuses) > CHECK_PAGES * PAGE or unseen:
        return None
    return runs, statuses


async def workflow_runs(read: Any, repo: str, sha: str, number: int) -> list[dict[str, Any]]:
    """The workflow runs of a commit; a run linked only to other pull requests is left out (`automerge._workflow_runs`).
    `GitHubAppError` when the list does not read."""
    found = await read.items(
        f"/repos/{repo}/actions/runs", key="workflow_runs", params={"head_sha": sha}, max_pages=WORKFLOW_PAGES
    )
    runs: list[dict[str, Any]] = []
    for raw in found:
        item = _obj(raw)
        links = item.get("pull_requests")
        if isinstance(links, list) and links and not any(_obj(link).get("number") == number for link in links):
            continue
        ident, suite = item.get("id"), item.get("check_suite_id")
        runs.append(
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "order": (str(item.get("created_at") or ""), ident if type(ident) is int else 0),
                "suite": suite if type(suite) is int else None,
            }
        )
    return runs


def _labels(pull: Mapping[str, Any]) -> frozenset[str]:
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (_obj(label).get("name") for label in found) if isinstance(name, str))


async def _check_facts(
    read: Any, rules: Mapping[str, Any], repo: str, number: int, *, pull: Mapping[str, Any],
    config: Mapping[str, Any], head: str, base_ref: str, verdicts: frozenset[str],
) -> tuple[dict[str, Any], dict[str, Any]]:  # fmt: skip
    """`checks`, `light_missing`, `red_checks`, `migrations` and the lists of the link's named checks
    (`automerge._check_facts`, `lifecycle_of`, `ignored_suites`)."""
    merge_sha = pull.get("merge_commit_sha")
    other = merge_sha if isinstance(merge_sha, str) and SHA_RE.fullmatch(merge_sha) else head
    head_lists = await check_lists(read, repo, head)
    merge_lists = ([], []) if other == head else await check_lists(read, repo, other)
    both = None
    if head_lists is not None and merge_lists is not None:
        both = (head_lists[0] + merge_lists[0], head_lists[1] + merge_lists[1])
    try:
        migrations = (
            "failure" if head_lists is None else await rules["migrations"].state(read, repo, base_ref, head_lists[1])
        )
    except GitHubAppError as error:
        _swallow(error)
        migrations = "failure"
    checks_fact, light_missing = "failure", False
    if both is not None:
        shas = (head,) if other == head else (head, other)
        workflows, names = checks.required_lifecycle(config, base_ref, _labels(pull))
        lifecycle = _obj(config.get("lifecycle"))
        ignored_names = set(lifecycle.get("ignored_workflows", []))
        runs: list[dict[str, Any]] | None = None
        if workflows or ignored_names:
            try:
                runs = [run for sha in shas for run in await workflow_runs(read, repo, sha, number)]
            except GitHubAppError as error:
                _swallow(error)
        required = "success"
        if workflows:
            if runs is None:
                required = "failure"
            else:
                light_missing = any(all(run["path"] != path for run in runs) for path in workflows)
                required = checks.worst((checks.workflows_state(workflows, runs), checks.required_state(names, *both)))
        ignored: frozenset[int] | None = frozenset()
        if ignored_names:
            ignored = (
                None
                if runs is None
                else frozenset(
                    run["suite"] for run in runs if run["path"] in ignored_names and run["suite"] is not None
                )
            )
        if ignored is not None:
            checks_fact = checks.checks_with(checks.ran_state(*both, verdicts | {MIGRATIONS}, ignored), required)
    facts = {
        "checks": checks_fact,
        "light_missing": light_missing,
        "red_checks": True if both is None else checks.red_checks(*both, verdicts),
        "migrations": migrations,
    }
    lists = {
        "read": both is not None,
        "runs": [] if both is None else both[0],
        "statuses": [] if both is None else both[1],
    }
    return facts, lists


async def _approvals(read: Any, repo: str, number: int, head: str) -> tuple[bool, int]:
    """`changes_requested` and `approvals` (`automerge._review_facts` without `criteria`): the approvers who may write
    the repository, at most `MAX_APPROVALS`. The merge account's own login is sealed for the hub, so no GitHub App
    (`[bot]`) counts as an approver; unread: true and 0."""
    try:
        found = [reviews.review_of(raw) for raw in await read.items(f"/repos/{repo}/pulls/{number}/reviews")]
        kept = [review for review in found if review is not None]
        requested = reviews.changes_requested(kept)
        approvers = sorted(login for login in reviews.approvals_of(kept, head) if not login.endswith("[bot]"))
        counted = 0
        for login in approvers[:MAX_APPROVALS]:
            try:
                permission = await read.get(f"/repos/{repo}/collaborators/{login}/permission")
            except GitHubAppError as error:
                _swallow(error)
                continue
            counted += reviews.writes(permission)
    except GitHubAppError as error:
        _swallow(error)
        return True, 0
    return requested, min(counted, MAX_APPROVALS)


def _ms(value: datetime) -> str:
    return format_time(value.astimezone(UTC))


def _time(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


async def head_time(read: Any, repo: str, head: str, branch: object, now: datetime) -> str:
    """`head_at` (`automerge.head_time`): the newest of the head commit's committer time and the time GitHub's
    repository activity names for the push that set the branch to the head; the time of the read without one."""
    pushed: datetime | None = None
    if isinstance(branch, str) and branch:
        try:
            found = await read.get(f"/repos/{repo}/activity", {"ref": f"refs/heads/{branch}", "per_page": PAGE})
        except GitHubAppError as error:
            _swallow(error)
            found = []
        times = [
            _time(item.get("timestamp"))
            for item in (found if isinstance(found, list) else [])
            if isinstance(item, dict) and item.get("after") == head
        ]
        known = [stamp for stamp in times if stamp is not None]
        pushed = max(known) if known else None
    if pushed is None:
        return _ms(now)
    try:
        data = _obj(await read.get(f"/repos/{repo}/commits/{head}"))
        committed = _time(_obj(_obj(data.get("commit")).get("committer")).get("date"))
    except GitHubAppError as error:
        _swallow(error)
        committed = None
    return _ms(pushed if committed is None else max(pushed, committed))


async def merge_methods(read: Any, repo: str, base_ref: str) -> list[str]:
    """`merge_methods` (`automerge.merge_methods`): the repository and the rules of the base (`rules.methods`); none
    when an answer does not read."""
    try:
        repository = await read.get(f"/repos/{repo}")
        branch_rules = await read.get(f"/repos/{repo}/rules/branches/{base_ref}", {"per_page": PAGE})
        return methods.allowed(repository, branch_rules)
    except GitHubAppError as error:
        _swallow(error)
        return []
    except ValueError:
        return []


async def change_class(read: Any, repo: str, default: str, changed: list[str] | None) -> str:
    """The class of the head (`automerge.classes_of`, `change_class`): none for a missing file or one out of form."""
    try:
        text = await read.file(repo, CLASSES_PATH, default)
        found = {} if text is None else paths.parse_classes(text)
    except GitHubAppError as error:
        _swallow(error)
        found = {}
    except ValueError:
        found = {}
    return paths.change_class(changed, found)


def _listed(section: object, key: str, absent: tuple[str, ...]) -> tuple[str, ...]:
    value = section.get(key) if isinstance(section, dict) else None
    return absent if value is None else tuple(value)


def _head_release(pull: Mapping[str, Any], repo: str) -> bool:
    """`head_release` (`merge_release.release_facts` against the hub's `RELEASE_HEADS`): the head is a branch of the
    same repository named in them, without case; true when the head's repository does not read."""
    head = _obj(pull.get("head"))
    ref = head.get("ref")
    owner = head.get("repo", ...)
    name = owner.get("full_name") if isinstance(owner, dict) else None
    same: bool | None = None
    if owner is None:
        same = False
    elif isinstance(name, str):
        same = name.lower() == repo.lower()
    if not isinstance(ref, str) or not ref:
        return True
    named = ref.casefold() in {branch.casefold() for branch in RELEASE_HEADS}
    return named and same is not False


async def _contributing(read: Any, repo: str, ref: str) -> tuple[str, str] | None:
    """The text and path of the repository's `CONTRIBUTING.md` on `ref`, the first of GitHub's places that exists
    (`pull_text.CONTRIBUTING`); None without one (`agent_runner.github.pull_text.contributing`)."""
    for path in pull_text.CONTRIBUTING:
        found = await read.file(repo, path, ref)
        if found is not None:
            return found, path
    return None


async def text_keeps(read: Any, repo: str, number: int, pull: Mapping[str, Any]) -> bool:
    """`wording`: whether the pull request's title and text keep the binding rule of its repository, as
    `automerge.text_keeps` judges them on the device (`pull_text.facts_of` and `judged`): the rule of the base's
    `CONTRIBUTING.md`, the changed files only when the rule requires sections and it is no release - a list cut at its
    pages is not Markdown-only. A rule or file list that does not read, or an answer of another form, does not keep it
    (fail closed); a failure of `rules.read.HOLDING` is raised."""
    base = _obj(pull.get("base")).get("ref")
    try:
        found = await _contributing(read, repo, str(base))
        rule, _digest = pull_text.rule_with_digest(found, repo, str(base))
        release = pull_text.release_of(pull, repo)
        changed = pull.get("changed_files")
        entries: list[Any] | None = None
        counted = isinstance(changed, int) and not isinstance(changed, bool) and not pull_text.over_ceiling(changed)
        if pull_text.needs_files(rule, release) and counted:
            try:
                path = f"/repos/{repo}/pulls/{number}/files"
                entries = await read.items(path, max_pages=pull_text.FILE_PAGES)
            except GitHubAppError as error:
                if error.code != "invalid_answer":
                    raise
                entries = None  # more pages than GitHub lists at most: the list is cut, not Markdown-only
        return not pull_text.judged(pull, pull_text.facts_of(pull, repo, rule, entries))
    except GitHubAppError as error:
        _swallow(error)
        return False
    except pull_text.Invalid:
        return False


async def build(read: Any, repo: str, number: int, *, protected: Sequence[str], now: datetime) -> Built:
    """The facts of the pull request's current head (module docstring, "Build"); `Moved` when the head moved during the
    read, `Unbuilt` when they cannot be built, `GitHubAppError` when the pull request does not read or the budget holds
    the reader (`rules.read.HOLDING`)."""
    rules = _rules()
    pull = _obj(await read.get(f"/repos/{repo}/pulls/{number}"))
    head = _obj(pull.get("head")).get("sha")
    base = _obj(pull.get("base"))
    base_ref, default = base.get("ref"), _obj(base.get("repo")).get("default_branch")
    if not isinstance(default, str) or not default:
        default = _obj(await read.get(f"/repos/{repo}")).get("default_branch")
    if not isinstance(head, str) or not SHA_RE.fullmatch(head) or not isinstance(base_ref, str) or not base_ref:
        raise Unbuilt("pull_invalid")
    if not isinstance(default, str) or not default:
        raise Unbuilt("pull_invalid")
    changed = await changed_paths(read, repo, number, pull.get("changed_files"))
    try:
        config = await rules["guard_config"].trusted(read, repo, default)
    except ValueError:
        raise Unbuilt("config_invalid") from None
    section = config.get("auto_merge")
    try:
        policy = rules["policy"].load()
        rule_bases: frozenset[str] | None = policy.release_rule_bases()
    except ValueError:
        rule_bases = None
    head_repo = _obj(pull.get("head")).get("repo")
    head_name = _obj(head_repo).get("full_name") if head_repo is not None else None
    facts: dict[str, Any] = {
        "open": pull.get("state") == "open" and pull.get("merged") is not True,
        "draft": pull.get("draft") is True,
        "fork": not isinstance(head_name, str) or head_name.lower() != repo.lower(),
        "base_listed": base_ref in _listed(section, "bases", DEFAULT_BASES),
        "base_release": base_ref in RELEASE_BASES,
        "base_default": base_ref == default,
        "base_excluded": base_ref in _listed(config.get("a38"), "exclude", ()),
        "base_release_rule": rule_bases is None or base_ref in rule_bases,
        "mergeable": pull.get("mergeable") is True and pull.get("mergeable_state") == "clean",
    }
    facts["guard"], guard_source = await rules["policy"].guard_of(read, repo, head, base_ref)
    verdicts = rules["policy"].own_verdicts(base_ref)
    found, lists = await _check_facts(
        read, rules, repo, number, pull=pull, config=config, head=head, base_ref=base_ref, verdicts=verdicts
    )
    light_missing, red = found.pop("light_missing"), found.pop("red_checks")
    facts.update(found)
    if not await rules["gate"].gate_passes(read, repo, number, head):
        facts["checks"] = "failure"  # agent CI's merge gate holds the merge as `github.merge` would
    if not await rules["gate"].light_passes(read, repo, number, head):
        facts["checks"] = "failure"  # the light-check rule holds the merge as `github.merge` would
    guarded = await rules["guard"].guarded(read, repo, number, pull, head)
    facts["draft_hold"], facts["review2"] = guarded.draft_hold, guarded.review2
    facts["changes_requested"], facts["approvals"] = await _approvals(read, repo, number, head)
    wording = await text_keeps(read, repo, number, pull)
    facts["protected"] = changed is None or paths.matches(changed, (*protected, *_listed(section, PROTECTED_KEY, ())))
    facts["head_at"] = await head_time(read, repo, head, _obj(pull.get("head")).get("ref"), now)
    facts["change_class"] = await change_class(read, repo, default, changed)
    facts.update(
        {
            "head_release": _head_release(pull, repo),
            "review1": guarded.review1,
            "guard_source": guard_source,
            "migration_files": await rules["migrations"].files(read, repo, base_ref, changed),
            "wording": wording,
            "merge_methods": await merge_methods(read, repo, base_ref),
            "light_missing": light_missing,
            "red_checks": red,
        }
    )
    again = _obj(await read.get(f"/repos/{repo}/pulls/{number}"))
    if _obj(again.get("head")).get("sha") != head:
        raise Moved
    return Built(head.lower(), base_ref, facts, lists)


# ---------------------------------------------------------------------------------------------- kept and due


def head_key(repo_id: UUID | str, number: int, head_sha: str) -> str:
    """The hub's opaque key of a head of a core repository (43 characters of unpadded base64url, the form of the
    device's keys): the repository's ID, the number and the head SHA hashed."""
    digest = hashlib.sha256(f"core-head:{repo_id}:{number}:{head_sha.lower()}".encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


UNKEYED = ("head_at",)
"""The facts the facts key leaves out: a time of the read differs on every read (`prnotice.UNKEYED`)."""


def facts_key(head: str, facts: Mapping[str, Any]) -> str:
    """The key of the facts the hub decided on (the same facts of the same head, the same key; `UNKEYED` left out)."""
    kept = {name: value for name, value in facts.items() if name not in UNKEYED}
    text = json.dumps({"head": head, "facts": kept}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()


_CANDIDATE = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " JOIN hub.task t ON t.id = l.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND t.state <> 'closed' AND l.outcome IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_auto_merge s WHERE s.wg_id = l.wg_id AND s.epoch = l.epoch"
    " AND s.tag = l.tag AND s.setting = 'off'))"
)
"""A link of an open task names the pull request and is not set `off` (module docstring, "Due")."""
_DUE = (
    "SELECT p.repo_id, p.number, r.full_name, p.read_at FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.full_name IS NOT NULL AND r.read_error IS NULL"
    f" AND {_CANDIDATE} AND (f.repo_id IS NULL OR f.head_sha IS DISTINCT FROM p.head_sha"
    " OR f.pull_read_at < p.read_at OR f.built_at < %(stale)s)"
    " ORDER BY f.built_at ASC NULLS FIRST, p.repo_id, p.number LIMIT %(limit)s"
)


@dataclass(frozen=True)
class Due:
    """A pull request whose facts are due (`due`)."""

    repo_id: UUID
    number: int
    full_name: str
    pull_read_at: datetime


def due(connection: Connection, now: datetime, limit: int = PER_PASS) -> list[Due]:
    """The pull requests whose facts are due, the least recently built first (module docstring, "Due")."""
    rows = connection.execute(_DUE, {"stale": now - timedelta(seconds=MAX_AGE_S), "limit": limit}).fetchall()
    return [Due(cast(UUID, row[0]), int(row[1]), str(row[2]), cast(datetime, row[3])) for row in rows]


def keep(
    connection: Connection, org_id: UUID, pull: Due, now: datetime, *, built: Built | None, failure: str | None
) -> None:
    """Keep the facts of a build (`built`) or the failure that left none (`failure`); a failure keeps the facts of the
    last build, which the decision takes only for the same head."""
    if built is not None:
        connection.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, lists, failure,"
            " built_at, pull_read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, NULL, %s, %s) ON CONFLICT (repo_id, number)"
            " DO UPDATE SET head_sha = EXCLUDED.head_sha, base_ref = EXCLUDED.base_ref, facts = EXCLUDED.facts,"
            " lists = EXCLUDED.lists, failure = NULL, built_at = EXCLUDED.built_at,"
            " pull_read_at = EXCLUDED.pull_read_at",
            (pull.repo_id, pull.number, org_id, built.head_sha, built.base_ref, Jsonb(built.facts), Jsonb(built.lists),
             now, pull.pull_read_at),
        )  # fmt: skip
        return
    connection.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, failure, built_at, pull_read_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET failure = EXCLUDED.failure,"
        " built_at = EXCLUDED.built_at, pull_read_at = EXCLUDED.pull_read_at",
        (pull.repo_id, pull.number, org_id, failure, now, pull.pull_read_at),
    )


async def build_due(context: Any, app: GitHubApp, org_of: Mapping[UUID, UUID]) -> int:
    """Build the facts of the due pull requests (`due`, at most `PER_PASS`), each kept in its own transaction; a
    failure of the budget (`rules.read.HOLDING`) ends the builds of the pass and is raised to the reader, any other
    failure of a pull request is kept as its `failure`. The number of builds kept."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    now = context.clock()
    with transaction(context.pool) as connection:
        found = due(connection, now)
    from agent_hub.automerge.store import PROTECTED_PATHS  # noqa: PLC0415 - the store imports the decision's modules

    read = AppRead(app)
    kept = 0
    for pull in found:
        built: Built | None = None
        failure: str | None = None
        try:
            built = await build(read, pull.full_name, pull.number, protected=PROTECTED_PATHS, now=now)
        except GitHubAppError as error:
            if is_holding(error):
                raise
            failure = error.code
        except Unbuilt as error:
            failure = error.code
        except Moved:
            failure = "moved"
        with transaction(context.pool) as connection:
            keep(connection, org_of[pull.repo_id], pull, now, built=built, failure=failure)
        kept += 1
    return kept


# ---------------------------------------------------------------------------------------------- decided on


@dataclass(frozen=True)
class Kept:
    """The kept facts of a link's core pull request (`facts_of`)."""

    repo_id: UUID
    number: int
    head_sha: str
    facts: dict[str, Any]
    lists: dict[str, Any]


_KEPT = (
    "SELECT ct.repo_id, ct.number, p.head_sha, f.head_sha, f.facts, f.lists FROM hub.pr_involvement i"
    " JOIN hub.core_pull_task ct ON ct.id = i.id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = ct.repo_id AND f.number = ct.number"
    " WHERE i.wg_id = %s AND i.epoch = %s AND i.tag = %s ORDER BY i.at DESC, i.id DESC LIMIT 1"
)


def kept(connection: Connection, key: tuple[str, int, str]) -> Kept | None:
    """The kept facts of the link's core pull request at its current head (the newest involvement row of the link with
    a task link, as `reads.rows` maps it); None without facts of exactly that head."""
    row = connection.execute(_KEPT, key).fetchone()
    if row is None or row[3] is None or row[4] is None or row[2] != row[3]:
        return None
    return Kept(cast(UUID, row[0]), int(row[1]), str(row[2]), dict(row[4]), dict(row[5] or {}))


def facts_of(found: Kept, conditions: Conditions) -> Facts:
    """The `conditions.Facts` of the kept facts for a link with its conditions: its named checks over the kept lists
    (`rules.checks.named_state`; `failure` when the lists did not read), `criteria` true - the device's attempt checks
    it under the merge lock (ADR-1316 decision A) -, the hub's head key and facts key."""
    facts = dict(found.facts)
    lists = found.lists
    if not conditions.checks:
        named = "none"
    elif lists.get("read") is not True:
        named = "failure"
    else:
        named = checks.named_state(conditions.checks, list(lists.get("runs", [])), list(lists.get("statuses", [])))
    methods_found = facts.pop("merge_methods", None)
    head = head_key(found.repo_id, found.number, found.head_sha)
    # `criteria` is no fact the hub builds: true unless a kept row names it (no build of the hub writes one)
    decided = {**facts, "named_checks": named, "criteria": facts.get("criteria", True)}
    # the key covers everything kept, the decision takes the fields of `Facts` (a kept value it does not know changes
    # the key, never the decision)
    known = {name for name in Facts.__dataclass_fields__ if name not in ("head_key", "facts_key", "head_sha")}
    return Facts(
        **{
            **{name: value for name, value in decided.items() if name in known},
            "head_key": head,
            "head_sha": found.head_sha,
            "facts_key": facts_key(found.head_sha, {**decided, "merge_methods": methods_found}),
            "head_at": parse_time(str(facts["head_at"])),
            "merge_methods": None if methods_found is None else tuple(methods_found),
        }
    )
