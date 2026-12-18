"""The employee write path (ADR-1661 §7): a Triage employee changes a feature branch through the Agent.

With the hub-only merge a person on GitHub holds the role Triage: no push, no merge, no write token. The two writes an
employee still needs - publishing a signed draft and updating its feature branch - go through the Agent, which checks
the request here and hands an allowed one to the hub's isolated installation, the only holder of the write
credential (the single merge executor's installation, ADR-1661 §7). The employee never receives a token, and the
installation writes only the one ref this check allowed, as a fast-forward to exactly the checked commit.

`check` is deny-by-default and pure. It refuses, in this order, with the first code that applies:

- `replay`: the request ID was used before; `stale_request`: issued more than `MAX_AGE` ago or in the future.
- `no_grant`, `grant_revoked`, `grant_expired`: the employee's scoped grant (the internal authorization's record,
  revalidated at every request) is missing, revoked or ended.
- `tenant_mismatch`: actor, organization or workgroup of the request differ from the grant's.
- `repo_not_granted`, `action_not_granted`: the grant does not name the repository or the action.
- `ref_invalid`: the branch is no plain branch name by the rules of `git check-ref-format --branch`, as
  `agent_runner.operations.rules.branch_valid` applies them (`..`, `@{`, `//`, `/.`, a space, a control character or
  one of `~^:?*[\\`; a leading `-`, `/` or `.`; a trailing `/` or `.`; a component ending in `.lock`; the names `@`
  and `HEAD`; more than `MAX_REF_CHARS`), and a leading `refs/`.
- `protected_ref`: a branch of the repository's chain (`routes.Chain`) or a case variant of one, a branch that matches
  a pattern the repository protects (`protected`, fnmatch-style as `agent_runner.operations.rules.protected` reads
  it: `*` matches any characters except `/`; compared without case), a merge queue branch (`gh-readonly-queue/`) or
  a release branch (`release/`). No grant and no setting lifts it: there is no ref bypass on this path.
- `prefix_not_granted`: the branch does not start with a prefix the grant names.
- `fork_head`: the commits come from another repository; a fork's head is never pushed into a branch of the repository,
  where its workflow files would run with the repository's secrets.
- `base_invalid`: a draft targets another base than the chain's integration branch.
- `stale_head`: an update whose expected head is not the branch's current head, or a draft whose branch exists.
- `not_fast_forward`: the new head does not contain the current one.
- `compare_incomplete`: the hub's read of the change is cut (fewer commits than GitHub's total, or a file list GitHub
  shortened); a commit or path the next checks judge could be missing, so it fails closed.
- `unsigned_commit`: a commit GitHub does not show as verified.
- `stale_head` once more: the newest commit of the compare is not the request's `new_sha`.
- `protected_path`: a change of `.github/`, a workflow, an action, the owners file or the trusted pipeline and policy
  files (`PROTECTED_PATHS`); such a change needs a person's reviewed path, not an employee's scoped write. A path
  that is no plain repository path fails closed the same way.

An allowed request names the ref, the expected and the new head, and whether the pull request opens as draft (always,
for `create_draft`).

**Which facts come from where.** The employee's request names only what the employee wants: the repository, the
action, the branch, the base, the head they saw (`expected_sha`) and the commit the branch should point to
(`new_sha`). A Triage employee cannot push, so the employee's Agent session creates that commit as objects in the
repository through the installation with GitHub's Git data API, which moves no ref; the commit is signed with the
employee's own key, so GitHub shows it verified. Every fact the safety checks rest on the hub reads itself from GitHub
right before the check: the branch's head and whether `new_sha` contains it (`Branch`), and the repository that holds
`new_sha`, the commits with their verification and the changed paths (`Compare`). Nothing of these is taken from the
request, so a request cannot claim a path, a signature or a source it does not have.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from .routes import Chain

Action = Literal["create_draft", "update_branch"]
MAX_AGE = timedelta(minutes=5)
MAX_SKEW = timedelta(minutes=1)
MAX_REF_CHARS = 200
PROTECTED_PREFIXES = ("gh-readonly-queue/", "release/")
PROTECTED_PATHS = (
    ".github/",
    ".agent/ci.json",
    ".agent/migrations.json",
    ".agent/migration-ids.json",
    "CODEOWNERS",
    "docs/CODEOWNERS",
)
"""Paths an employee's scoped write never changes: the workflows, actions and trusted configuration of the
repository (`.github/pr-guard.json`, `.github/a38.json`, `.github/auto-merge.json` are below `.github/`)."""
BRANCH_FORBIDDEN_RE = re.compile(r"[\x00-\x1f\x7f ~^:?*\[\\]")
BRANCH_FORBIDDEN_SUBSTRINGS = ("..", "@{", "//", "/.")
BRANCH_FORBIDDEN_PREFIXES = ("-", "/", ".", "refs/")
BRANCH_FORBIDDEN_SUFFIXES = ("/", ".", ".lock")
BRANCH_FORBIDDEN_COMPONENT_SUFFIXES = (".lock",)
BRANCH_FORBIDDEN_NAMES = ("@", "HEAD")
"""The rules of `agent_runner.operations.rules.branch_valid` (`git check-ref-format --branch` without git), repeated
here because the hub image does not ship `agent_runner` (`tests/platform/test_import_boundaries.py`);
`tests/platform/hub/prflow/test_writepath.py` compares both. One rule is stricter: a name that starts with `refs/` is
refused instead of normalised, so the installation never writes a ref the employee spelled out."""


@dataclass(frozen=True)
class Grant:
    """An employee's scoped write authority (the consumed contract of the internal authorization)."""

    actor: UUID
    org: UUID
    wg: UUID
    repos: frozenset[str]
    actions: frozenset[Action]
    branch_prefixes: tuple[str, ...]
    """The branch prefixes the grant allows; `("",)` allows every branch that is not protected."""
    expires_at: datetime
    revoked: bool = False


@dataclass(frozen=True)
class Commit:
    sha: str
    verified: bool


@dataclass(frozen=True)
class WriteRequest:
    request_id: str
    actor: UUID
    org: UUID
    wg: UUID
    repo: str
    action: Action
    branch: str
    base: str
    new_sha: str
    expected_sha: str | None
    """The branch's head the employee saw; None for a new branch."""
    issued_at: datetime


@dataclass(frozen=True)
class Branch:
    """What the hub reads of the target branch from GitHub right before the check."""

    head_sha: str | None
    """None: the branch does not exist."""
    fast_forward: bool
    """The new head contains the current one (GitHub's compare `ahead` or `identical`); for a new branch, the head of
    the base it starts from."""


@dataclass(frozen=True)
class Compare:
    """What the hub reads from GitHub of the change itself, never from the employee's request: GitHub's compare of the
    branch's current head (for a draft: the base's head) to the request's `new_sha`."""

    head_repo: str
    """The repository that holds the commit `new_sha`."""
    commits: tuple[Commit, ...]
    """The commits of the compare, oldest first, each with GitHub's verification."""
    paths: tuple[str, ...]
    """The paths the compare changes, as names only; a rename names both its old and its new path."""
    total_commits: int
    """GitHub's `total_commits` of the compare: another number than `commits` holds means the list was cut (GitHub's
    compare lists at most 250 commits; the hub pages the commits beyond)."""
    files_complete: bool
    """The file list is complete: GitHub's compare lists at most 300 files and drops the rest without an error, so the
    hub sets this only when it read every changed path (for example with the tree diff of the two commits)."""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    code: str
    ref: str | None = None
    draft: bool = False


def _denied(code: str) -> Decision:
    return Decision(False, code)


def ref_valid(branch: str) -> bool:
    """A plain branch name (module docstring, `ref_invalid`; the rules of `BRANCH_FORBIDDEN_RE` and the constants
    after it)."""
    if not 0 < len(branch) <= MAX_REF_CHARS or BRANCH_FORBIDDEN_RE.search(branch) or branch in BRANCH_FORBIDDEN_NAMES:
        return False
    if any(part in branch for part in BRANCH_FORBIDDEN_SUBSTRINGS):
        return False
    if branch.startswith(BRANCH_FORBIDDEN_PREFIXES) or branch.endswith(BRANCH_FORBIDDEN_SUFFIXES):
        return False
    return not any(component.endswith(BRANCH_FORBIDDEN_COMPONENT_SUFFIXES) for component in branch.split("/"))


def _pattern(pattern: str) -> re.Pattern[str]:
    """A protected-branch pattern as `agent_runner.operations.rules.protected` reads it: `*` matches any characters
    except `/`, everything else literally; compared without case here."""
    return re.compile("".join("[^/]*" if char == "*" else re.escape(char) for char in pattern.lower()))


def protected_ref(branch: str, chain: Chain, protected: Sequence[str]) -> bool:
    """A ref no employee writes (module docstring, `protected_ref`); `protected` holds the repository's patterns."""
    lowered = branch.lower()
    return (
        chain.is_long_lived(branch)
        or any(_pattern(pattern).fullmatch(lowered) is not None for pattern in protected)
        or lowered.startswith(PROTECTED_PREFIXES)
        or lowered in {"master", "head"}
    )


def protected_path(path: str) -> bool:
    """A path of `PROTECTED_PATHS`, or one that is no plain repository path (empty, absolute, with a `.` or `..`
    segment, a backslash or a control character): such a path fails closed."""
    segments = path.split("/")
    if not path or "\\" in path or any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        return True
    if any(segment in {"", ".", ".."} for segment in segments):
        return True
    return any(path == prefix or path.startswith(prefix) for prefix in PROTECTED_PATHS)


def check(
    request: WriteRequest,
    grant: Grant | None,
    *,
    chain: Chain,
    protected: Sequence[str],
    branch: Branch,
    compare: Compare,
    used: Container[str],
    now: datetime,
) -> Decision:
    """Allow or refuse one write (module docstring); `used` holds the request IDs seen before, `branch` and `compare`
    the facts the hub read from GitHub."""
    before: tuple[tuple[str, Callable[[], bool]], ...] = (
        ("replay", lambda: request.request_id in used),
        ("stale_request", lambda: not now - MAX_AGE <= request.issued_at <= now + MAX_SKEW),
        ("no_grant", lambda: grant is None),
    )
    for code, refused in before:
        if refused():
            return _denied(code)
    assert grant is not None  # `no_grant` above
    creating = request.action == "create_draft"
    rules: tuple[tuple[str, Callable[[], bool]], ...] = (
        ("grant_revoked", lambda: grant.revoked),
        ("grant_expired", lambda: grant.expires_at <= now),
        ("tenant_mismatch", lambda: (request.actor, request.org, request.wg) != (grant.actor, grant.org, grant.wg)),
        ("repo_not_granted", lambda: request.repo.lower() not in {repo.lower() for repo in grant.repos}),
        ("action_not_granted", lambda: request.action not in grant.actions),
        ("ref_invalid", lambda: not ref_valid(request.branch)),
        ("protected_ref", lambda: protected_ref(request.branch, chain, protected)),
        ("prefix_not_granted", lambda: not request.branch.startswith(tuple(grant.branch_prefixes))),
        ("fork_head", lambda: compare.head_repo.lower() != request.repo.lower()),
        ("base_invalid", lambda: creating and request.base != chain.integration),
        ("stale_head", lambda: _stale(request, branch, creating=creating)),
        ("not_fast_forward", lambda: not branch.fast_forward),
        ("compare_incomplete", lambda: _incomplete(compare)),
        ("unsigned_commit", lambda: not compare.commits or not all(commit.verified for commit in compare.commits)),
        ("stale_head", lambda: compare.commits[-1].sha != request.new_sha),
        ("protected_path", lambda: any(protected_path(path) for path in compare.paths)),
    )
    for code, refused in rules:
        if refused():
            return _denied(code)
    return Decision(True, "allowed", f"refs/heads/{request.branch}", draft=creating)


def _incomplete(compare: Compare) -> bool:
    """GitHub cut the compare: a commit or a path the checks below would judge may be missing, so it fails closed."""
    return not compare.files_complete or compare.total_commits != len(compare.commits)


def _stale(request: WriteRequest, branch: Branch, *, creating: bool) -> bool:
    """A draft whose branch exists, or an update whose expected head is not the branch's current one."""
    if creating:
        return branch.head_sha is not None or request.expected_sha is not None
    return branch.head_sha is None or request.expected_sha != branch.head_sha
